"""``db.client.operation.duration`` for SQLAlchemy statements (contract design D16, amendment of 2026-12-01, task A54).

contrib sqlalchemy (0.63b0 to 0.67b1) records only the pool metric
(``db.client.connections.usage``, from 0.67b0 ``db.client.connection.count``); Go (XSAM otelsql), Node.js (instrumentation-pg)
and .NET (Npgsql, SqlClient) record the semconv v1.45 operation duration. The
helper records it for every statement whose span is a helper-wrapped contrib
span (``instrument_sql()`` or the deprecated ``SQL`` flag), sampled or not:

- **When.** SQLAlchemy's ``before_cursor_execute`` (start) and
  ``after_cursor_execute`` / ``handle_error`` (end), listened once per process
  on the ``Engine`` class. A statement counts only when contrib's span for it
  (``context._otel_span``, set in contrib's ``before_cursor_execute`` for a
  sampled and an unsampled span alike) carries the helper's wrapper mark: an
  engine nobody instrumented, an engine instrumented by other code without the
  wrapper, a suppressed instrumentation (contrib sets no span) and a process
  after ``uninstrument()`` record nothing. One measurement per cursor
  execution (each ``insertmanyvalues`` page, which reuses one execution
  context), matching contrib's spans: deduplicated on the span, so a fetch
  that fails after the statement ended (``stream_results``, same span) records
  no second one.
- **Attributes.** Built from the connection, never from the span (an
  unsampled span has none) and never from the statement text:
  ``db.system.name`` (the semconv value of the dialect: ``mssql`` →
  ``microsoft.sql_server``), ``db.namespace``, ``server.address``,
  ``server.port`` (contrib's sources: from the URL when it has a host — a
  URL without a port gives none, the default port is not filled in — else
  PostgreSQL's driver connection info), and on a failure ``error.type`` (the driver's
  error code, else ``_OTHER``, as on the span) and ``db.response.status_code``
  (the accepted code). In the default ``database/dup`` mode also the legacy
  ``db.system`` (contrib's normalized vendor) and ``db.name``, as Go.
  Not written: ``db.operation.name`` and ``db.collection.name`` (semconv: not
  extracted from SQL text that may hold several; A57), ``db.query.summary``
  (owner ruling R2, 2026-12-01), ``db.namespace`` for SQLite (the file path,
  as on the span — Go writes none either).
- **Instrument.** Histogram ``db.client.operation.duration``, unit ``s``,
  buckets ``0.001 … 10`` (the semconv advice, as Go and Node.js), scope
  ``StaffOps.OtelHelper.Sql`` with the helper's version and schema URL 1.45.0
  (specs/semconv-v1.45 SV-D11; ``staffops_otel_helper.ext.sql`` without a schema
  URL before task SM14). The measurement is taken in the context of
  the statement's span, so a sampled span can be its exemplar.

Never raises into the instrumented call.
"""

from __future__ import annotations

import logging
import os
import threading
import time
import weakref
from typing import Any

from opentelemetry import metrics, trace

from staffops_otel_helper import _scope
from staffops_otel_helper._db_status import _ARM, semconv_system
from staffops_otel_helper._diag import warn_contained
from staffops_otel_helper._semconv import legacy_db_keys_enabled

_log = logging.getLogger("staffops_otel_helper._sql_metrics")

METRIC_NAME = "db.client.operation.duration"
SCOPE = _scope.SQL
#: semconv v1.45 advice for ``db.client.operation.duration`` (as XSAM otelsql and instrumentation-pg).
BUCKETS = (0.001, 0.005, 0.01, 0.05, 0.1, 0.5, 1.0, 5.0, 10.0)
_DESCRIPTION = "Duration of database client operations."
#: Set on the SQLAlchemy execution context: the start time, and the span already measured.
_START = "_staffops_db_start"
_DONE = "_staffops_db_measured"

_lock = threading.Lock()
_instrument: list = [(None, None)]  # one (MeterProvider it came from, histogram) tuple
#: Connection attributes per engine (no error keys); entries go with their engine.
_by_engine: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
_legacy: list = [None]  # legacy_db_keys_enabled(), read once per process


def _histogram() -> Any:
    """The histogram of the current global MeterProvider (re-created when the provider changes)."""
    provider = metrics.get_meter_provider()
    owner, histogram = _instrument[0]
    if owner is provider:
        return histogram
    with _lock:
        owner, histogram = _instrument[0]
        if owner is not provider:
            histogram = provider.get_meter(SCOPE, _scope.version() or None, _scope.SCHEMA_URL).create_histogram(
                METRIC_NAME, unit="s", description=_DESCRIPTION,
                explicit_bucket_boundaries_advisory=list(BUCKETS))
            _instrument[0] = (provider, histogram)
        return histogram


def _legacy_keys() -> bool:
    """The database semconv mode, read once per process (contrib also fixes it at its first instrument())."""
    if _legacy[0] is None:
        _legacy[0] = legacy_db_keys_enabled()
    return _legacy[0]


def vendor(dialect_name: Any) -> str:
    """contrib sqlalchemy's normalized vendor (``engine.py`` ``_normalize_vendor``): the legacy ``db.system``."""
    if not isinstance(dialect_name, str) or not dialect_name:
        return "db"
    if "sqlite" in dialect_name:
        return "sqlite"
    if "postgres" in dialect_name or dialect_name == "psycopg2":
        return "postgresql"
    return dialect_name


def connection_attributes(conn: Any, cursor: Any) -> dict:
    """The metric's connection attributes, from contrib's sources (``engine.py``, 0.63b0 to 0.67b1).

    The engine URL gives ``server.address`` / ``server.port`` / ``db.namespace``
    (``_get_attributes_from_url``); without a URL host, PostgreSQL reads the
    DBAPI connection's ``info`` (psycopg 2 and 3: ``host``, ``port``,
    ``dbname``; a Unix socket gives ``<dir>/.s.PGSQL.<port>`` and no port), as
    contrib's ``_get_attributes_from_cursor_or_conn``. SQLite: no namespace.
    """
    dialect = getattr(getattr(conn, "dialect", None), "name", None)
    system = vendor(dialect)
    url = getattr(getattr(conn, "engine", None), "url", None)
    host, port, namespace = getattr(url, "host", None), getattr(url, "port", None), getattr(url, "database", None)
    if not host and system == "postgresql":
        try:
            info = getattr(getattr(cursor, "connection", None), "info", None)
            if info:
                dbname, address = getattr(info, "dbname", None), postgres_address(info)
                namespace, (host, port) = dbname or namespace, address
        except Exception:  # noqa: BLE001 - psycopg 3 raises for a closed connection: the URL's values, no address
            pass
    return server_attributes(system, namespace, host, port)


def postgres_address(info: Any) -> tuple[Any, Any]:
    """Host and port of a psycopg 2 / 3 ``connection.info``; a Unix socket is ``<dir>/.s.PGSQL.<port>``, no port."""
    host, port = getattr(info, "host", None), getattr(info, "port", None)
    if isinstance(host, str) and host.startswith("/"):
        return (os.path.join(host, f".s.PGSQL.{port}") if port else None), None
    return host, port


def server_attributes(system: str, namespace: Any, host: Any, port: Any) -> dict:
    """The metric's labels of one connection (no error keys), for SQLAlchemy and the raw drivers.

    ``system`` is contrib's vendor name (:func:`vendor`); the legacy
    ``db.system`` / ``db.name`` follow the database opt-in.
    """
    legacy = _legacy_keys()
    out: dict = {"db.system.name": semconv_system(system)}
    if legacy:
        out["db.system"] = system
    if system != "sqlite" and isinstance(namespace, str) and namespace:
        out["db.namespace"] = namespace
        if legacy:
            out["db.name"] = namespace
    if isinstance(host, str) and host:
        out["server.address"] = host
        try:
            if port:
                out["server.port"] = int(port)
        except (TypeError, ValueError):
            pass
    return out


def _helper_span(context: Any) -> Any:
    """contrib's span of this execution when the helper wrapped it, else None."""
    span = getattr(context, "_otel_span", None)
    return span if callable(getattr(span, _ARM, None)) else None


def _cached_attributes(conn: Any, cursor: Any) -> dict:
    """``connection_attributes`` cached per engine, except when the PostgreSQL driver info was read."""
    engine = getattr(conn, "engine", None)
    try:
        cached = _by_engine.get(engine)
    except TypeError:  # not weak-referenceable / not hashable: computed each time
        return connection_attributes(conn, cursor)
    if cached is not None:
        return dict(cached)
    attributes = connection_attributes(conn, cursor)
    if getattr(getattr(engine, "url", None), "host", None) or attributes["db.system.name"] != "postgresql":
        try:
            _by_engine[engine] = dict(attributes)
        except TypeError:
            pass
    return attributes


def _record(context: Any, conn: Any, cursor: Any, failed: bool, code: str | None) -> None:
    if context is None:
        return
    start = getattr(context, _START, None)
    span = _helper_span(context)
    if start is None or span is None or getattr(context, _DONE, None) is span:
        return
    setattr(context, _DONE, span)
    duration = max(time.perf_counter() - start, 0.0)
    record(_cached_attributes(conn, cursor), duration, span, failed, code)


def record(attributes: dict, duration: float, span: Any, failed: bool, code: str | None) -> None:
    """One point in the context of ``span``, with the error keys of a failed call."""
    if failed:  # the span's rule (_db_status._set_sql_error_type): the accepted code, else _OTHER
        attributes = {**attributes, "error.type": code or "_OTHER"}
        if code is not None:
            attributes["db.response.status_code"] = code
    _histogram().record(duration, attributes, context=trace.set_span_in_context(span))


def _lost(error: Exception) -> None:
    warn_contained(
        _log, "sql:duration", error,
        "[OtelHelper] db.client.operation.duration was not recorded for a SQLAlchemy statement (%s).",
        type(error).__name__)


def before_cursor_execute(conn: Any, cursor: Any, statement: Any, parameters: Any, context: Any,
                          executemany: Any) -> None:
    """Start time of a statement (SQLAlchemy ``before_cursor_execute``)."""
    try:
        if context is not None:
            setattr(context, _START, time.perf_counter())
    except Exception as e:  # noqa: BLE001 - a listener must not change the call
        _lost(e)


def after_cursor_execute(conn: Any, cursor: Any, statement: Any, parameters: Any, context: Any,
                         executemany: Any) -> None:
    """A successful statement (SQLAlchemy ``after_cursor_execute``)."""
    try:
        _record(context, conn, cursor, False, None)
    except Exception as e:  # noqa: BLE001 - a listener must not change the call
        _lost(e)


def answered(exception_context: Any) -> None:
    """A statement the server answered whose row value the driver's converters rejected (:mod:`_row_values`)."""
    context = exception_context.execution_context  # it has the cursor, the exception context has none
    after_cursor_execute(exception_context.connection, getattr(context, "cursor", None), None, None, context, False)


def handle_error(exception_context: Any, code: str | None) -> None:
    """A failed statement, from the helper's ``handle_error`` listener with the error code it read once.

    ``code``: :func:`_db_status.sql_error_code` of the original exception (None → ``_OTHER``).
    A failed connect has no execution context: nothing.
    """
    try:
        execution_context = getattr(exception_context, "execution_context", None)
        if execution_context is None:
            return
        # The cursor gives the address when the URL has no host; the exception context has none.
        _record(execution_context, getattr(exception_context, "connection", None),
                getattr(execution_context, "cursor", None), True, code)
    except Exception as e:  # noqa: BLE001 - a listener must not change the call
        _lost(e)
