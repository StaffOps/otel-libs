"""Application span failure rule (R11, ADR-016, contract design D15).

A failure marks the span with status ERROR without a description and
``error.type``; no ``exception`` event is added. The message and the stack go
to one ERROR record on the logger ``staffops_otel_helper.failure``, emitted in
the marked span's context (ADR-014): one record per span that marks the
failure (no deduplication, design D15 "Nesting"). A cancellation is not a
failure.

That logger carries **application** records, not helper diagnostics: the
console routing sends it the application way (stdout JSON without a logs
exporter, OTLP only with one, never stderr; ``_console.is_failure_record``).
"""

from __future__ import annotations

import builtins
import logging
import sys
import traceback
from typing import Callable

from opentelemetry import trace
from opentelemetry.trace import Span, Status, StatusCode

from staffops_otel_helper._row_values import rejected_row_value
from staffops_otel_helper._text_bound import MAX_STACK_BYTES, cut_middle, cut_text


#: The logger of the failure records (design D15 "Channel").
FAILURE_LOGGER = "staffops_otel_helper.failure"
#: Namespaced override of the type value (class or instance attribute, non-empty ``str``).
_OVERRIDE = "__otel_error_type__"
#: Exception-group walk bound (the A29 budget): groups and leaves visited.
_MAX_GROUP_NODES = 256

_log = logging.getLogger("staffops_otel_helper.failure")  # literal: the A3 channel scan reads it


def _qualified(exc_type: type) -> str:
    """``module.qualname``, bare for ``builtins`` / ``__main__`` (also re-exported by ``_db_status``)."""
    module = exc_type.__module__
    return exc_type.__qualname__ if module in ("builtins", "__main__") else f"{module}.{exc_type.__qualname__}"
_diag = logging.getLogger("staffops_otel_helper.tracing")


def _is_cancellation_leaf(exc: BaseException) -> bool:
    if not isinstance(exc, Exception):
        return True
    grpc = sys.modules.get("grpc")
    if grpc is None:
        return False
    try:
        if not isinstance(exc, grpc.RpcError):
            return False
        return exc.code() == grpc.StatusCode.CANCELLED
    except Exception:  # noqa: BLE001 - any error means "not cancelled"
        return False


def _group_types() -> tuple:
    """``BaseExceptionGroup`` (3.11+) and the ``exceptiongroup`` backport when already imported."""
    types = []
    builtin = getattr(builtins, "BaseExceptionGroup", None)
    if builtin is not None:
        types.append(builtin)
    backport = sys.modules.get("exceptiongroup")
    backport_type = getattr(backport, "BaseExceptionGroup", None) if backport is not None else None
    if isinstance(backport_type, type) and backport_type not in types:
        types.append(backport_type)
    return tuple(types)


def is_cancellation(exc: BaseException) -> bool:
    """True for a cancellation (design D15): never a failure, the span stays Unset.

    - a ``BaseException`` that is not an ``Exception``;
    - a ``grpc.RpcError`` whose ``code()`` is ``CANCELLED`` (checked only when
      ``grpc`` is already imported, ``code()`` under ``try``);
    - a ``BaseExceptionGroup`` (``ExceptionGroup`` too) whose every leaf is a
      cancellation, walked through ``.exceptions`` up to 256 groups and leaves
      (beyond that it is a failure).
    """
    groups = _group_types()
    if not groups or not isinstance(exc, groups):
        return _is_cancellation_leaf(exc)
    pending: list[BaseException] = [exc]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue  # the same member twice, or a cycle
        if len(seen) >= _MAX_GROUP_NODES:
            return False
        seen.add(id(current))
        if isinstance(current, groups):
            try:
                members = list(current.exceptions)
            except Exception:  # noqa: BLE001 - a hostile group
                return False
            if not members:
                return False
            pending.extend(members)
        elif not _is_cancellation_leaf(current):
            return False
    return True


def error_type(exc: BaseException) -> str:
    """``__otel_error_type__`` (non-empty ``str``) when set, else ``module.qualname`` (bare for builtins)."""
    try:
        override = getattr(exc, _OVERRIDE, None)
    except Exception:  # noqa: BLE001 - a hostile __getattr__
        override = None
    if isinstance(override, str) and override:
        return override
    return _qualified(type(exc))


def _message(exc: BaseException) -> str:
    try:
        return str(exc)
    except Exception:  # noqa: BLE001 - a raising __str__ must not cost the record
        return f"[unprintable {type(exc).__name__}]"


# The helper's own package: traceback frames from its modules at the head of a
# failure's traceback are the helper's (the scope's `yield`, a decorator wrapper).
# Matched on the module name, not the file path, so a sourceless or relocated
# install trims the same frames.
_HELPER_PACKAGE = __name__.rpartition(".")[0]


def _is_helper_frame(tb) -> bool:
    module = tb.tb_frame.f_globals.get("__name__", "")
    return module == _HELPER_PACKAGE or module.startswith(_HELPER_PACKAGE + ".")


def _skip_helper_frames(tb):
    """The traceback without its leading helper frames (the exception is not touched).

    With ``traced`` the traceback starts at the scope's ``yield`` (the exception
    is thrown into it) and, for a decorated function, the helper's wrapper. A
    traceback made only of helper frames is kept as it is.
    """
    head = tb
    while head is not None and _is_helper_frame(head):
        head = head.tb_next
    return head if head is not None else tb


def _stacktrace(exc: BaseException) -> str:
    """The D15 record's stack: the message line cut by :func:`cut_text`, the whole cut to 12 KiB (task A71)."""
    try:
        tb = _skip_helper_frames(exc.__traceback__)
        te = traceback.TracebackException(type(exc), exc, tb)
        te._str = cut_text(str(te._str))  # noqa: SLF001 - the formatted message
        return cut_middle("".join(te.format()).rstrip())
    except Exception:  # noqa: BLE001
        return ""


def emit_exception_record(span: Span, message: str, attributes: dict, logger: logging.Logger | None = None) -> None:
    """One ERROR record on the D15 channel, in ``span``'s context (recording or not).

    The body is ``message``; ``attributes`` (``exception.type``,
    ``exception.message``, ``exception.stacktrace``, any subset) go through
    ``extra=``. Shared by the failure rule and the DB client spans of
    ``ext.sql``, ``ext.redis``, ``ext.aws`` and ``ext.mongo`` (ADR-014, tasks A36, A52, A53, MT5). Never
    raises into the caller: an internal error is one diagnostics line.

    ``logger``: a child of the failure logger (``staffops_otel_helper.failure.<package>``) whose records
    carry the package scope (``_scope.RECORD_LOGGERS``, specs/mongodb-instrumentation MG-D9, owner Q14);
    default: the failure logger itself.

    The body and ``exception.message`` have at most 4096 characters, the stack
    12 KiB (task A71, :mod:`_text_bound`): the one place every record passes.
    """
    try:
        message = cut_text(message)
        attributes = dict(attributes)
        if isinstance(attributes.get("exception.message"), str):
            attributes["exception.message"] = cut_text(attributes["exception.message"])
        if isinstance(attributes.get("exception.stacktrace"), str):
            attributes["exception.stacktrace"] = cut_middle(attributes["exception.stacktrace"])
        # The helper owns this logger: neither an app dictConfig(disable_existing_loggers=True) without a
        # logs exporter nor a level set on the staffops_otel_helper diagnostics logger may drop records (D15).
        channel = logger if logger is not None else _log
        for owned in {_log, channel}:
            if owned.disabled:
                owned.disabled = False
            if owned.level == logging.NOTSET:
                owned.setLevel(logging.DEBUG)
        with trace.use_span(span, end_on_exit=False, record_exception=False, set_status_on_exception=False):
            channel.error(message, extra=attributes)
    except Exception as internal:  # noqa: BLE001 - never raise into the failing code path
        _diag.warning("[OtelHelper] Could not write an exception log record (%s).", type(internal).__name__)


def exception_attributes(exc: BaseException, type_value: str) -> tuple[str, dict]:
    """The body and the three attributes of the record for ``exc`` (ADR-014)."""
    message = _message(exc)
    return message, {
        "exception.type": type_value,
        "exception.message": message,
        "exception.stacktrace": _stacktrace(exc),
    }


#: Module prefixes whose frames leave the DB record's stack: the helper and the OpenTelemetry instrumentations.
_SKIPPED_MODULES = (_HELPER_PACKAGE, "opentelemetry")
#: Cap of every record's stack, cut in the middle as Go does (Loki structured metadata, containerd lines).
_MAX_STACK_BYTES = MAX_STACK_BYTES


def _skipped_frame(frame) -> bool:
    module = frame.f_globals.get("__name__", "")
    return any(module == m or module.startswith(m + ".") for m in _SKIPPED_MODULES)


def _skipped_file(filename: str) -> bool:
    """A traceback entry (a file name only) of the helper or an OpenTelemetry package."""
    path = filename.replace("\\", "/")
    return f"/{_HELPER_PACKAGE}/" in path or "/opentelemetry/" in path


def _cut_middle(text: str, limit: int = _MAX_STACK_BYTES) -> str:
    """``text`` cut in the middle above ``limit`` bytes (UTF-8), whole lines, one marker line (:func:`cut_middle`)."""
    return cut_middle(text, limit)


def _frames_only(exc: BaseException) -> str:
    try:
        return "".join(["Traceback (most recent call last):\n", *traceback.format_tb(exc.__traceback__),
                        _qualified(type(exc))])
    except Exception:  # noqa: BLE001
        return ""


def _drop_row_values(te: traceback.TracebackException, exc: BaseException) -> None:
    """Leave the type and the frames of each linked exception whose text can quote a row value.

    Linked: cause, context and the members of a group. ``te`` is a tree already
    (``traceback`` cuts cycles), so the walk ends.
    """
    pending: list = [(te, exc)]
    while pending:
        printed, link = pending.pop()
        if printed is None or link is None:
            continue
        if rejected_row_value(link) is not None:
            printed._str = ""  # noqa: SLF001 - the formatted message
            printed.__notes__ = None
            if isinstance(link, SyntaxError):  # prints the source line: ast.literal_eval(value)
                printed.text = printed.lineno = None
                printed.msg = "(not shown)"
        pending += [(printed.__cause__, link.__cause__), (printed.__context__, link.__context__)]
        pending += zip(getattr(printed, "exceptions", None) or (), getattr(link, "exceptions", None) or ())


def _clean_texts(te: traceback.TracebackException, clean: Callable[[str], str]) -> None:
    """Pass the text and notes of ``te`` to ``clean``; leave the type and the frames of every linked exception.

    Linked: cause, context, the members of a group. They can come from any library, so no one rule fits their text.
    """
    te._str = clean(str(te._str))  # noqa: SLF001 - the formatted message
    if getattr(te, "__notes__", None):
        te.__notes__ = [clean(str(note)) for note in te.__notes__[:8]]
    pending: list = [te]
    while pending:
        printed = pending.pop()
        if printed is None:
            continue
        if printed is not te:
            printed._str = ""  # noqa: SLF001
            printed.__notes__ = None
        if getattr(printed, "text", None) is not None:  # a SyntaxError prints the source it could not parse
            printed.text = printed.lineno = None
            printed.msg = "(not shown)"
        pending += [printed.__cause__, printed.__context__, *(getattr(printed, "exceptions", None) or ())]


def db_stacktrace(exc: BaseException, text: bool = True, clean: Callable[[str], str] | None = None) -> str:
    """The DB record's ``exception.stacktrace`` (task A36 review): the call stack above the traceback.

    A DB error is raised and handled inside the driver and SQLAlchemy, so its
    own traceback never reaches the application. The callers of the frame
    handling the error (the traceback's first frame, when it is still running;
    else every running frame) are put above the traceback's frames, both without the helper's and the OpenTelemetry
    instrumentations' frames, so the application frame shows; the chained
    exceptions follow as ``traceback`` formats them, without the text of a
    rejected row value (:mod:`_row_values`). Cut in the middle above 12 KiB. ``text=False``: the frames and the type only, no message and no
    chained exception. ``clean``: applied to the text of ``exc`` (:mod:`_record_text`); a linked exception then prints without text. Never raises.
    """
    try:
        tb_frames = set()
        tb = exc.__traceback__
        while tb is not None:
            tb_frames.add(id(tb.tb_frame))
            tb = tb.tb_next
        # Callers of the frame handling the error (the traceback's first frame) when it is still
        # running: the frames below it on the live stack (SQLAlchemy's _handle_dbapi_exception, the
        # event dispatch, the helper) are not callers of the failed call (A36 review N2).
        frame = sys._getframe(1)
        head = exc.__traceback__.tb_frame if exc.__traceback__ is not None else None
        if head is not None:
            live = frame
            while live is not None and live is not head:
                live = live.f_back
            if live is head:
                frame = head.f_back
        outer = []
        while frame is not None:
            if id(frame) not in tb_frames and not _skipped_frame(frame):
                outer.append((frame, frame.f_lineno))
            frame = frame.f_back
        outer.reverse()
        te = traceback.TracebackException(type(exc), exc, exc.__traceback__)
        inner = [f for f in te.stack if not _skipped_file(f.filename)]
        te.stack = traceback.StackSummary.from_list(
            list(traceback.StackSummary.extract(outer, capture_locals=False)) + inner)
        if not text:
            return _cut_middle("".join(
                ["Traceback (most recent call last):\n", *te.stack.format(), _qualified(type(exc))]))
        _drop_row_values(te, exc)
        if clean is not None:
            _clean_texts(te, clean)
        te._str = cut_text(str(te._str))  # noqa: SLF001 - the message line, as the record's (task A71)
        return _cut_middle("".join(te.format()).rstrip())
    except Exception:  # noqa: BLE001 - the frames and the type (a message can hold a value), never a raise
        return _cut_middle(_frames_only(exc))


def db_exception_attributes(exc: BaseException, type_value: str) -> tuple[str, dict]:
    """The body and the three attributes of a DB record (``exception.stacktrace`` = :func:`db_stacktrace`)."""
    message = _message(exc)
    return message, {
        "exception.type": type_value,
        "exception.message": message,
        "exception.stacktrace": db_stacktrace(exc),
    }


#: Body of the record of a call that a rejected row value stopped (:mod:`_row_values`).
ROW_VALUE_MESSAGE = "a row value could not be converted before the call was complete"


def row_value_attributes(exc: BaseException, type_value: str) -> tuple[str, dict]:
    """The body and attributes of a DB record whose exception text can quote a row value: none of that text."""
    return ROW_VALUE_MESSAGE, {"exception.type": type_value, "exception.stacktrace": db_stacktrace(exc, text=False)}


def _emit(exc: BaseException, span: Span, type_value: str) -> None:
    message, attributes = exception_attributes(exc, type_value)
    emit_exception_record(span, message, attributes)


def mark_failure(span: Span, exc: BaseException) -> None:
    """Apply the rule to ``span`` for ``exc``: ERROR, ``error.type`` and one record in its context."""
    try:
        type_value = error_type(exc)
        span.set_status(Status(StatusCode.ERROR))
        span.set_attribute("error.type", type_value)
        _emit(exc, span, type_value)
    except Exception as internal:  # noqa: BLE001 - the helper never raises into the failing code path
        # No exc_info: the internal error's __context__ is the application exception (its message, stack).
        _diag.warning("[OtelHelper] Could not record a failure of type %s on its span (%s).",
                      type(exc).__name__, type(internal).__name__)


def record_failure(exc: BaseException, *, span: Span | None = None) -> None:
    """Mark ``span`` (default: the current span) as failed by ``exc`` (R11, design D15).

    For a failure the application handles instead of letting it leave a
    :func:`~staffops_otel_helper.traced` span. The span gets status ERROR
    without a description and ``error.type`` (``__otel_error_type__`` when set,
    else the qualified class name); the message and the stack go to one ERROR
    record on the ``staffops_otel_helper.failure`` logger, emitted in the span's
    context even when that span is not current or not recording. Every call
    records. Never sets Ok; whatever it is given is marked (no cancellation
    check).

    Raises:
        TypeError: ``exc`` is not an exception, or ``span`` is not a Span.
    """
    if not isinstance(exc, BaseException):
        raise TypeError(f"record_failure() needs an exception, got {type(exc).__name__}")
    if span is None:
        span = trace.get_current_span()
    elif not isinstance(span, Span):
        raise TypeError(f"record_failure() span must be an opentelemetry Span, got {type(span).__name__}")
    mark_failure(span, exc)
