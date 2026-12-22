"""Python MongoDB probe (specs/mongodb-instrumentation MT7, design MG-D8).

One run of the MT7 calls against a real MongoDB replica set through pymongo and
``staffops_otel_helper.ext.mongo.instrument_mongo``, exported through the helper.
Under one root span ``mongo.probe``, each call group runs in a step span
``mongo.probe.step`` (attribute ``probe.step``) and each failpoint is set in a
control span ``mongo.probe.control`` (attribute ``probe.control``) by one
``configureFailPoint`` command on ``admin`` through the same instrumented client:

  reset (control), seed, find, cursor, retry_find (control + step),
  failpoint_error (control + step), duplicate_insert, duplicate_bulk,
  transaction, abort, change_stream, cancelled_find (control + step, an
  AsyncMongoClient task cancelled after 200 ms), timeout ($where + maxTimeMS,
  code 50), sensitive (control + step), selection (Python only: server
  selection fails against a replica-set name that does not exist).

It runs as a Kubernetes Job (testing/k8s/mongo/probe.sh); ``verify.py mongo``
checks what reached Tempo, Loki and Prometheus.

Environment: MONGO_URI (no credentials; never printed), MONGO_DATABASE
(``otelmongo_probe``), PROBE_LANG (collection ``items_<lang>``),
PROBE_IDLE_SECONDS (10), PROBE_MAX_AWAIT_MS (1000), OTEL_SERVICE_NAME (also the
client's appName and every failpoint's appName) and the standard OTEL_*
variables. Exit 0 when every step had its expected outcome and the telemetry
flush succeeded, 1 otherwise.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import socket
import sys
import time
from typing import Any, Callable

# Span names and attributes that verify.py mongo looks for (testing/k8s/mongoprobe.py).
ROOT_SPAN = "mongo.probe"
STEP_SPAN = "mongo.probe.step"
STEP_KEY = "probe.step"
CONTROL_SPAN = "mongo.probe.control"
CONTROL_KEY = "probe.control"
SCOPE = "mongo-probe"
OK = "ok"
CANCELLED = "cancelled"

log = logging.getLogger("mongoprobe")


def settings() -> dict:
    """Probe settings from the environment."""
    uri = os.environ.get("MONGO_URI", "")
    if not uri.startswith("mongodb://"):
        raise ValueError("MONGO_URI must be a mongodb:// connection string")
    lang = os.environ.get("PROBE_LANG", "python")
    if not re.fullmatch(r"[a-z0-9]{1,16}", lang):
        raise ValueError("PROBE_LANG must be 1-16 characters of [a-z0-9]")
    idle = os.environ.get("PROBE_IDLE_SECONDS", "10")
    await_ms = os.environ.get("PROBE_MAX_AWAIT_MS", "1000")
    if not re.fullmatch(r"[0-9]{1,4}", idle) or not re.fullmatch(r"[0-9]{1,6}", await_ms):
        raise ValueError("PROBE_IDLE_SECONDS and PROBE_MAX_AWAIT_MS must be whole numbers")
    app = os.environ.get("OTEL_SERVICE_NAME", "") or f"mongo-probe-{lang}"
    return {
        "uri": uri,
        "database": os.environ.get("MONGO_DATABASE", "otelmongo_probe"),
        "collection": f"items_{lang}",
        "app": app[:128],
        "idle_s": int(idle),
        "max_await_ms": int(await_ms),
    }


def first_host(uri: str) -> tuple[str, int]:
    """The first host:port of a mongodb:// string (no credentials in the probe's URI)."""
    hosts = uri.split("://", 1)[1].split("/", 1)[0].split("?", 1)[0].rsplit("@", 1)[-1]
    first = hosts.split(",", 1)[0]
    host, _, port = first.rpartition(":")
    if not host:
        return first, 27017
    return host, int(port)


def wait_tcp(host: str, port: int, limit: float = 120.0) -> None:
    """Waits for the server without the driver, so no driver activity precedes the probe trace."""
    deadline = time.monotonic() + limit
    while True:
        try:
            with socket.create_connection((host, port), timeout=3):
                return
        except OSError:
            if time.monotonic() > deadline:
                raise
            time.sleep(2)


def outcome(exc: BaseException) -> int | str:
    """The server code of a pymongo error (a bulk error: its first write error), else the type name."""
    from pymongo.errors import BulkWriteError, OperationFailure

    if isinstance(exc, asyncio.CancelledError):
        return CANCELLED
    if isinstance(exc, BulkWriteError):
        errors = (exc.details or {}).get("writeErrors") or []
        if errors and isinstance(errors[0].get("code"), int):
            return errors[0]["code"]
    if isinstance(exc, OperationFailure) and isinstance(exc.code, int):
        return exc.code
    return type(exc).__name__


def probe(cfg: dict) -> int:
    """Every MT7 call under one root span; returns the number of unexpected outcomes."""
    import pymongo
    import staffops_otel_helper
    from opentelemetry import trace
    from pymongo import InsertOne, UpdateOne

    tracer = staffops_otel_helper.get_tracer(SCOPE)
    failures = 0
    client = pymongo.MongoClient(cfg["uri"], appname=cfg["app"])
    db = client[cfg["database"]]
    coll = db[cfg["collection"]]
    admin = client["admin"]

    def check(name: str, got: Any, want: Any) -> None:
        nonlocal failures
        wants = want if isinstance(want, tuple) else (want,)
        if got not in wants:
            log.error("unexpected outcome step=%s want=%s got=%s", name, "|".join(map(str, wants)), got)
            failures += 1

    def run(fn: Callable[[], object]) -> Any:
        try:
            fn()
            return OK
        except BaseException as exc:  # noqa: BLE001 - CancelledError is a BaseException
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            return outcome(exc)

    def step(name: str, fn: Callable[[], object], want: Any) -> None:
        with tracer.start_as_current_span(STEP_SPAN, attributes={STEP_KEY: name}):
            got = run(fn)
        check(name, got, want)

    def control(name: str, mode: Any, data: dict | None = None) -> None:
        command: dict = {"configureFailPoint": "failCommand", "mode": mode}
        if data is not None:
            command["data"] = {**data, "appName": cfg["app"]}
        with tracer.start_as_current_span(CONTROL_SPAN, attributes={CONTROL_KEY: name}):
            got = run(lambda: admin.command(command))
        check(f"control {name}", got, OK)

    def expect_docs(cursor: Any, n: int) -> None:
        docs = list(cursor)
        if len(docs) != n:
            raise RuntimeError(f"expected {n} documents, got {len(docs)}")

    def find_one() -> None:
        if coll.find_one({"_id": 1}) is None:
            raise RuntimeError("document 1 not found")

    def seed() -> None:
        coll.delete_many({})
        coll.insert_many([{"_id": i, "n": 0} for i in range(1, 6)])

    def transaction() -> None:
        with client.start_session() as session:
            session.start_transaction()
            coll.insert_one({"_id": 100}, session=session)
            coll.update_one({"_id": 100}, {"$set": {"n": 1}}, session=session)
            session.commit_transaction()

    def abort() -> None:
        with client.start_session() as session:
            session.start_transaction()
            coll.insert_one({"_id": 200}, session=session)
            session.abort_transaction()

    def change_stream() -> None:
        events = 0
        with coll.watch([], max_await_time_ms=cfg["max_await_ms"]) as stream:
            deadline = time.monotonic() + cfg["idle_s"]
            while time.monotonic() < deadline:
                if stream.try_next() is not None:
                    events += 1
        if events:
            log.info("change_stream: %d unexpected change event(s)", events)

    def cancelled_find() -> None:
        async def run_cancelled() -> None:
            # Built inside the event loop that uses it, after instrument_mongo(), same appName.
            async_client = pymongo.AsyncMongoClient(cfg["uri"], appname=cfg["app"])
            try:
                task = asyncio.ensure_future(async_client[cfg["database"]][cfg["collection"]].find_one({"_id": 1}))
                await asyncio.sleep(0.2)
                task.cancel()
                await task
            finally:
                await async_client.close()
        # The CancelledError of the awaited task propagates out of asyncio.run.
        asyncio.run(run_cancelled())

    def timeout() -> None:
        list(coll.find({"$where": "sleep(200) || false"}, max_time_ms=300))

    def selection() -> None:
        other = pymongo.MongoClient(cfg["uri"], appname=cfg["app"], replicaset="otelmongo_absent",
                                    serverSelectionTimeoutMS=2000)
        try:
            other[cfg["database"]][cfg["collection"]].find_one({"_id": 1})
        finally:
            other.close()

    with tracer.start_as_current_span(ROOT_SPAN, kind=trace.SpanKind.INTERNAL):
        try:
            control("reset", "off")
            step("seed", seed, OK)
            step("find", lambda: expect_docs(coll.find({}).sort("_id", 1), 5), OK)
            step("cursor", lambda: expect_docs(coll.find({}).sort("_id", 1).batch_size(2), 5), OK)
            control("retry_find", {"times": 1}, {"failCommands": ["find"], "blockConnection": True,
                                                  "blockTimeMS": 200, "errorCode": 6})
            step("retry_find", find_one, OK)
            control("failpoint_error", {"times": 1}, {"failCommands": ["find"], "errorCode": 2})
            step("failpoint_error", find_one, 2)
            step("duplicate_insert", lambda: coll.insert_one({"_id": 1}), 11000)
            step("duplicate_bulk", lambda: coll.bulk_write([
                InsertOne({"_id": 6}), UpdateOne({"_id": 6}, {"$set": {"n": 1}}), InsertOne({"_id": 1})]), 11000)
            step("transaction", transaction, OK)
            step("abort", abort, OK)
            step("change_stream", change_stream, OK)
            control("cancelled_find", {"times": 1}, {"failCommands": ["find"], "blockConnection": True,
                                                      "blockTimeMS": 2000})
            step("cancelled_find", cancelled_find, CANCELLED)
            step("timeout", timeout, 50)
            control("sensitive", {"times": 1}, {"failCommands": ["createUser"], "errorCode": 2})
            step("sensitive", lambda: db.command(
                {"createUser": "probe_user", "pwd": "probe-test-only", "roles": []}), 2)
            step("selection", selection, "ServerSelectionTimeoutError")
        finally:
            client.close()
    return failures


def main() -> int:
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="mongoprobe: %(message)s")
    try:
        cfg = settings()
        wait_tcp(*first_host(cfg["uri"]))
    except (OSError, ValueError) as exc:
        log.error("configuration or server: %s", type(exc).__name__)
        return 1

    import staffops_otel_helper
    from staffops_otel_helper.ext.mongo import instrument_mongo

    staffops_otel_helper.setup_telemetry()
    failures = 0
    try:
        # Before any client exists: pymongo copies the command listeners into a client when it is built.
        if not instrument_mongo():
            log.error("instrument_mongo() returned False (see the diagnostics)")
            failures += 1
        else:
            failures += probe(cfg)
    except Exception as exc:  # noqa: BLE001 - a connection failure: type only (no URI)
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
    log.info("done, collection %s", cfg["collection"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
