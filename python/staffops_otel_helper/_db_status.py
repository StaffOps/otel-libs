"""DB client span status rule shared by ``ext.sql`` and ``ext.redis`` (A25 R1, A26).

A failed database client span keeps the ERROR status code and drops its
description, in every language (contract design D1 "DB error status"). The
helper passes contrib instrumentors a TracerProvider wrapper scoped to their
own tracer; no SDK hook (a span processor cannot change the status).

Redis spans (``redis=True``, A26 fix rounds of 2026-11-03) also get:

- ``db.response.status_code`` and ``error.type``: a **known** reply code
  (:data:`REPLY_CODES`, the same allowlist in Go and Node), else
  ``error.type=_OTHER``. Resolved, in order, from the exception's
  ``status_code`` (redis-py 8.x sets it for the codes it maps, ``ERR``
  included, since it strips them from the message), the message's leading
  token (codes redis-py does not map stay in the text: ``WRONGTYPE``; an
  ERR-stripped text such as ``EXEC without MULTI`` or ``DUMP payload ...``
  starts with a word that is not a known code, so it is never taken for one),
  the exception class mapped back from ``BaseParser.EXCEPTION_CLASSES``
  (unambiguous ``ResponseError`` subclasses: ``NoPermissionError`` →
  ``NOPERM``), and — redis-py 5.x/7.x only, which has no ``status_code`` — a
  plain ``ResponseError`` without a known leading code reads as ``ERR``
  (redis-py removed it). A Lua
  ``error_reply`` whose first word is data is ``_OTHER`` on redis-py 8.x and
  ``ERR`` on older ones (indistinguishable there; never the word itself).
- ADR-014 (A52, contract design D16, amendment of 2026-12-08): an
  ``exception`` event with ``exception.type`` only, and one ERROR record per
  failed command or pipeline (:mod:`_call_failure`), sampled or not, with
  ``db.system.name``, ``db.response.status_code`` and ``error.type``. Its text
  is the reply without what it quotes (:func:`safe_redis_text`); a pipeline
  error, which redis-py annotates with ``Command # N (<command and its
  arguments>) of pipeline caused error: ...``, keeps the command name and one
  ``?`` per argument. None for an ``asyncio`` cancellation, a ``WatchError``
  (contrib: no failure) and a reply that a response callback or the decoder
  rejected (:mod:`_row_values`), whose span stays Unset.
- ``db.operation.name`` on command spans (A30, contract D1 "Redis
  ``db.operation.name``"): the command as contrib names the span (redis-py's
  first argument, ``SET``; ``FT.SEARCH`` / ``FT.CREATE``), written when the
  span ends; none on a pipeline span or a span without a command, as Go.

SQL spans (``redis=False``, contract D16, R12, task A44) also get, when they
end with status ERROR and carry no ``error.type`` yet, ``db.response.status_code``
and ``error.type`` set to the driver's error code (:func:`sql_error_code`), or
``error.type=_OTHER`` without an accepted code. The exception is captured in
the wrapped ``set_status(ERROR)`` from ``sys.exc_info()`` when its ``str()``
equals the status description (contrib sqlalchemy calls it from SQLAlchemy's
``handle_error``, inside the ``except``), and in a wrapped ``record_exception``
(the ``connect`` span). Values already on the span are never overwritten.
SQLite spans keep contrib's ``db.namespace`` / ``db.name`` (the file path,
documented residual), never used as a span name.

SQL query spans (the ones carrying the query text) get ``db.query.summary``
and are named by it, else by the target or ``db.system.name``, at ``end()``
(:func:`_name_query_span`; contract design D16, amendment of 2026-12-01,
task A57). Contrib's ``db.operation.name`` (its first word plus the database
name) is dropped on SQL spans (:func:`_drop_sql_operation_name`, owner ruling
R1 of 2026-12-01).

SQL spans also follow ADR-014 (task A36): a recorded exception (the
``connect`` span; contrib records none on statement spans) becomes an
``exception`` event with ``exception.type`` only, and a span that ended with
status ERROR writes one ERROR record in its context on the D15 channel
(``staffops_otel_helper.failure``) with the message, ``exception.type`` and
the stack trace (:func:`_emit_sql_record`). Unsampled spans too: contrib
reports nothing on them, so the helper's own SQLAlchemy ``handle_error``
listener (:func:`_sql_handle_error`) and ``start_as_current_span`` (the
``connect`` span) arm the record. A cancellation writes no log record.

SQL statements also record ``db.client.operation.duration`` (task A54,
:mod:`staffops_otel_helper._sql_metrics`), sampled or not, from the same
SQLAlchemy listeners.

contrib sqlalchemy's ``connect`` span (``Engine.connect``) is exported only when
the call fails (specs/semconv-v1.45 SV12, task SM15): until then it is a pending
span (:class:`_PendingConnect`) that keeps the start time and the attributes
contrib sets; a failure starts the real span with them, and the ADR-014 rules
above apply to it as before. Only the helper's SQLAlchemy tracer does this.
"""

from __future__ import annotations

import ast
import logging
import re
import sys
import threading
import time
from contextlib import contextmanager
from typing import Any, Iterator

from opentelemetry import trace
from opentelemetry.trace import Span, Status, StatusCode

from staffops_otel_helper import _scope
from staffops_otel_helper._call_failure import contained, write_call_record
from staffops_otel_helper._diag import warn_contained, warn_once_per_process
from staffops_otel_helper._failure import (
    db_exception_attributes,
    emit_exception_record,
    error_type,
    is_cancellation,
    row_value_attributes,
)
from staffops_otel_helper._record_text import safe_redis_text
from staffops_otel_helper._row_values import ANSWERED, rejected_row_value
from staffops_otel_helper._spans import is_recording, own_span
from staffops_otel_helper._sql_summary import query_span_name, query_summary

# Set on a contrib instrumentor singleton when the helper instrumented it with the wrapper.
_WRAPPED_MARK = "_staffops_error_status_dropped"

#: Known Redis reply codes (contract D1 "DB error status", A26 final round): the
#: error codes Redis 7.4 sends (``src/*.c``, e.g. server.c:1875 NOSCRIPT,
#: cluster.c:1186 CROSSSLOT, cluster.c:1205 MOVED/ASK) plus redis-py's
#: ``BaseParser.EXCEPTION_CLASSES`` keys. The same set in Go and Node.
REPLY_CODES = frozenset({
    "ASK", "BUSY", "BUSYGROUP", "BUSYKEY", "CLUSTERDOWN", "CROSSSLOT", "DENIED", "ERR", "EXECABORT", "INPROG",
    "INVALIDOBJ", "IOERR", "LOADING", "MASTERDOWN", "MISCONF", "MOVED", "NOAUTH", "NOGOODSLAVE", "NOGROUP",
    "NOMASTERLINK", "NOPERM", "NOPROTO", "NOQUORUM", "NOREPLICAS", "NOSCRIPT", "NOTBUSY", "OOM", "READONLY",
    "TRYAGAIN", "UNBLOCKED", "UNKILLABLE", "WRONGPASS", "WRONGTYPE",
})

_LEADING_TOKEN = re.compile(r"^([A-Z][A-Z0-9_]{0,31}) ")
# redis-py Pipeline.annotate_exception (sync and asyncio): "Command # N (SET k v) of pipeline caused error: ...".
_PIPELINE_HEAD = re.compile(r"Command # (\d{1,20}) \(")
_PIPELINE_CAUSE = ") of pipeline caused error: "
_UNKNOWN_REPLY = "(not shown)"
_MAX_PLACEHOLDERS = 32
_LITERAL_MAX = 4096

_FOREIGN = {
    "sql": ("SQLAlchemy", "failed statements may carry the database error text in their span status",
            "instrument_sql()"),
    "redis": ("Redis", "failed commands may carry the server error text in their span status",
              "instrument_redis()"),
    "aws": ("botocore", "failed AWS calls may carry the error text in their span status",
            "instrument_aws()"),
}

_log = logging.getLogger("staffops_otel_helper._db_status")


def warn_foreign(log: logging.Logger, kind: str) -> None:
    """Warn once that ``kind`` (``sql`` / ``redis`` / ``aws``) was instrumented by other code without the wrapper."""
    label, consequence, call = _FOREIGN[kind]
    warn_once_per_process(
        log, f"{kind}:instrumented-without-wrapper",
        f"[OtelHelper] {label} is already instrumented without the helper's tracer: {consequence}. "
        f"Call {call} (or setup_telemetry()) before instrumenting {label} elsewhere.",
    )


def _split_annotation(message: str) -> tuple[str, str, str] | None:
    """``(number, command and arguments, reply)`` of redis-py's pipeline annotation, or None.

    Found without a pattern over the whole text: before redis-py 7 it holds the complete arguments. An
    argument or the reply can hold the separator: then the reply is :data:`_UNKNOWN_REPLY`.
    """
    head = _PIPELINE_HEAD.match(message)
    end = message.rfind(_PIPELINE_CAUSE) if head is not None else -1
    if head is None or end < head.end():
        return None
    first = message.find(_PIPELINE_CAUSE, head.end())
    if first != end:
        return head.group(1), message[head.end():first], _UNKNOWN_REPLY
    return head.group(1), message[head.end():end], message[end + len(_PIPELINE_CAUSE):]


def sanitize_pipeline_message(message: str) -> str:
    """``Command # 2 (LPUSH k v) of pipeline ...`` → ``Command # 2 (LPUSH ? ?) of pipeline ...``; others unchanged.

    The ``?`` count is approximate (the arguments are split on spaces, so a
    value with spaces adds some) and at most :data:`_MAX_PLACEHOLDERS`; the values
    themselves are never kept. Any other text with ``of pipeline`` loses
    everything between ``(`` and ``) of pipeline``.
    """
    parts = _split_annotation(message)
    if parts is None:
        end = message.rfind(") of pipeline")
        start = message.find("(", 0, max(end, 0))
        return f"{message[:start]}(){message[end + 1:]}" if start >= 0 else message
    number, command, reply = parts
    name, _, arguments = command.partition(" ")
    count = arguments.count(" ") + 1 if arguments else 0
    shown = " ?" * min(count, _MAX_PLACEHOLDERS) + (" ..." if count > _MAX_PLACEHOLDERS else "")
    name = re.sub(r"[a-z]+", lambda x: x.group(0).upper(), name[:64])
    return f"Command # {number} ({name}{shown}{_PIPELINE_CAUSE}{reply}"


def _server_text(message: str) -> str:
    """The server's reply text; redis.asyncio annotates with ``exception.args`` (a tuple repr)."""
    parts = _split_annotation(message)
    if parts is None:
        return message
    tail = parts[2]
    if tail.startswith("(") and len(tail) < _LITERAL_MAX:
        try:
            args = ast.literal_eval(tail)
        except Exception:  # noqa: BLE001 - not a literal: keep the text
            return tail
        if isinstance(args, tuple) and args and isinstance(args[0], str):
            return args[0]
    return tail


def redis_record_text(message: str) -> str:
    """The text of a Redis failure record: :func:`safe_redis_text`, also inside a pipeline annotation."""
    if _split_annotation(message) is None:
        return safe_redis_text(sanitize_pipeline_message(message))
    return (sanitize_pipeline_message(message).partition(_PIPELINE_CAUSE)[0] + _PIPELINE_CAUSE
            + safe_redis_text(_server_text(message)))


def _redis_record_attributes(exception: BaseException) -> dict:
    code = redis_reply_code(exception, _server_text(_message(exception)))
    attributes = {"db.system.name": "redis", "error.type": code or "_OTHER"}
    if code is not None:
        attributes["db.response.status_code"] = code
    return attributes


def _message(exception: BaseException) -> str:
    """``args[0]`` when it is a str (redis-py's message), else ``str(exception)``."""
    args = getattr(exception, "args", ())
    return args[0] if args and isinstance(args[0], str) else str(exception)


def _leading_code(text: str) -> str | None:
    m = _LEADING_TOKEN.match(text)
    return m.group(1) if m else None


_CLASS_CODES: dict[type, str] | None = None


def _class_codes() -> dict[type, str]:
    """redis-py exception class → its reply code, from ``BaseParser.EXCEPTION_CLASSES``, when unambiguous.

    Only ``ResponseError`` subclasses (``AuthenticationError`` is a
    ``ConnectionError``, raised for socket failures too, and maps to several
    codes). Empty when redis-py is missing or the table changed shape.
    """
    global _CLASS_CODES
    if _CLASS_CODES is not None:
        return _CLASS_CODES
    found: dict[type, set[str]] = {}
    try:
        from redis._parsers.base import BaseParser
        from redis.exceptions import ResponseError

        for code, entry in BaseParser.EXCEPTION_CLASSES.items():
            classes = entry.values() if isinstance(entry, dict) else [entry]
            for cls in classes:
                if isinstance(cls, type) and issubclass(cls, ResponseError) and cls is not ResponseError:
                    found.setdefault(cls, set()).add(code)
    except Exception as e:  # noqa: BLE001 - redis-py missing, or another layout: no class mapping (A70)
        found = {}
        if not isinstance(e, ImportError) or sys.modules.get("redis") is not None:
            warn_contained(_log, "redis:reply-classes", e,
                           "[OtelHelper] redis-py's exception table could not be read (%s): Redis reply codes "
                           "come only from the reply text.", type(e).__name__)
    _CLASS_CODES = {cls: next(iter(codes)) for cls, codes in found.items() if len(codes) == 1}
    return _CLASS_CODES


def redis_reply_code(exception: BaseException | None, text: str) -> str | None:
    """The known reply code of a failed Redis call, or None (``_OTHER``); see the module docstring."""
    if exception is not None:
        status_code = getattr(exception, "status_code", None)
        if isinstance(status_code, str):
            return status_code if status_code in REPLY_CODES else None
    token = _leading_code(text)
    if token is not None and token in REPLY_CODES:
        return token
    if exception is None:
        return None
    code = _class_codes().get(type(exception))
    if code is not None:
        return code
    if hasattr(exception, "status_code"):  # redis-py 8.x: an unmapped code stays in the text
        return None
    try:
        from redis.exceptions import ResponseError
    except Exception as e:  # noqa: BLE001 - redis-py missing or another layout (A70)
        if not isinstance(e, ImportError) or sys.modules.get("redis") is not None:
            warn_contained(_log, "redis:response-error", e,
                           "[OtelHelper] redis.exceptions.ResponseError could not be imported (%s): a plain "
                           "Redis error reply gets no ERR code.", type(e).__name__)
        return None
    # redis-py < 8 strips ERR and leaves no trace of it: a plain ResponseError
    # without a known leading code was an ERR reply (or a Lua word, then ERR too).
    return "ERR" if type(exception) is ResponseError and text != _UNKNOWN_REPLY else None


_SQLSTATE = re.compile(r"[0-9A-Z]{5}")
_POSTGRES_SYSTEMS = frozenset({"postgresql"})
_MYSQL_SYSTEMS = frozenset({"mysql", "mariadb"})


def _sqlstate(value: Any) -> str | None:
    """``value`` when it is a SQLSTATE: five of ``0-9A-Z`` with at least one digit (rejects ``EPIPE``)."""
    if isinstance(value, str) and _SQLSTATE.fullmatch(value) and any(c.isdigit() for c in value):
        return value
    return None


def _mysql_number(value: Any) -> str | None:
    """``value`` as a decimal string when it is a MySQL server error number.

    Accepted: an ``int`` 1–65535 outside the 2000–2999 client range.
    """
    if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 65535 and not 2000 <= value <= 2999:
        return str(value)
    return None


def _safe_getattr(obj: Any, name: str) -> Any:
    try:
        return getattr(obj, name, None)
    except Exception:  # noqa: BLE001 - a property that raises: no value
        return None


def _postgres_code(exc: BaseException) -> str | None:
    # psycopg2 ``pgcode``, psycopg 3 and asyncpg ``sqlstate``, psycopg 2/3 ``diag.sqlstate``.
    for value in (_safe_getattr(exc, "pgcode"), _safe_getattr(exc, "sqlstate"),
                  _safe_getattr(_safe_getattr(exc, "diag"), "sqlstate")):
        code = _sqlstate(value)
        if code is not None:
            return code
    return None


def _mysql_code(exc: BaseException) -> str | None:
    # pymysql and mysqlclient: ``args[0]`` is the error number.
    args = _safe_getattr(exc, "args")
    return _mysql_number(args[0]) if isinstance(args, tuple) and args else None


def sql_error_code(exc: BaseException | None, system: Any) -> str | None:
    """The accepted error code of a failed SQL call, or None (``error.type=_OTHER``) (D16, A44).

    ``system`` is the span's ``db.system.name`` / ``db.system``. PostgreSQL:
    ``pgcode``, then ``sqlstate``, then ``diag.sqlstate``, accepted only as a
    SQLSTATE (``^[0-9A-Z]{5}$`` with at least one digit). MySQL / MariaDB:
    ``args[0]`` when it is an int 1–65535 outside the client range 2000–2999.
    The exception is read first, then its ``__cause__`` (asyncpg through
    SQLAlchemy's adapted error); an ``OSError`` candidate is skipped (its
    ``args[0]`` is an errno). Any other system: None. Never raises.
    """
    if exc is None:
        return None
    if system in _POSTGRES_SYSTEMS:
        read = _postgres_code
    elif system in _MYSQL_SYSTEMS:
        read = _mysql_code
    else:
        return None
    for candidate in (exc, _safe_getattr(exc, "__cause__")):
        # An OSError (ConnectionResetError 104 under aiomysql's 2013) carries an errno, never a code, and a
        # builtin exception is no driver's (SystemExit(1), KeyError(1146)).
        if isinstance(candidate, BaseException) and not isinstance(candidate, OSError) \
                and type(candidate).__module__ != "builtins":
            try:
                code = read(candidate)
            except Exception:  # noqa: BLE001 - a shape this helper does not know: no code
                code = None
            if code is not None:
                return code
    return None


def _is_driver_error(exc: Any, error: Any = None) -> bool:
    """``exc`` is of the PEP 249 ``Error`` class ``error``; without one, of a class that descends from such a class."""
    if isinstance(error, type):
        return isinstance(exc, error)
    return any(cls.__name__ == "Error" or cls.__name__.endswith("MySQLError") for cls in type(exc).__mro__)


def driver_error_code(exc: BaseException | None, system: Any, error: Any = None) -> str | None:
    """:func:`sql_error_code` for an exception that may be the application's.

    A SQLSTATE is checked by its attribute and its shape. MySQL's code is
    ``args[0]``, which any exception can have, so it is read only from a driver
    error: the exception or its ``__cause__`` (a ``handle_error`` listener of
    the application may replace the driver's exception). ``error``: the driver's
    ``Error`` class, when known.
    """
    if system not in _MYSQL_SYSTEMS:
        return sql_error_code(exc, system)
    for candidate in (exc, _safe_getattr(exc, "__cause__")):
        if isinstance(candidate, BaseException) and _is_driver_error(candidate, error):
            return sql_error_code(candidate, system)
    return None


def _set_sql_error_type(span: Span, exception: BaseException | None, known: tuple | None = None) -> None:
    """At the end of a SQL span: ``db.response.status_code`` and ``error.type`` when ERROR and absent (A44).

    ``known``: ``(code,)`` already read from ``exception`` by the ``handle_error``
    listener (A54 fix round: one :func:`sql_error_code` call per failure).
    """
    if not span.is_recording():
        return
    status = getattr(span, "status", None)
    if status is None or status.status_code is not StatusCode.ERROR:
        return
    attributes = getattr(span, "attributes", None) or {}
    if "error.type" in attributes:
        return
    preset = attributes.get("db.response.status_code")
    if preset is not None:  # set upstream: error.type SHOULD match it (semconv)
        span.set_attribute("error.type", str(preset))
        return
    code = known[0] if known is not None else driver_error_code(
        exception, attributes.get("db.system.name", attributes.get("db.system")))
    if code is not None:
        span.set_attribute("db.response.status_code", code)
    span.set_attribute("error.type", code or "_OTHER")


#: Set on a wrapped SQL span: the hook the helper's ``handle_error`` listener and
#: ``start_as_current_span`` call for a failure contrib does not report (unsampled spans).
_ARM = "_staffops_arm_failure"

#: Span attributes copied into the record (A36 review: DB records can be told apart).
_RECORD_KEYS = ("db.system.name", "db.response.status_code", "error.type")


#: SQLAlchemy dialect names → semconv ``db.system.name`` values (semconv v1.45.0, unchanged since v1.43.0;
#: A36 review N4). Others are kept as they are. The record uses these; the span keeps contrib's value.
_SEMCONV_SYSTEMS = {
    "mssql": "microsoft.sql_server",
    "oracle": "oracle.db",
    "postgresql": "postgresql",
    "mysql": "mysql",
    "mariadb": "mariadb",
    "sqlite": "sqlite",
}


def semconv_system(name: str) -> str:
    """The semconv ``db.system.name`` value of a SQLAlchemy dialect name (unknown names unchanged)."""
    return _SEMCONV_SYSTEMS.get(name, name)


def _record_db_attributes(span: Span, exception: BaseException | None, system: Any,
                          known: tuple | None = None) -> dict:
    """``db.system.name``, ``db.response.status_code`` and ``error.type`` for the record.

    A recording span gives its own values (``db.system.name``, else the legacy
    ``db.system``; the codes set by :func:`_set_sql_error_type`). An unsampled
    span has none: the dialect name the listener saw and the code read from
    the exception (``known``, else :func:`sql_error_code`; none: ``_OTHER``).
    """
    attributes = getattr(span, "attributes", None) if span.is_recording() else None
    if attributes:
        out = {k: str(attributes[k]) for k in _RECORD_KEYS if attributes.get(k) is not None}
        if "db.system.name" not in out and attributes.get("db.system") is not None:
            out["db.system.name"] = str(attributes["db.system"])
        if "db.system.name" in out:
            out["db.system.name"] = semconv_system(out["db.system.name"])
        elif isinstance(system, str) and system:
            out["db.system.name"] = semconv_system(system)
        return out
    out = {}
    if isinstance(system, str) and system:
        out["db.system.name"] = semconv_system(system)
    code = known[0] if known is not None else driver_error_code(exception, system)
    if code is not None:
        out["db.response.status_code"] = code
    out["error.type"] = code or "_OTHER"
    return out


def _emit_sql_record(span: Span, exception: BaseException | None, description: str | None,
                     system: Any = None, known: tuple | None = None) -> None:
    """The correlated ERROR record of a failed SQL span (ADR-014, task A36), in the span's context.

    With the captured exception: its ``str()`` as body, ``exception.type``
    (the D15 ``error_type``, also the event's), ``exception.message`` and
    ``exception.stacktrace`` (:func:`_failure.db_exception_attributes`: the
    caller's stack above the traceback, helper and contrib frames dropped, cut
    in the middle above 12 KiB). Without one: the dropped status description
    as body and ``exception.message`` only. Neither: no record. Always the
    ``_RECORD_KEYS`` (:func:`_record_db_attributes`).
    """
    if exception is not None:
        # A row value that stopped the call (_row_values): the type and the frames, none of the text.
        build = row_value_attributes if rejected_row_value(exception) else db_exception_attributes
        message, attributes = build(exception, error_type(exception))
    elif description:
        message, attributes = description, {"exception.message": description}
    else:
        return
    attributes.update(_record_db_attributes(span, exception, system, known))
    emit_exception_record(span, message, attributes)


def _in_context_chain(exception: BaseException, head: BaseException | None) -> bool:
    """``exception`` is ``head`` or in its ``__context__`` chain (bounded, cycle-safe)."""
    seen = 0
    while head is not None and seen < 64:
        if head is exception:
            return True
        head = head.__context__
        seen += 1
    return False


def _name_query_span(span: Span) -> None:
    """Name a SQL query span per semconv v1.45 (contract design D16, amendment of 2026-12-01, task A57).

    A span that carries the query text (``db.query.text``, else the legacy
    ``db.statement``) gets ``db.query.summary`` (:func:`query_summary`, unless
    already set) and that summary as its name; without one, the
    :func:`query_span_name` fallback (``db.namespace``, else ``server.address``,
    else ``db.system.name``). Contrib names it ``{first word} {db name}``
    (``engine.py`` ``_operation_name``). The ``connect`` span carries no text and
    keeps its name. Called at ``end()``, before the SDK freezes the span.
    """
    if not span.is_recording():
        return
    attributes = getattr(span, "attributes", None)
    if attributes is None:
        return
    text = attributes.get("db.query.text")
    if text is None:
        text = attributes.get("db.statement")
    summary = attributes.get("db.query.summary")
    if not isinstance(text, str):
        if summary and isinstance(summary, str):  # a raw driver call whose text is not written (_dbapi)
            span.update_name(summary)
        return
    if not isinstance(summary, str) or not summary:
        system = attributes.get("db.system.name") or attributes.get("db.system")
        summary = query_summary(text, system)
        if summary:
            span.set_attribute("db.query.summary", summary)
    name = summary or query_span_name(attributes)
    if name:
        span.update_name(name)


#: Contrib sqlalchemy's ``db.operation.name``: its span name, the statement's first word plus the
#: database name (``engine.py`` ``_set_db_operation``); semconv says it SHOULD NOT be extracted from
#: multi-operation SQL text. Dropped on SQL spans (owner ruling R1 of 2026-12-01, task A57).
_SQL_DROPPED = "db.operation.name"


def _drop_sql_operation_name(span: Span) -> None:
    """Make ``set_attribute`` / ``set_attributes`` of a SQL span ignore ``db.operation.name`` (A57, ruling R1)."""
    original_set = getattr(span, "set_attribute", None)
    original_set_many = getattr(span, "set_attributes", None)
    if original_set is None or original_set_many is None:
        return

    def set_attribute(key: str, value: Any) -> None:
        if key != _SQL_DROPPED:
            original_set(key, value)

    def set_attributes(attributes: Any) -> None:
        try:
            kept = {k: v for k, v in dict(attributes).items() if k != _SQL_DROPPED}
        except Exception:  # noqa: BLE001 - not a mapping: as given
            original_set_many(attributes)
            return
        original_set_many(kept)

    span.set_attribute = set_attribute  # type: ignore[method-assign]
    span.set_attributes = set_attributes  # type: ignore[method-assign]


def _drop_error_description(span: Span, redis: bool = False) -> Span:
    """Make ``span.set_status`` keep the ERROR code and drop its description (A25 R1, A26).

    contrib sqlalchemy sets ``Status(ERROR, str(exc))`` (``engine.py``
    ``_handle_error``), and ``trace.use_span`` sets ``"<type>: <exc>"`` on the
    ``connect`` span and on every contrib redis span (``start_as_current_span``):
    database error text can quote a statement value, Redis errors a command
    argument (``unknown command 'X', with args beginning with: '<arg>'``). Go
    and Node leave the description empty too. A recorded exception becomes an
    event with its type only (ADR-014). For Redis the record is written by the
    tracer, where the exception leaves the call. SQL spans
    (``redis=False``) also capture the exception, write ``error.type`` at
    ``end()`` (A44), keep a type-only exception event and write the
    correlated record (A36, module docstring).
    """
    # The tracer writes the record of an unsampled Redis call; a SQL span writes its own (A36). Never on
    # a span object another call may share (_spans).
    owned = own_span(span) if not redis or is_recording(span) else None
    if owned is None:
        return span
    span = owned
    original_status = span.set_status
    original_record = getattr(span, "record_exception", None)
    original_end = getattr(span, "end", None)
    original_add_event = getattr(span, "add_event", None)
    typed = [False]  # error.type already set by record_exception (Redis)
    captured: list = [None]  # the failed call's exception (SQL, A44), released at end()
    known: list = [None]  # (code,) read by the handle_error listener for captured[0] (A54)
    # SQL (A36): failed (set_status(ERROR) or an armed failure), the description, the dialect name,
    # end() done, record written (one per span).
    failed: list = [False, None]
    system: list = [None]
    ended = [False]
    written = [False]
    # The exception active when the span ended (A36 review N1): a late arm must belong to it.
    end_exc: list = [None]

    def write_record() -> None:
        if written[0] or not failed[0] or (captured[0] is not None and is_cancellation(captured[0])):
            return
        written[0] = True
        try:
            _emit_sql_record(span, captured[0], failed[1], system[0], known[0])
        except Exception as e:  # noqa: BLE001 - never raise into the instrumented call
            warn_contained(
                _log, "sql:record", e,
                "[OtelHelper] the log record of a failed database call was not written (%s).", type(e).__name__)
        finally:
            captured[0] = None

    def arm_failure(exception: BaseException, dialect: Any = None, system_only: bool = False,
                    code: tuple | None = None) -> None:
        """A failure contrib may not report (an unsampled span): the record is written anyway (A36).

        After ``end()`` only the failure the span ended with is armed (the
        exception active at end time, or one in its ``__context__`` chain):
        a fetch that fails after a statement span ended successfully
        (``stream_results``, ``yield_per``) reaches the same execution
        context, and must not mark that span. ``system_only``: just the
        dialect name (a failed connect, seen by the listener).
        """
        if system[0] is None and dialect is not None:
            system[0] = dialect
        if code is not None and known[0] is None and not ended[0]:
            known[0] = code
        if system_only or not isinstance(exception, BaseException) or is_cancellation(exception):
            return
        if ended[0] and not _in_context_chain(exception, end_exc[0]):
            return
        if captured[0] is None:
            captured[0] = exception
        if code is not None and known[0] is None and captured[0] is exception:
            known[0] = code
        failed[0] = True
        if ended[0]:
            write_record()  # the listener ran after contrib ended the span

    def reported(status: Status | StatusCode, description: str | None) -> BaseException | None:
        # contrib sqlalchemy: Status(ERROR, str(exc)) from handle_error, inside SQLAlchemy's except.
        text = status.description if isinstance(status, Status) else description
        active = sys.exc_info()[1]
        return active if active is not None and text is not None and str(active) == text else None

    def answered(status: Status | StatusCode, description: str | None) -> bool:
        try:
            return not failed[0] and rejected_row_value(reported(status, description)) == ANSWERED
        except Exception:  # noqa: BLE001 - str() of a foreign exception may raise: a failure
            return False

    def set_error_type(exception: BaseException | None, text: str) -> None:
        code = redis_reply_code(exception, text)
        if code is not None:
            span.set_attribute("db.response.status_code", code)
        span.set_attribute("error.type", code or "_OTHER")
        typed[0] = True

    def set_status(status: Status | StatusCode, description: str | None = None) -> None:
        code = status.status_code if isinstance(status, Status) else status
        if code is not StatusCode.ERROR:
            original_status(status, description)
            return
        if redis and not typed[0]:
            try:
                text = (status.description if isinstance(status, Status) else description) or ""
                # use_span writes "<ExceptionType>: <message>".
                set_error_type(None, _server_text(text.split(": ", 1)[1] if ": " in text else text))
            except Exception as e:  # noqa: BLE001 - never raise into the instrumented call
                contained("Redis", "its span has no error.type", e)
        elif not redis and ended[0]:
            pass  # a status set after end() (contrib on a later fetch failure): not this span's failure
        elif not redis and answered(status, description):
            return  # contrib sqlalchemy reports a rejected row value as a failed statement: it is none
        elif not redis:
            failed[0] = True
            text = status.description if isinstance(status, Status) else description
            if failed[1] is None and isinstance(text, str) and text:
                failed[1] = text
            if captured[0] is None:
                try:
                    captured[0] = reported(status, description)
                except Exception:  # noqa: BLE001 - str() of a foreign exception may raise
                    # The application's value, not the helper's failure (design D16 amendment
                    # 2026-12-09, rule 5): not reported; the record keeps the status text.
                    pass
        original_status(Status(StatusCode.ERROR))

    def record_sql_exception(exception: BaseException, attributes: Any = None, timestamp: int | None = None,
                             escaped: bool = False) -> None:
        # ADR-014 (A36): the event keeps exception.type only; the detail goes to the record at end().
        if captured[0] is None and isinstance(exception, BaseException):
            captured[0] = exception
        try:
            original_add_event("exception", {"exception.type": error_type(exception)}, timestamp=timestamp)
        except Exception as e:  # noqa: BLE001 - never the raw text, never a raise
            contained("SQL", "its span has no exception event", e)

    def end_sql(*args: Any, **kwargs: Any) -> None:
        try:
            _set_sql_error_type(span, captured[0], known[0])
        except Exception as e:  # noqa: BLE001 - never raise into the instrumented call
            warn_contained(
                _log, "sql:error-type", e,
                "[OtelHelper] a failed database span has no error.type (%s).", type(e).__name__)
        if ended[0]:  # a second end() (contrib on a later fetch failure): the SDK ignores it
            original_end(*args, **kwargs)
            return
        ended[0] = True
        end_exc[0] = sys.exc_info()[1]
        write_record()
        try:
            _name_query_span(span)
        except Exception as e:  # noqa: BLE001 - never raise into the instrumented call
            warn_contained(
                _log, "sql:span-name", e,
                "[OtelHelper] a SQL query span could not be named from its statement (%s); it keeps "
                "the instrumentation's name.", type(e).__name__,
            )
        original_end(*args, **kwargs)

    def record_redis_exception(exception: BaseException, attributes: Any = None, timestamp: int | None = None,
                               escaped: bool = False) -> None:
        try:
            if not typed[0]:
                set_error_type(exception, _server_text(_message(exception)))
        except Exception as e:  # noqa: BLE001 - never raise into the instrumented call
            contained("Redis", "its span has no error.type", e)
        try:
            original_add_event("exception", {"exception.type": error_type(exception)}, timestamp=timestamp)
        except Exception as e:  # noqa: BLE001
            contained("Redis", "its span has no exception event", e)

    try:
        span.set_status = set_status  # type: ignore[method-assign]
        if redis and original_add_event is not None:
            span.record_exception = record_redis_exception  # type: ignore[method-assign]
        if not redis:
            if original_record is not None and original_add_event is not None:
                span.record_exception = record_sql_exception  # type: ignore[method-assign]
            _drop_sql_operation_name(span)
            if original_end is not None:
                span.end = end_sql  # type: ignore[method-assign]
                setattr(span, _ARM, arm_failure)
    except AttributeError:  # a span type with __slots__: left as it is
        pass
    return span


#: contrib redis span names that are not the command (``util.py`` ``_build_span_name``).
_REDIS_RENAMED = {"redis.search": "FT.SEARCH", "redis.create_index": "FT.CREATE"}


def redis_operation_name(span_name: str) -> str | None:
    """``db.operation.name`` of a contrib redis command span named ``span_name`` (A30), or ``None``.

    contrib names a command span by the first command argument as redis-py
    sends it (``SET``), except ``FT.SEARCH`` / ``FT.CREATE`` (``redis.search``,
    ``redis.create_index``), and a span without a command by the database
    number; pipeline spans are recognized by ``db.redis.pipeline_length`` at
    end (no operation name, as Go).
    """
    if not isinstance(span_name, str) or not span_name or span_name.isdigit() or span_name == "redis":
        return None
    return _REDIS_RENAMED.get(span_name, span_name)


def _set_operation_name_at_end(span: Span, span_name: str) -> Span:
    """Write ``db.operation.name`` on a command span when it ends (contract D1 "Redis ``db.operation.name``", A30)."""
    operation = redis_operation_name(span_name)
    original_end = getattr(span, "end", None)
    if operation is None or original_end is None or not is_recording(span):
        return span

    def end(end_time: int | None = None) -> None:
        try:
            attributes = getattr(span, "attributes", None) or {}
            if "db.redis.pipeline_length" not in attributes and "db.operation.name" not in attributes:
                span.set_attribute("db.operation.name", operation)
        except Exception as e:  # noqa: BLE001 - never raise into the instrumented call
            contained("Redis", "its span has no db.operation.name", e)
        original_end(end_time=end_time)

    try:
        span.end = end  # type: ignore[method-assign]
    except AttributeError:  # a span type with __slots__: left as it is
        pass
    return span


#: Frames between the failure handler and the caller of the instrumented method.
_BETWEEN = ("staffops_otel_helper", "opentelemetry", "contextlib", "wrapt", "redis.commands")


def _sent_by_cluster_client() -> bool:
    """Whether redis-py's cluster client, not the application, called the instrumented method (it has its own span).

    It sends the failed commands of a pipeline again one by one, and asks the nodes
    for the topology: the application's call reports the failure when it is final.
    """
    frame = sys._getframe(1)
    while frame is not None:
        module = frame.f_globals.get("__name__") or ""
        if not module.startswith(_BETWEEN):
            return module in ("redis.cluster", "redis.asyncio.cluster")
        frame = frame.f_back
    return False


class _PendingConnect(trace.NonRecordingSpan):
    """contrib sqlalchemy's ``connect`` span while ``Engine.connect`` runs (SV12, SM15).

    It is current during the call with the caller's span context, so a span
    started inside has the caller's span as parent. It reports recording, so
    contrib sets the attributes it would set on the real span, and keeps them.
    The helper's ``handle_error`` listener arms it (a failed connect: the
    dialect name); the arms are replayed on the real span. Nothing outlives the
    call: the object is local to :meth:`_ErrorDescriptionDroppingTracer._connect_on_error`.
    """

    def __init__(self, parent: trace.SpanContext, attributes: Any) -> None:
        super().__init__(parent)
        self.attributes: dict = dict(attributes or {})
        self.arms: list = []
        setattr(self, _ARM, lambda *args, **kwargs: self.arms.append((args, kwargs)))

    def is_recording(self) -> bool:
        return True

    def set_attribute(self, key: str, value: Any) -> None:
        self.attributes[key] = value

    def set_attributes(self, attributes: Any) -> None:
        self.attributes.update(attributes)


class _ErrorDescriptionDroppingTracer(trace.Tracer):
    """Tracer for a DB instrumentation (SQLAlchemy, Redis): its spans drop the ERROR description.

    ``connect_on_error``: contrib sqlalchemy's tracer, whose ``connect`` span is
    exported only when the call fails (SV12, SM15).
    """

    def __init__(self, tracer: trace.Tracer, redis: bool = False, connect_on_error: bool = False) -> None:
        self._tracer = tracer
        self._redis = redis
        self._connect_on_error = connect_on_error

    def start_span(self, *args: Any, **kwargs: Any) -> Span:
        span = _drop_error_description(self._tracer.start_span(*args, **kwargs), redis=self._redis)
        if self._redis:
            span = _set_operation_name_at_end(span, kwargs.get("name", args[0] if args else None))
        return span

    @contextmanager
    def start_as_current_span(  # type: ignore[override]
        self,
        name: str,
        context: Any = None,
        kind: trace.SpanKind = trace.SpanKind.INTERNAL,
        attributes: Any = None,
        links: Any = None,
        start_time: int | None = None,
        record_exception: bool = True,
        set_status_on_exception: bool = True,
        end_on_exit: bool = True,
    ) -> Iterator[Span]:
        if self._connect_on_error and name == "connect" and kind is trace.SpanKind.CLIENT and end_on_exit \
                and start_time is None:
            with self._connect_on_error_only(name, context, kind, attributes, links, record_exception,
                                             set_status_on_exception) as pending:
                yield pending
            return
        span = self.start_span(name=name, context=context, kind=kind, attributes=attributes, links=links,
                               start_time=start_time, record_exception=record_exception,
                               set_status_on_exception=set_status_on_exception)
        # With a failure rule, use_span only makes the span current and ends it.
        own = self._reports_failures
        with trace.use_span(span, end_on_exit=end_on_exit, record_exception=record_exception and not own,
                            set_status_on_exception=set_status_on_exception and not own) as current:
            try:
                yield current
            except BaseException as exc:
                if own:
                    self._call_failed(current, exc, attributes)
                    raise
                # use_span records nothing on an unsampled span (the connect span): arm the
                # A36 record; the cancellation rule is applied by the arm hook.
                if not current.is_recording():
                    arm = getattr(current, _ARM, None)
                    if callable(arm):
                        arm(exc)
                raise
            self._call_returned(current)

    @contextmanager
    def _connect_on_error_only(self, name: str, context: Any, kind: trace.SpanKind, attributes: Any, links: Any,
                               record_exception: bool, set_status_on_exception: bool) -> Iterator[Span]:
        """contrib sqlalchemy's ``connect`` span, exported only when the call fails (SV12, SM15).

        A successful ``Engine.connect`` (a pool checkout, or a new connection)
        has no span. A failure starts the real span with the call's start time,
        the caller's context and contrib's attributes, then fails it exactly as
        ``start_as_current_span`` does (``use_span``: the type-only event, ERROR,
        ``error.type``, one record, sampled or not), so the failure is never
        hidden.
        """
        started = time.time_ns()
        pending = _PendingConnect(trace.get_current_span(context).get_span_context(), attributes)
        try:
            with trace.use_span(pending, end_on_exit=False, record_exception=False, set_status_on_exception=False):
                yield pending
        except BaseException as exc:
            span = arm = None
            try:
                span = self.start_span(name=name, context=context, kind=kind, attributes=pending.attributes,
                                       links=links, start_time=started, record_exception=record_exception,
                                       set_status_on_exception=set_status_on_exception)
                arm = getattr(span, _ARM, None)
                for args, kwargs in pending.arms if callable(arm) else ():
                    arm(*args, **kwargs)
            except Exception as e:  # noqa: BLE001 - the application gets its own exception
                warn_contained(
                    _log, "sql:connect-span", e,
                    "[OtelHelper] a failed SQLAlchemy connect may have no span or log record (%s).",
                    type(e).__name__)
            if span is None:
                raise
            with trace.use_span(span, end_on_exit=True, record_exception=record_exception,
                                set_status_on_exception=set_status_on_exception) as current:
                # As start_as_current_span: use_span records nothing on an unsampled span.
                if not current.is_recording() and callable(arm):
                    arm(exc)
                raise

    @property
    def _reports_failures(self) -> bool:
        """Whether :meth:`_call_failed` replaces what ``use_span`` does with an exception."""
        return self._redis

    def _call_returned(self, span: Span) -> None:
        """The call inside ``start_as_current_span`` raised nothing."""

    def _call_failed(self, span: Span, exception: BaseException, attributes: Any) -> None:
        """``exception`` leaves a Redis call: the span's status and event, and the record (A52). Never raises."""
        # use_span reports no BaseException: an asyncio cancellation leaves the span Unset.
        if not isinstance(exception, Exception) or rejected_row_value(exception) == ANSWERED:
            return
        try:
            if is_recording(span):
                span.record_exception(exception)
                span.set_status(Status(StatusCode.ERROR))
        except Exception as e:  # noqa: BLE001 - the application gets its own exception
            contained("Redis", "its span has no ERROR status", e)
        if not _sent_by_cluster_client():
            write_call_record("Redis", span, exception, lambda: _redis_record_attributes(exception), redis_record_text)


class _ErrorDescriptionDroppingTracerProvider(trace.TracerProvider):
    """Wraps the global TracerProvider (resolved lazily by the API proxy when it is not set yet)."""

    def __init__(self, provider: trace.TracerProvider, redis: bool = False, connect_on_error: bool = False) -> None:
        self._provider = provider
        self._redis = redis
        self._connect_on_error = connect_on_error

    def get_tracer(self, *args: Any, **kwargs: Any) -> trace.Tracer:
        # Under the helper's scope, contrib's schema URL kept (specs/semconv-v1.45 SV-D11).
        scope = _scope.REDIS if self._redis else _scope.SQL
        return _ErrorDescriptionDroppingTracer(_scope.get_tracer(self._provider, scope, *args, **kwargs),
                                               redis=self._redis, connect_on_error=self._connect_on_error)


def _sql_handle_error(context: Any) -> None:
    """The helper's SQLAlchemy ``handle_error`` listener (A36): arms the record of a wrapped span.

    contrib sqlalchemy (0.63b0 to 0.67b1, ``engine.py`` ``_handle_error``)
    reports a failed statement only when its span records; this listener reads
    the same span (``context.execution_context._otel_span``, the attribute both
    versions set in ``_before_cur_exec``) and arms it with the original
    exception and the dialect name, sampled or not. A sampled span then still
    writes one record (no duplicate). For a failed connect (no execution
    context) it gives contrib's current ``connect`` span the dialect name only;
    the ``connect`` wrapper arms the failure. It then records the failed
    statement's ``db.client.operation.duration`` (A54, :mod:`_sql_metrics`).
    Never raises.
    """
    try:
        dialect = getattr(getattr(context, "dialect", None), "name", None)
        execution_context = getattr(context, "execution_context", None)
        if execution_context is None:
            # A failed connect: no execution context; contrib's connect span is current.
            arm = getattr(trace.get_current_span(), _ARM, None)
            if callable(arm):
                arm(context.original_exception, dialect, system_only=True)
            return
        arm = getattr(getattr(execution_context, "_otel_span", None), _ARM, None)
        if not callable(arm):
            return
        from staffops_otel_helper import _sql_metrics

        # An executemany stops at the value (a cursor class may implement it, so the driver's own is not
        # always in the traceback). This listener runs before contrib's: the armed span then keeps its ERROR.
        if rejected_row_value(context.original_exception) == ANSWERED \
                and not getattr(execution_context, "executemany", False):
            _sql_metrics.answered(context)
            return
        # One code per failure, shared by the span (A44) and the duration metric (A54).
        module = getattr(context.dialect, "loaded_dbapi", None) or getattr(context.dialect, "dbapi", None)  # 2.0, 1.4
        code = (driver_error_code(context.original_exception, _sql_metrics.vendor(dialect),
                                  getattr(module, "Error", None)),)
        arm(context.original_exception, dialect, code=code)
        _sql_metrics.handle_error(context, code[0])
    except Exception as e:  # noqa: BLE001 - a listener must not change the failing call
        warn_contained(
            _log, "sql:handle-error", e,
            "[OtelHelper] a failed SQLAlchemy statement was not fully reported (%s): its log record or its "
            "db.client.operation.duration point may be missing.", type(e).__name__)


_LISTENER_INSTALLED = [False]
_LISTENER_LOCK = threading.Lock()


def install_sql_error_listener() -> None:
    """Listen to ``handle_error`` on every SQLAlchemy Engine, once per process (A36). No SQLAlchemy: nothing.

    Also ``before_cursor_execute`` / ``after_cursor_execute`` for the statement
    duration metric (A54, :mod:`_sql_metrics`). Thread-safe (a lock). The
    listeners stay registered after ``SQLAlchemyInstrumentor().uninstrument()``:
    they then find no wrapped span (contrib sets no ``_otel_span``) and do nothing.
    """
    with _LISTENER_LOCK:
        if _LISTENER_INSTALLED[0]:
            return
        try:
            from sqlalchemy import event
            from sqlalchemy.engine import Engine
        except Exception:  # noqa: BLE001 - the [sql] extra is not installed
            return
        from staffops_otel_helper import _sql_metrics

        # Not insert=True: measured 2026-12-01 (SQLAlchemy 2.0), the Engine target resolves to the
        # Dialect class-level handle_error and insert= leaves the registration order unchanged.
        event.listen(Engine, "handle_error", _sql_handle_error)
        # db.client.operation.duration (A54): start and successful end of each statement.
        event.listen(Engine, "before_cursor_execute", _sql_metrics.before_cursor_execute)
        event.listen(Engine, "after_cursor_execute", _sql_metrics.after_cursor_execute)
        _LISTENER_INSTALLED[0] = True


def wrapped_instrument_kwargs(redis: bool = False, sqlalchemy: bool = False) -> dict:
    """``instrument()`` kwargs every helper path uses for contrib sqlalchemy and redis (A25 R1, A26).

    ``sqlalchemy``: contrib sqlalchemy's own provider, whose ``connect`` span is
    exported only when the call fails (SV12, SM15); the raw drivers (:mod:`_dbapi`)
    use the plain SQL one.

    Shared by ``instrument_sql()``, ``instrument_redis()`` and the deprecated
    ``SQL`` / ``REDIS`` flags of ``setup_telemetry()``
    (``instrumentation.configure_instrumentations``), so no path instruments a
    database client without the status wrapper. ``redis``: the Redis rules too.
    SQL also installs the ``handle_error`` listener (A36, unsampled spans).
    """
    if not redis:
        install_sql_error_listener()
    # Both providers re-scope to StaffOps.OtelHelper.Sql / .Redis (SV-D11): SQLAlchemy's pool metric goes
    # through the meter provider (contrib redis creates no meter; passed so a later one is re-scoped too).
    return {"tracer_provider": _ErrorDescriptionDroppingTracerProvider(trace.get_tracer_provider(), redis=redis,
                                                                       connect_on_error=sqlalchemy and not redis),
            "meter_provider": _scope.RescopedMeterProvider(_scope.REDIS if redis else _scope.SQL)}


def mark_wrapped(instrumentor) -> None:
    """Record that ``instrumentor`` was instrumented with :func:`wrapped_instrument_kwargs`."""
    setattr(instrumentor, _WRAPPED_MARK, True)


def clear_wrapped(instrumentor) -> None:
    """Forget the mark (after ``uninstrument()``, or before instrumenting again)."""
    if hasattr(instrumentor, _WRAPPED_MARK):
        delattr(instrumentor, _WRAPPED_MARK)


def is_wrapped(instrumentor) -> bool:
    """Whether ``instrumentor`` was instrumented with :func:`wrapped_instrument_kwargs`."""
    return bool(getattr(instrumentor, _WRAPPED_MARK, False))
