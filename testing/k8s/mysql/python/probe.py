"""Python MySQL probe (specs/semconv-v1.45 SM11, design SV-D9).

One run of five statements against a real MySQL, exported through the helper:
CREATE TABLE, a parameterized INSERT and SELECT, a duplicate-key INSERT (1062)
and a parameterized statement with a syntax error (1064). ``PROBE_VARIANT``
picks the client:

  pymysql      raw PyMySQL (``pymysql.connect``)
  mysqlclient  raw mysqlclient (``MySQLdb.connect``)
  sqlalchemy   SQLAlchemy over PyMySQL with ``pool_pre_ping=True``; every
               statement checks a connection out again, so statements 2-5 run
               after a pre-ping (which must give no span)

It runs as a Kubernetes Job (testing/k8s/mysql/probe.sh); ``verify.py mysql``
checks what reached Tempo, Loki and Prometheus.

Environment: MYSQL_HOST, MYSQL_PORT, MYSQL_DATABASE, MYSQL_USER,
MYSQL_PASSWORD_FILE (read once, never printed), PROBE_VARIANT and the standard
OTEL_* variables. Exit 0 when every statement had the expected outcome and the
telemetry flush succeeded, 1 otherwise.
"""

from __future__ import annotations

import logging
import os
import re
import secrets
import socket
import sys
import time
from typing import Callable

# Span names and attribute that verify.py mysql looks for (testing/k8s/mysqlprobe.py).
ROOT_SPAN = "mysql.probe"
STEP_SPAN = "mysql.probe.step"
STEP_KEY = "probe.step"
SCOPE = "mysql-probe"
VARIANTS = ("pymysql", "mysqlclient", "sqlalchemy")

log = logging.getLogger("mysqlprobe")


def settings() -> dict:
    """Connection settings from the environment; the password stays in memory."""
    variant = os.environ.get("PROBE_VARIANT", "")
    if variant not in VARIANTS:
        raise ValueError(f"PROBE_VARIANT must be one of {VARIANTS}")
    path = os.environ.get("MYSQL_PASSWORD_FILE", "")
    if not path:
        raise ValueError("MYSQL_PASSWORD_FILE is not set")
    with open(path, encoding="utf-8") as fh:
        password = fh.read().rstrip("\r\n")
    port = os.environ.get("MYSQL_PORT", "3307")
    if not re.fullmatch(r"[0-9]{1,5}", port):
        raise ValueError("MYSQL_PORT must be a number")
    return {
        "variant": variant,
        "host": os.environ.get("MYSQL_HOST", "probe-mysql"),
        "port": int(port),
        "user": os.environ.get("MYSQL_USER", "probe"),
        "password": password,
        "database": os.environ.get("MYSQL_DATABASE", "probe"),
        "table": f"probe_python_{variant}",
    }


def wait_tcp(host: str, port: int, limit: float = 120.0) -> None:
    """Waits for the server without the driver, so no connection span precedes the probe trace."""
    deadline = time.monotonic() + limit
    while True:
        try:
            with socket.create_connection((host, port), timeout=3):
                return
        except OSError:
            if time.monotonic() > deadline:
                raise
            time.sleep(2)


def error_code(exc: BaseException) -> int | None:
    """The MySQL server error number of a driver or SQLAlchemy exception, else None."""
    orig = getattr(exc, "orig", None)  # SQLAlchemy wraps the DB-API error
    for candidate in (orig, exc):
        args = getattr(candidate, "args", ())
        if args and isinstance(args[0], int):
            return args[0]
    return None


class DbApiClient:
    """One raw DB-API connection (PyMySQL or mysqlclient, both paramstyle ``format``)."""

    def __init__(self, cfg: dict) -> None:
        if cfg["variant"] == "pymysql":
            import pymysql

            self.conn = pymysql.connect(host=cfg["host"], port=cfg["port"], user=cfg["user"],
                                        password=cfg["password"], database=cfg["database"])
        else:
            import MySQLdb

            self.conn = MySQLdb.connect(host=cfg["host"], port=cfg["port"], user=cfg["user"],
                                        password=cfg["password"], database=cfg["database"])

    def execute(self, sql: str, params: tuple | None = None) -> list:
        cur = self.conn.cursor()
        try:
            cur.execute(sql, params)
            rows = list(cur.fetchall()) if cur.description else []
            self.conn.commit()
            return rows
        finally:
            cur.close()

    def close(self) -> None:
        self.conn.close()


class SqlAlchemyClient:
    """A SQLAlchemy engine over PyMySQL; one checkout (and pre-ping) per statement."""

    def __init__(self, cfg: dict) -> None:
        from sqlalchemy import URL, create_engine

        url = URL.create("mysql+pymysql", username=cfg["user"], password=cfg["password"],
                         host=cfg["host"], port=cfg["port"], database=cfg["database"])
        self.engine = create_engine(url, pool_size=1, max_overflow=0, pool_pre_ping=True,
                                    hide_parameters=True)

    def execute(self, sql: str, params: tuple | None = None) -> list:
        from sqlalchemy import text

        # The DB-API format placeholders become named binds.
        named, binds = sql, {}
        for i, value in enumerate(params or ()):
            named = named.replace("%s", f":p{i}", 1)
            binds[f"p{i}"] = value
        with self.engine.begin() as conn:
            result = conn.execute(text(named), binds)
            return list(result.fetchall()) if result.returns_rows else []

    def close(self) -> None:
        self.engine.dispose()


def probe(cfg: dict) -> int:
    """The five statements under one root span; returns the number of unexpected outcomes."""
    import staffops_otel_helper
    from opentelemetry import trace

    tracer = staffops_otel_helper.get_tracer(SCOPE)
    table = cfg["table"]
    row_id = secrets.randbits(62) or 1
    insert = f"INSERT INTO {table} (id, label) VALUES (%s, %s)"
    failures = 0
    with tracer.start_as_current_span(ROOT_SPAN, kind=trace.SpanKind.INTERNAL):
        client = SqlAlchemyClient(cfg) if cfg["variant"] == "sqlalchemy" else DbApiClient(cfg)
        try:
            def step(name: str, fn: Callable[[], object], want: int | None) -> None:
                nonlocal failures
                with tracer.start_as_current_span(STEP_SPAN, attributes={STEP_KEY: name}):
                    got: int | str | None
                    try:
                        fn()
                        got = None
                    except Exception as exc:  # noqa: BLE001 - the expected failures land here
                        got = error_code(exc) or type(exc).__name__
                    if got != want:
                        log.error("unexpected outcome step=%s want=%s got=%s", name, want, got)
                        failures += 1

            def select() -> None:
                rows = client.execute(f"SELECT label FROM {table} WHERE id = %s", (row_id,))
                if [tuple(r) for r in rows] != [("probe",)]:
                    raise RuntimeError("select returned an unexpected row set")

            step("create", lambda: client.execute(
                f"CREATE TABLE IF NOT EXISTS {table} (id BIGINT PRIMARY KEY, label VARCHAR(64) NOT NULL)"), None)
            step("insert", lambda: client.execute(insert, (row_id, "probe")), None)
            step("select", select, None)
            step("duplicate", lambda: client.execute(insert, (row_id, "probe")), 1062)
            step("syntax", lambda: client.execute(
                f"SELECT label FROM {table} WHERE id = %s GROUP BY BY", (row_id,)), 1064)
        finally:
            client.close()
    return failures


def main() -> int:
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="mysqlprobe: %(message)s")
    try:
        cfg = settings()
        wait_tcp(cfg["host"], cfg["port"])
    except (OSError, ValueError) as exc:
        log.error("configuration or server: %s", type(exc).__name__)
        return 1

    import staffops_otel_helper
    from staffops_otel_helper.ext.sql import instrument_sql

    # Extensions before setup_telemetry(), as the demo backend.
    instrument_sql()
    staffops_otel_helper.setup_telemetry()
    failures = 0
    try:
        failures = probe(cfg)
    except Exception as exc:  # noqa: BLE001 - a connection failure: type only (no DSN)
        log.error("probe failed: %s", type(exc).__name__)
        failures += 1
    finally:
        try:
            staffops_otel_helper.shutdown_telemetry(timeout_ms=15_000)
        except RuntimeError as exc:
            log.error("telemetry shutdown incomplete: %s", type(exc).__name__)
            failures += 1
    if failures:
        log.error("done with %d failure(s)", failures)
        return 1
    log.info("done, variant %s", cfg["variant"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
