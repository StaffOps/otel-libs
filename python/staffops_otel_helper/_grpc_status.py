"""gRPC span attributes: semantic conventions v1.45 keys and ``error.type``.

contrib grpc (0.63b0–0.67b1) writes the keys of an old convention: the integer
``rpc.grpc.status_code``, ``rpc.system``, ``rpc.service``, the bare method in
``rpc.method`` and, on a server, ``net.peer.*`` and ``rpc.user_agent``. The
helper passes the gRPC instrumentors a TracerProvider wrapper (the A25 pattern,
``_db_status``) whose spans also carry the v1.45 keys (specs/semconv-v1.45
SV-D3, task SM4):

- ``rpc.system.name=grpc``, and on SERVER spans ``network.peer.address`` (an
  IPv6 address without brackets), ``network.peer.port`` (an integer) and
  ``user_agent.original``, from the span's start attributes;
- ``rpc.status_code``, the canonical name (``OK``, ``NOT_FOUND``) of the status
  the call ended with, at ``end()``. On a server it is read from grpcio's own
  servicer context (:func:`_server_status`): contrib's integer is a start
  placeholder that a raising handler leaves at 0. It is not always what the
  client saw: a deadline or a cancel can end the call on the client first, and
  a response that fails to serialize fails after the handler (HOW-TO section 4).

``OTEL_SEMCONV_STABILITY_OPT_IN`` (:func:`~staffops_otel_helper._semconv.opt_in_mode`)
decides about the old keys, which released 0.2.x output carried: kept by
default; with ``rpc`` gone, and ``rpc.method`` fully qualified
(``pkg.Svc/Method``); with ``rpc/dup`` kept, ``rpc.method`` fully qualified.

``error.type`` (contract D16, R12, task A46) is written at ``end()`` when the
span is ERROR and has none yet:

- the canonical name of the code (``FAILED_PRECONDITION``), from a table built
  from ``grpc.StatusCode``, for codes 1–16;
- ``_OTHER`` for code 0 or no code on an ERROR span (a failure that is not an
  ``RpcError``: contrib starts every span with code 0) and for a code above 16.

Client and server spans use the same rule: a server span is ERROR only for the
semconv server codes (:data:`GRPC_SERVER_ERROR_NAMES`), so a server ``NOT_FOUND``
stays Unset and gets nothing. contrib sets that ERROR for the codes it sees, but
not for a handler that raises or calls ``abort_with_status``: the helper sets it
from the status the call ended with (task A68). A value already on the span is
never overwritten.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import sys
from contextlib import contextmanager
from typing import Any, Iterator

from opentelemetry import trace
from opentelemetry.trace import Span, SpanKind, Status, StatusCode

from staffops_otel_helper._diag import warn_contained, warn_once_per_process
from staffops_otel_helper._semconv import MODE_CURRENT, MODE_DEFAULT, opt_in_mode
from staffops_otel_helper._spans import is_recording

_log = logging.getLogger("staffops_otel_helper._grpc_status")

STATUS_CODE = "rpc.status_code"
LEGACY_STATUS_CODE = "rpc.grpc.status_code"
#: The gRPC codes the semantic conventions count as server errors (D16): only these make a server span ERROR
#: and write a failure record.
GRPC_SERVER_ERROR_NAMES = frozenset({"UNKNOWN", "DEADLINE_EXCEEDED", "UNIMPLEMENTED", "INTERNAL", "UNAVAILABLE",
                                     "DATA_LOSS"})
#: contrib's start attributes that ``rpc`` mode leaves out (``net.peer.name`` has no v1.45 key:
#: contrib invents ``localhost`` for a loopback peer).
_LEGACY_START_KEYS = ("rpc.system", "rpc.service", LEGACY_STATUS_CODE, "rpc.user_agent",
                      "net.peer.ip", "net.peer.port", "net.peer.name")
#: Instance attribute of a gRPC span patched here: the :class:`_Call` that knows how the call ended
#: (read by ``_exception_detail``, so the failure record and the span agree in every mode).
CALL = "_staffops_grpc_call"
#: Instance attribute ``_exception_detail`` sets on a gRPC SERVER span of its own: the one non-recording
#: span this module may patch. Taken off when it is, so the span is never patched twice.
PREPARED = "_staffops_grpc_prepared"

_NAMES: dict[int, str] | None = None


def _warn_contained(site: str, missing: str, internal: BaseException) -> None:
    """Report, once per process and ``site``, what a failure of the helper's own code leaves out; never raises.

    Only the type of ``internal`` is printed: its text may quote the call.
    """
    warn_contained(_log, f"grpc:{site}", internal,
                   "[OtelHelper] %s: the helper failed on a gRPC call (%s). The calls are not affected.",
                   missing, type(internal).__name__)


def _names() -> dict[int, str]:
    """``{1: "CANCELLED", ..., 16: "UNAUTHENTICATED"}`` from ``grpc.StatusCode`` (empty without grpc)."""
    global _NAMES
    if _NAMES is None:
        try:
            import grpc
        except Exception:  # noqa: BLE001 - grpc missing: no gRPC span to name codes for
            _NAMES = {}
            return _NAMES
        try:
            _NAMES = {sc.value[0]: sc.name for sc in grpc.StatusCode if 1 <= sc.value[0] <= 16}
        except Exception as e:  # noqa: BLE001 - another grpcio layout: every code is _OTHER (A70)
            _NAMES = {}
            _warn_contained("status-names", "gRPC span status codes are written as _OTHER", e)
    return _NAMES


def grpc_error_type(code: Any) -> str:
    """``error.type`` of a failed gRPC span whose ``rpc.grpc.status_code`` is ``code``."""
    if isinstance(code, int) and not isinstance(code, bool):
        return _names().get(code, "_OTHER")
    return "_OTHER"


def grpc_status_name(code: Any) -> str | None:
    """``rpc.status_code`` of an integer code: ``OK``, the canonical name, else the number as text (as .NET)."""
    if not isinstance(code, int) or isinstance(code, bool) or code < 0:
        return None
    return "OK" if code == 0 else _names().get(code, str(code))


def start_attributes(attributes: Any, mode: str, server: bool) -> Any:
    """The start attributes of a contrib gRPC span with the v1.45 keys (SV-D3); any other span's are unchanged.

    ``rpc.status_code`` is not among them: contrib's start value is a
    placeholder, and no call has a status before it ends.
    """
    attrs = dict(attributes or {})
    if attrs.get("rpc.system") != "grpc":
        return attributes
    attrs["rpc.system.name"] = "grpc"
    service, method = attrs.get("rpc.service"), attrs.get("rpc.method")
    if mode != MODE_DEFAULT and isinstance(service, str) and isinstance(method, str):
        attrs["rpc.method"] = f"{service}/{method}"
    if server:
        address, port, agent = attrs.get("net.peer.ip"), attrs.get("net.peer.port"), attrs.get("rpc.user_agent")
        if isinstance(address, str) and address:
            bracketed = address.startswith("[") and address.endswith("]")
            attrs["network.peer.address"] = address[1:-1] if bracketed else address
            if isinstance(port, str) and port.isascii() and port.isdigit():
                attrs["network.peer.port"] = int(port)
        if isinstance(agent, str):
            attrs["user_agent.original"] = agent
    if mode == MODE_CURRENT:
        for key in _LEGACY_START_KEYS:
            attrs.pop(key, None)
    return attrs


def _code_number(code: Any) -> int | None:
    """A code of ``ServicerContext.code()``: ``grpc.StatusCode`` (sync), an integer (aio) or None (sync, never set)."""
    value = getattr(code, "value", code)
    value = value[0] if isinstance(value, tuple) and value else value
    return value if isinstance(value, int) and not isinstance(value, bool) else None


class _Call:
    """What is known about one call: the code contrib reported and, on a server, grpcio's servicer context."""

    __slots__ = ("server", "reported", "context", "aio")

    def __init__(self, server: bool) -> None:
        self.server = server
        self.reported: int | None = None  # after the start: contrib's start value is a placeholder
        self.context: Any = None
        self.aio = False

    def code(self) -> int | None:
        """The server's code as grpcio holds it (contrib does not see ``abort_with_status``), else the reported one."""
        try:
            code = _code_number(self.context.code())
        except Exception:  # noqa: BLE001 - no context, or a grpcio without code()
            code = None
        return self.reported if code is None else code  # also for a context that answers something unusable

    def details(self) -> str:
        """The server's status details as grpcio holds them, ``""`` without any."""
        try:
            details = self.context.details()
            return details.decode("utf-8", "replace") if isinstance(details, bytes) else str(details or "")
        except Exception:  # noqa: BLE001 - no context, or a grpcio without details()
            return ""

    def _cancelled(self) -> bool:
        """Whether the call was cancelled (also by a deadline), and did not end with a status of the server."""
        try:
            if self.aio:
                return bool(self.context.cancelled())
            state = self.context._state  # noqa: SLF001 - is_active() is also False once a status was sent
            return state.client == "cancelled" and not state.statused
        except Exception:  # noqa: BLE001 - another grpcio layout: not known
            return False

    def status(self, escaping: BaseException | None, errored: bool = False) -> str | None:
        """``rpc.status_code`` of the call; None when it has no gRPC status or the status is not known.

        A code other than 0 is the status, also when an exception follows it.
        An ``asyncio.CancelledError`` is ``CANCELLED``. Then, on a **server**
        that an exception leaves: ``UNKNOWN``, which grpcio sends, except that a
        sync server sends an ``OK`` the handler had set; a response stream that
        grpcio closes is ``CANCELLED`` only when the call was cancelled, because
        grpcio also drops the generator when a response does not serialize. On a
        **client**: an abandoned response stream is ``CANCELLED`` (grpcio cancels
        the call), any other failure without a code has no status (a closed channel).
        """
        code = self.code() if self.server else self.reported
        if code:
            return grpc_status_name(code)
        if isinstance(escaping, asyncio.CancelledError):
            return "CANCELLED"
        if isinstance(escaping, GeneratorExit):
            return "CANCELLED" if not self.server or self._cancelled() else None
        if not self.server:
            return None if escaping is not None or errored else "OK"
        if escaping is None or (code == 0 and not self.aio and self.context is not None):
            return "OK"
        return "UNKNOWN"


def _escaping(frame: Any) -> BaseException | None:
    """The exception that is leaving ``frame``, the caller of ``end()``; None for one only handled further out.

    ``sys.exc_info()`` alone also returns the exception of an enclosing
    ``except`` block: a call made while the application handles a
    ``CancelledError`` is not cancelled. The first entry of a propagating
    exception's traceback is the frame it is passing through.
    """
    exc = sys.exc_info()[1]
    tb = exc.__traceback__ if exc is not None else None
    return exc if tb is not None and tb.tb_frame is frame else None


def _set_error_type(span: Span, name: str | None = None) -> None:
    """``error.type`` of an ERROR span: ``name``, the status the call ended with, else what the attributes say."""
    if not span.is_recording():
        return
    status = getattr(span, "status", None)
    if status is None or status.status_code is not StatusCode.ERROR:
        return
    attributes = getattr(span, "attributes", None) or {}
    if "error.type" in attributes:
        return
    name = name or attributes.get(STATUS_CODE)
    if name not in _names().values():
        name = grpc_error_type(attributes.get(LEGACY_STATUS_CODE))
    span.set_attribute("error.type", name)


def _set_error_type_at_end(span: Span, mode: str = MODE_DEFAULT, server: bool = False) -> Span:
    """Patch ``span``: the v1.45 status key, then ``error.type``, at ``end()``; contrib's code off the span in ``rpc`` mode."""
    original_end = getattr(span, "end", None)
    original_attribute = getattr(span, "set_attribute", None)
    original_attributes = getattr(span, "set_attributes", None)
    if original_end is None:
        return span
    prepared = getattr(span, "__dict__", {}).pop(PREPARED, False)
    if not prepared and not is_recording(span):
        return span  # nothing to write, and the object may be shared (_spans)
    call = _Call(server)

    def mapped(attributes: Any) -> Any:
        try:
            attrs = dict(attributes)
            if grpc_status_name(attrs.get(LEGACY_STATUS_CODE)) is None:
                return attributes
            call.reported = attrs[LEGACY_STATUS_CODE]
            if mode == MODE_CURRENT:
                del attrs[LEGACY_STATUS_CODE]
            return attrs
        except Exception as e:  # noqa: BLE001 - never raise into the instrumented call: written as given
            _warn_contained("attributes", "a gRPC span keeps its attributes as the instrumentation wrote them", e)
            return attributes

    def set_attributes(attributes: Any) -> None:
        original_attributes(mapped(attributes))

    def set_attribute(key: str, value: Any) -> None:
        if key == LEGACY_STATUS_CODE:
            set_attributes({key: value})
        else:
            original_attribute(key, value)

    def end(*args: Any, **kwargs: Any) -> None:
        name = None
        try:
            if is_recording(span):
                status = getattr(span, "status", None)
                code = status.status_code if status is not None else None
                name = call.status(_escaping(sys._getframe(1)), code is StatusCode.ERROR)
                if name is not None and STATUS_CODE not in (getattr(span, "attributes", None) or {}):
                    # The class method, not the patched one: _exception_detail takes an rpc.status_code
                    # it sees for the application's.
                    type(span).set_attributes(span, {STATUS_CODE: name})
                if server and code is StatusCode.UNSET and name in GRPC_SERVER_ERROR_NAMES:
                    span.set_status(Status(StatusCode.ERROR))  # a handler that raised (A68)
        except Exception as internal:  # noqa: BLE001 - never raise into the instrumented call
            _warn_contained("status", "rpc.status_code is missing on gRPC spans", internal)
        try:
            _set_error_type(span, name)
        except Exception as internal:  # noqa: BLE001 - never raise into the instrumented call
            _warn_contained("error-type", "error.type is missing on failed gRPC spans", internal)
        original_end(*args, **kwargs)
        call.context = None  # the request and its metadata are not kept alive by the span

    try:
        span.end = end  # type: ignore[method-assign]
        if original_attribute is not None and original_attributes is not None:
            span.set_attribute = set_attribute  # type: ignore[method-assign]
            span.set_attributes = set_attributes  # type: ignore[method-assign]
            setattr(span, CALL, call)
    except AttributeError:  # a span type with __slots__: left as it is
        pass
    return span


def patch_servicer_contexts() -> bool:
    """Give the span of a server call grpcio's servicer context (once per process).

    contrib wraps that context (``_OpenTelemetryServicerContext`` and the aio
    one, 0.63b0–0.67b1) with the span at hand, right after it starts the span.
    With another layout (warned once) the status comes from the codes contrib
    reports: ``abort_with_status`` then looks like a handler that raised.
    Without contrib grpc: nothing.
    """
    try:
        from opentelemetry.instrumentation.grpc import _aio_server, _server
    except Exception:  # noqa: BLE001 - grpc not installed
        return False
    classes = ((getattr(_server, "_OpenTelemetryServicerContext", None), False),
               (getattr(_aio_server, "_OpenTelemetryAioServicerContext", None), True))
    if any(cls is None for cls, _ in classes):
        warn_once_per_process(
            _log, "grpc:servicer-context",
            "[OtelHelper] gRPC server spans take rpc.status_code from the codes the instrumentation reports, so "
            "abort_with_status() is reported as UNKNOWN: the installed opentelemetry-instrumentation-grpc has "
            "another layout.")
        return False
    for cls, aio in classes:
        if not getattr(cls.__init__, "_staffops_sm4", False):
            cls.__init__ = _context_init(cls.__init__, aio)
    return True


def _context_init(original: Any, aio: bool) -> Any:
    @functools.wraps(original)
    def __init__(self: Any, servicer_context: Any, active_span: Any, *args: Any, **kwargs: Any) -> None:  # noqa: N807
        original(self, servicer_context, active_span, *args, **kwargs)
        try:
            call = getattr(active_span, CALL, None)
            if isinstance(call, _Call):
                call.context, call.aio = servicer_context, aio
        except Exception as internal:  # noqa: BLE001 - never raise into the handler: the reported codes are used
            _warn_contained("context", "rpc.status_code of gRPC server spans may be wrong after abort_with_status()", internal)

    __init__._staffops_sm4 = True  # type: ignore[attr-defined]
    return __init__


class _GrpcErrorTypeTracer(trace.Tracer):
    """Tracer for contrib grpc: its spans follow the module's rules."""

    def __init__(self, tracer: trace.Tracer, mode: str = MODE_DEFAULT) -> None:
        self._tracer = tracer
        self._mode = mode

    def start_span(  # type: ignore[override]
        self,
        name: str,
        context: Any = None,
        kind: SpanKind = SpanKind.INTERNAL,
        attributes: Any = None,
        *args: Any,
        **kwargs: Any,
    ) -> Span:
        server = kind is SpanKind.SERVER
        try:
            attributes = start_attributes(attributes, self._mode, server)
        except Exception as internal:  # noqa: BLE001 - never raise into the instrumented call: started as given
            _warn_contained("start", "rpc.system.name and the server peer keys are missing on gRPC spans", internal)
        span = self._tracer.start_span(name, context, kind, attributes, *args, **kwargs)
        try:
            return _set_error_type_at_end(span, self._mode, server)
        except Exception as internal:  # noqa: BLE001 - never raise into the instrumented call: the span as it is
            _warn_contained("wrap", "rpc.status_code and error.type are missing on gRPC spans", internal)
            return span

    @contextmanager
    def start_as_current_span(  # type: ignore[override]
        self,
        name: str,
        context: Any = None,
        kind: SpanKind = SpanKind.INTERNAL,
        attributes: Any = None,
        links: Any = None,
        start_time: int | None = None,
        record_exception: bool = True,
        set_status_on_exception: bool = True,
        end_on_exit: bool = True,
    ) -> Iterator[Span]:
        span = self.start_span(name=name, context=context, kind=kind, attributes=attributes, links=links,
                               start_time=start_time, record_exception=record_exception,
                               set_status_on_exception=set_status_on_exception)
        with trace.use_span(span, end_on_exit=end_on_exit, record_exception=record_exception,
                            set_status_on_exception=set_status_on_exception) as current:
            yield current


class _GrpcErrorTypeTracerProvider(trace.TracerProvider):
    """Wraps the global TracerProvider (resolved lazily by the API proxy when it is not set yet)."""

    def __init__(self, provider: trace.TracerProvider, mode: str = MODE_DEFAULT) -> None:
        self._provider = provider
        self._mode = mode

    def get_tracer(self, *args: Any, **kwargs: Any) -> trace.Tracer:
        return _GrpcErrorTypeTracer(self._provider.get_tracer(*args, **kwargs), self._mode)


def grpc_instrument_kwargs() -> dict:
    """``instrument()`` kwargs for the four contrib gRPC instrumentors (A46, SM4); the ``rpc`` mode is read here."""
    patch_servicer_contexts()
    return {"tracer_provider": _GrpcErrorTypeTracerProvider(trace.get_tracer_provider(), opt_in_mode("rpc"))}


_BOUND_MARK = "_staffops_grpc_wrapper_fn"


def bind_sync_client(instrumentor: Any, tracer_provider: trace.TracerProvider) -> bool:
    """Make contrib's sync ``GrpcInstrumentorClient`` use ``tracer_provider``; call before ``instrument()``.

    contrib 0.63b0–0.67b1 ignores the ``tracer_provider`` given to
    ``instrument()`` for sync channels: its ``wrapper_fn`` reads it from the
    ``grpc.insecure_channel()`` / ``secure_channel()`` call's kwargs instead,
    so sync client spans come from the global provider. The helper sets an
    instance ``wrapper_fn`` that builds the same interceptor through contrib's
    public ``client_interceptor`` / ``intercept_channel`` with the wrapped
    provider, reading the instrumentor's filter and hooks as contrib does.
    When contrib's layout differs, nothing is bound: warned once, sync client
    spans keep contrib's attributes (no ``error.type``, no v1.45 keys). Returns whether bound.
    """
    try:
        from opentelemetry.instrumentation.grpc import client_interceptor
        from opentelemetry.instrumentation.grpc.grpcext import intercept_channel

        contrib_wrapper_fn = getattr(type(instrumentor), "wrapper_fn", None)
        if not callable(contrib_wrapper_fn) or not hasattr(instrumentor, "_filter"):
            raise AttributeError("GrpcInstrumentorClient.wrapper_fn / _filter")
    except Exception as e:  # noqa: BLE001 - another contrib layout
        warn_once_per_process(
            _log, "grpc:sync-client-not-bound",
            "[OtelHelper] gRPC sync client spans carry no error.type and no rpc.status_code: the installed "
            "opentelemetry-instrumentation-grpc has another layout (%s).", type(e).__name__,
        )
        return False

    def wrapper_fn(original_func: Any, instance: Any, args: Any, kwargs: Any) -> Any:
        channel = original_func(*args, **kwargs)
        return intercept_channel(channel, client_interceptor(
            tracer_provider=tracer_provider,
            filter_=instrumentor._filter,  # noqa: SLF001 - contrib's own fields, read as wrapper_fn does
            request_hook=getattr(instrumentor, "_request_hook", None),
            response_hook=getattr(instrumentor, "_response_hook", None),
        ))

    instrumentor.wrapper_fn = wrapper_fn
    setattr(instrumentor, _BOUND_MARK, True)
    return True


def unbind_sync_client(instrumentor: Any) -> None:
    """Undo :func:`bind_sync_client` (after ``uninstrument()``): contrib's own ``wrapper_fn`` again."""
    if getattr(instrumentor, _BOUND_MARK, False):
        try:
            del instrumentor.wrapper_fn
            delattr(instrumentor, _BOUND_MARK)
        except AttributeError:
            pass
