"""Opt-in RabbitMQ instrumentation for pika and aio-pika (specs/messaging-instrumentation, task MX8).

The helper owns every span, metric and record (design MQ-D2); the contrib ``pika`` / ``aio-pika``
instrumentations are not used. :func:`instrument_rabbitmq` patches, per class:

- pika (``BlockingConnection`` and every adapter built on ``pika.channel.Channel``, ``SelectConnection``
  included): ``BlockingChannel.basic_publish`` and ``Channel.basic_publish`` (the PRODUCER send span),
  ``BlockingChannel.basic_consume`` and ``Channel.basic_consume`` (an automatic CONSUMER process span
  around the application's ``on_message_callback``; the consumer tag -> queue of every consume, the
  ``consume()`` generator included, for :func:`process`), ``Channel.basic_nack`` / ``basic_reject``
  (the settlement attributes) and ``Channel.queue_declare`` (server-named, exclusive and auto-delete
  queues, for the anonymous / temporary flags);
- aio-pika: ``Exchange.publish`` (send span), ``Queue.consume`` (automatic process span around the
  callback; ``queue.iterator()`` is recorded for :func:`process`), ``IncomingMessage.nack`` / ``reject``.

``server.address`` / ``server.port`` are the configured broker of the connection (pika
``ConnectionParameters`` host and port, the aio-pika / aiormq URL host and port), never a URL, its user,
password or virtual host (MQ18). The send span ends when the publish call returns: on a pika blocking
channel in confirm mode, and on an aio-pika channel with publisher confirms (its default), that includes the
broker's confirm, and a nack ends it ERROR with ``error.type=broker-nack``; on a pika ``SelectConnection``
the confirm arrives later on a callback and is not mapped (design MQ-D24).

.. warning::
   The message's ``message_id`` and ``correlation_id`` properties are exported on the send and process spans as
   ``messaging.message.id`` and ``messaging.message.conversation_id`` (owner ruling Q10, MQ5). An application that
   puts business identifiers in them (an order number, a customer id, an e-mail) exports those values to the
   telemetry backend: use opaque ids, or keep the business key in the body.
"""

from __future__ import annotations

import collections
import contextvars
import copy
import functools
import inspect
import itertools
import logging
import queue as _queue_mod
import sys
import threading
import time
import weakref
from collections.abc import Mapping
from typing import Any, Callable, Iterable

from opentelemetry import baggage as _baggage
from opentelemetry import context as _context
from opentelemetry import metrics, propagate, trace
from opentelemetry.context import Context
from opentelemetry.trace import Link, SpanContext, SpanKind, Status, StatusCode

from staffops_otel_helper import _scope
from staffops_otel_helper._diag import warn_contained, warn_once_per_process
from staffops_otel_helper._failure import emit_exception_record, error_type, exception_attributes, is_cancellation
from staffops_otel_helper._support import missing_dependency_hint as _missing_hint

_log = logging.getLogger("staffops_otel_helper.ext.rabbitmq")
#: The record channel of this package: scope StaffOps.OtelHelper.RabbitMQ (MQ16; _scope.RECORD_LOGGERS).
_record_log = logging.getLogger("staffops_otel_helper.failure.rabbitmq")

SCOPE = _scope.RABBITMQ
#: Tested pika minor versions, inclusive (the ``[rabbitmq]`` extra's range). 1.3 is the oldest minor whose patch
#: points are read here and tested by the lower CI leg (1.3.0); 1.5 the newest (1.5.1 on the latest legs).
SUPPORTED_PIKA = ((1, 3), (1, 5))
#: Tested aio-pika minor versions, inclusive. aio-pika is the application's own dependency (owner Q7): its
#: version is checked here. 9.4 is the oldest (aiormq 6.8; lower CI leg), 10.2 the newest (Python >= 3.11).
SUPPORTED_AIO_PIKA = ((9, 4), (10, 2))
#: Default bound of one queue-depth collection (a chosen value, not measured; design MQ-D13).
DEFAULT_QUEUE_DEPTH_TIMEOUT = 2.0
#: The outbox diagnostics interval per reason (MQ8, owner ruling 2026-12-12).
OUTBOX_DIAG_INTERVAL_S = 300.0

# ── keys (semconv v1.45.0, local constants: design MQ-D4) ─────────────────
K_SYSTEM = "messaging.system.name"
K_OPERATION_NAME = "messaging.operation.name"
K_OPERATION_TYPE = "messaging.operation.type"
K_DESTINATION_NAME = "messaging.destination.name"
K_DESTINATION_TEMPLATE = "messaging.destination.template"
K_DESTINATION_ANONYMOUS = "messaging.destination.anonymous"
K_DESTINATION_TEMPORARY = "messaging.destination.temporary"
K_MESSAGE_ID = "messaging.message.id"
K_CONVERSATION_ID = "messaging.message.conversation_id"
K_ROUTING_KEY = "rabbitmq.destination.routing_key"
K_DELIVERY_TAG = "rabbitmq.message.delivery_tag"
K_ERROR_TYPE = "error.type"
K_SERVER_ADDRESS = "server.address"
K_SERVER_PORT = "server.port"
K_SETTLEMENT = "otelhelper.messaging.settlement"
K_REQUEUE = "otelhelper.messaging.requeue"
K_GAUGE_QUEUE = "otelhelper.rabbitmq.queue.name"
K_GAUGE_VHOST = "otelhelper.rabbitmq.vhost.name"

M_OPERATION_DURATION = "messaging.client.operation.duration"
M_SENT = "messaging.client.sent.messages"
M_CONSUMED = "messaging.client.consumed.messages"
M_PROCESS_DURATION = "messaging.process.duration"
M_QUEUE_MESSAGES = "otelhelper.rabbitmq.queue.messages"
#: semconv advisory buckets of the two histograms (SC45/messaging-metrics.md; design MQ-D14).
BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1.0, 2.5, 5.0, 7.5, 10.0)

_SYSTEM = "rabbitmq"
_PUBLISH = "publish"
_PROCESS = "process"
_SEND = "send"
_DEFAULT_EXCHANGE = "amq.default"
_SERVER_NAMED = "amq.gen-"
#: Routing keys of the default exchange that keep the ``amq.default`` template (owner ruling 2026-12-14): a
#: server-named queue and the direct reply-to pseudo-queue are per-connection names, unbounded on a metric.
_UNBOUNDED_KEYS = (_SERVER_NAMED, "amq.rabbitmq.reply-to")
_BROKER_NACK = "broker-nack"
_DEFAULT_PORTS = {"amqp": 5672, "amqps": 5671}
#: AMQP 0-9-1 reply codes -> lower-hyphen constant names (semconv style; design MQ-D11 item 2), as Go.
AMQP_REPLY_NAMES = {
    311: "content-too-large", 312: "no-route", 313: "no-consumers", 320: "connection-forced", 402: "invalid-path",
    403: "access-refused", 404: "not-found", 405: "resource-locked", 406: "precondition-failed",
    501: "frame-error", 502: "syntax-error", 503: "command-invalid", 504: "channel-error",
    505: "unexpected-frame", 506: "resource-error", 530: "not-allowed", 540: "not-implemented",
    541: "internal-error",
}
#: aiormq raises these classes with the reply text only (``exception_by_code``): their codes, by class name.
_AIORMQ_CODES = {
    "ChannelAccessRefused": 403, "ChannelNotFoundEntity": 404, "ChannelLockedResource": 405,
    "ChannelPreconditionFailed": 406, "ConnectionFrameError": 501, "ConnectionSyntaxError": 502,
    "ConnectionCommandInvalid": 503, "ConnectionChannelError": 504, "ConnectionUnexpectedFrame": 505,
    "ConnectionResourceError": 506, "ConnectionNotAllowed": 530, "ConnectionNotImplemented": 540,
    "ConnectionInternalError": 541,
}
#: A publish on a channel the client closed, or one in a wrong state: no reply code of its own (pika
#: ``ChannelClosedByClient`` carries 200, a normal close), mapped to ``channel-error`` (MX14 M1), as Go and .NET.
_CHANNEL_STATE_ERRORS = {("pika", "ChannelClosedByClient"), ("pika", "ChannelWrongStateError"),
                         ("aiormq", "ChannelInvalidStateError")}
_CHANNEL_ERROR = "channel-error"
_MAX_CHAIN = 8
_REGISTRY_MAX = 1024

# Outbox diagnostics reasons (MQ8; parity/README.md "Messaging cases"): the line names the reason, never a value.
REASON_MISSING = "missing traceparent"
REASON_MALFORMED = "malformed traceparent"

# Gauge failure kinds (design MQ-D13): the diagnostics lines name the queue and the kind, never credentials.
KIND_MISSING_QUEUE = "missing queue"
KIND_ACCESS_REFUSED = "access refused"
KIND_TIMEOUT = "timeout"
KIND_CONNECTION_LOST = "connection lost"
KIND_READ_FAILED = "read failed"

# ── state ─────────────────────────────────────────────────────────────────
_lock = threading.Lock()
_settings: list = [None]  # the active _Settings; None: not instrumented (patches inert)
_patched: dict = {}  # (class, attribute) -> original
_clients: dict = {}  # "pika" / "aio_pika" -> the module, for the classes the patches test against
_registry_lock = threading.Lock()
#: channel key -> {consumer tag: (queue, anonymous, temporary)} (every consume seen by a patch).
_tags: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
#: connection -> OrderedDict{queue: (anonymous, temporary)} (non-passive declares seen by a patch).
_declared: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
#: channel key -> {delivery tag: _ProcessState} (active process spans, for the settlement attributes).
_active: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()

#: The helper's send span is open in this context (a pika blocking publish calls the patched impl publish).
_SENDING: contextvars.ContextVar = contextvars.ContextVar("staffops_otel_helper_rabbitmq_sending", default=False)
_OUTBOX: contextvars.ContextVar = contextvars.ContextVar("staffops_otel_helper_rabbitmq_outbox", default=None)
_SEND_LINKS: contextvars.ContextVar = contextvars.ContextVar("staffops_otel_helper_rabbitmq_send_links", default=())
_SEND_TEMPLATE: contextvars.ContextVar = contextvars.ContextVar("staffops_otel_helper_rabbitmq_template",
                                                                default=None)
_ACTIVE_PROCESS: contextvars.ContextVar = contextvars.ContextVar("staffops_otel_helper_rabbitmq_process",
                                                                 default=None)


class _Settings:
    """What :func:`instrument_rabbitmq` configured; providers resolved per call (a later setup is followed)."""

    def __init__(self, link_only: bool, tracer_provider: Any, meter_provider: Any) -> None:
        self.link_only = link_only
        self._tracer_provider = tracer_provider
        self._meter_provider = meter_provider
        self._tracer: tuple = (None, None)
        self._instruments: tuple = (None, None)

    def tracer(self) -> Any:
        provider = self._tracer_provider if self._tracer_provider is not None else trace.get_tracer_provider()
        owner, tracer = self._tracer
        if owner is not provider:
            tracer = provider.get_tracer(SCOPE, _scope.version() or None, schema_url=_scope.SCHEMA_URL)
            self._tracer = (provider, tracer)
        return tracer

    def instruments(self) -> "_Instruments":
        provider = self._meter_provider if self._meter_provider is not None else metrics.get_meter_provider()
        owner, instruments = self._instruments
        if owner is not provider:
            instruments = _Instruments(provider.get_meter(SCOPE, _scope.version() or None, _scope.SCHEMA_URL))
            self._instruments = (provider, instruments)
        return instruments


class _Instruments:
    """The four messaging instruments of MQ10 on one meter; descriptions are the semconv v1.45 briefs (MX14 L1)."""

    def __init__(self, meter: Any) -> None:
        self.operation_duration = meter.create_histogram(
            M_OPERATION_DURATION, unit="s",
            description="Duration of messaging operation initiated by a producer or consumer client.",
            explicit_bucket_boundaries_advisory=list(BUCKETS))
        self.process_duration = meter.create_histogram(
            M_PROCESS_DURATION, unit="s", description="Duration of processing operation.",
            explicit_bucket_boundaries_advisory=list(BUCKETS))
        self.sent = meter.create_counter(M_SENT, unit="{message}",
                                         description="Number of messages producer attempted to send to the broker.")
        self.consumed = meter.create_counter(M_CONSUMED, unit="{message}",
                                             description="Number of messages that were delivered to the application.")


_default_settings: list = [None]


def _current_settings() -> _Settings:
    """The instrumentation's settings, else defaults (global providers): :func:`process` works without it."""
    settings = _settings[0]
    if settings is not None:
        return settings
    if _default_settings[0] is None:
        _default_settings[0] = _Settings(False, None, None)
    return _default_settings[0]


# ── pure helpers ──────────────────────────────────────────────────────────

def send_destination(exchange: str, routing_key: str) -> str:
    """``messaging.destination.name`` of a publish (MQ5): ``{exchange}:{routing key}``, else the one set, else
    ``amq.default``."""
    if exchange and routing_key:
        return f"{exchange}:{routing_key}"
    return exchange or routing_key or _DEFAULT_EXCHANGE


def default_send_template(exchange: str, routing_key: str) -> str:
    """The default ``messaging.destination.template`` of a publish (MQ5, owner ruling 2026-12-14): the exchange;
    for the default exchange the routing key, which names the target queue, unless it is empty, server-named
    (``amq.gen-*``) or the direct reply-to pseudo-queue (``amq.rabbitmq.reply-to*``): then ``amq.default``."""
    if exchange:
        return exchange
    if not routing_key or routing_key.startswith(_UNBOUNDED_KEYS):
        return _DEFAULT_EXCHANGE
    return routing_key


def process_destination(exchange: str, routing_key: str, queue: str, queue_part: str) -> str:
    """``messaging.destination.name`` of a process span (MQ5): ``{exchange}:{routing key}:{queue}``, empty parts
    left out, the queue left out when ``queue_part`` is empty (unknown, anonymous or temporary), the routing key
    left out only when it equals the queue part actually emitted (MX14 H1: a reply to an anonymous queue on the
    default exchange keeps its routing key). ``queue``, the queue consumed, is not needed for that rule."""
    parts = [p for p in (exchange, routing_key if routing_key != queue_part else "", queue_part) if p]
    return ":".join(parts)


def metric_destination(template: str | None, exchange: str) -> str:
    """The ``messaging.destination.template`` of a metric point (design MQ-D14, corrected 2026-12-12 MX6): the
    template, else the exchange (``amq.default`` for the default exchange); never the composite name or the
    routing key."""
    return template or exchange or _DEFAULT_EXCHANGE


def _text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", "replace")
    return ""


class _HeaderGetter:
    """Header carrier (design MQ-D7): ``str`` or ``bytes`` values; a dict holds one value per key."""

    def get(self, carrier: Mapping, key: str) -> list | None:
        value = carrier.get(key) if isinstance(carrier, Mapping) else None
        text = _text(value)
        return [text] if text else None

    def keys(self, carrier: Mapping) -> list:
        return list(carrier.keys()) if isinstance(carrier, Mapping) else []


_GETTER = _HeaderGetter()


def _propagator_fields() -> set:
    try:
        return set(propagate.get_global_textmap().fields or ())
    except Exception:  # noqa: BLE001 - a custom propagator without fields
        return set()


def inject_headers(ctx: Any, headers: Mapping | None) -> dict | None:
    """A copy of ``headers`` in which the propagator's fields are replaced by what it injects from ``ctx`` (MQ6: no
    stale ``traceparent`` left, other headers kept, the caller's map untouched). ``None`` stays ``None`` when
    nothing is injected."""
    out = dict(headers) if isinstance(headers, Mapping) else {}
    for field in _propagator_fields():
        out.pop(field, None)
    propagate.inject(out, context=ctx)
    if headers is None and not out:
        return None
    return out


def _valid_links(links: Iterable) -> list:
    """Links from :class:`~opentelemetry.trace.Link` or :class:`~opentelemetry.trace.SpanContext`; invalid dropped."""
    out = []
    for item in links or ():
        context = item.context if isinstance(item, Link) else item
        if isinstance(context, SpanContext) and context.is_valid:
            out.append(item if isinstance(item, Link) else Link(context))
    return out


def _with_baggage(ctx: Any, entries: Mapping) -> Any:
    """``ctx`` whose baggage is exactly ``entries``."""
    ctx = _baggage.clear(context=ctx)
    for key, value in entries.items():
        ctx = _baggage.set_baggage(key, value, context=ctx)
    return ctx


def _reply_code(exc: BaseException) -> int | None:
    """The AMQP reply code of a pika or aiormq channel / connection exception, else None."""
    for cls in type(exc).__mro__:
        if cls.__module__.startswith("aiormq") and cls.__name__ in _AIORMQ_CODES:
            return _AIORMQ_CODES[cls.__name__]
    module = type(exc).__module__
    if not (module.startswith("pika") or module.startswith("aiormq") or module.startswith("aio_pika")):
        return None
    try:
        code = getattr(exc, "reply_code", None)
        if code is None and exc.args:
            code = exc.args[0]
    except Exception:  # noqa: BLE001 - a hostile property
        return None
    return code if isinstance(code, int) and not isinstance(code, bool) else None


def _is_broker_nack(exc: BaseException) -> bool:
    """pika ``NackError`` (blocking channel in confirm mode), aiormq ``DeliveryError`` with a ``Basic.Nack`` or
    ``Basic.Reject`` frame (aio-pika publisher confirms; a ``PublishError`` carries a ``Basic.Return``)."""
    cls = type(exc)
    if cls.__name__ == "NackError" and cls.__module__.startswith("pika"):
        return True
    if any(c.__name__ == "DeliveryError" and c.__module__.startswith("aiormq") for c in cls.__mro__):
        frame = getattr(exc, "frame", None)
        return type(frame).__name__ in ("Nack", "Reject")
    return False


def _return_code(exc: BaseException) -> int | None:
    """The reply code of a ``Basic.Return`` (a mandatory message the broker could not route): pika
    ``UnroutableError`` (``messages[0].method.reply_code``) and aiormq ``PublishError``
    (``message.delivery.reply_code``); None for anything else. Never raises."""
    try:
        names = {(c.__name__, c.__module__.split(".")[0]) for c in type(exc).__mro__}
        if ("UnroutableError", "pika") in names:
            messages = getattr(exc, "messages", None) or ()
            method = getattr(messages[0], "method", None) if messages else None
            code = getattr(method, "reply_code", None)
        elif ("PublishError", "aiormq") in names:
            code = getattr(getattr(getattr(exc, "message", None), "delivery", None), "reply_code", None)
        else:
            return None
    except Exception:  # noqa: BLE001 - a hostile attribute
        return None
    return code if isinstance(code, int) and not isinstance(code, bool) else None


def _is_channel_state_error(exc: BaseException) -> bool:
    """pika ``ChannelClosedByClient`` / ``ChannelWrongStateError`` or aiormq ``ChannelInvalidStateError`` (aio-pika
    re-exports it): a publish on a closed channel."""
    return any((c.__module__.split(".")[0], c.__name__) in _CHANNEL_STATE_ERRORS for c in type(exc).__mro__)


def send_error_type(exc: BaseException) -> str:
    """``error.type`` of a failed send (design MQ-D11 item 2): the reply name of a ``Basic.Return`` (``no-route``),
    ``broker-nack`` for a publisher-confirm nack, the AMQP reply name of a channel or connection exception in the
    chain, ``channel-error`` for a publish on a channel closed by the client or in a wrong state (MX14 M1), else
    the D15 type."""
    seen = 0
    current: BaseException | None = exc
    while current is not None and seen < _MAX_CHAIN:
        returned = _return_code(current)
        if returned in AMQP_REPLY_NAMES:
            return AMQP_REPLY_NAMES[returned]
        if _is_broker_nack(current):
            return _BROKER_NACK
        code = _reply_code(current)
        if code in AMQP_REPLY_NAMES:
            return AMQP_REPLY_NAMES[code]
        if _is_channel_state_error(current):
            return _CHANNEL_ERROR
        current = current.__cause__ or current.__context__
        seen += 1
    return error_type(exc)


class _RateLimited:
    """One line when a reason first occurs, then at most one per interval with the count since the last line.

    :meth:`occur` returns ``(count, due, first)``: ``first`` is the process's first line for the reason."""

    def __init__(self, interval: float, clock: Callable[[], float] = time.monotonic) -> None:
        self.interval = interval
        self.clock = clock
        self._lock = threading.Lock()
        self._last: float | None = None
        self._pending = 0

    def occur(self) -> tuple[int, bool, bool]:
        with self._lock:
            now = self.clock()
            self._pending += 1
            if self._last is not None and now - self._last < self.interval:
                return 0, False, False
            first = self._last is None
            count, self._pending, self._last = self._pending, 0, now
            return count, True, first


_outbox_reasons = {REASON_MISSING: _RateLimited(OUTBOX_DIAG_INTERVAL_S),
                   REASON_MALFORMED: _RateLimited(OUTBOX_DIAG_INTERVAL_S)}


# ── outbox, send links, send template (MQ8, MQ9; design MQ-D9, MQ-D10) ────

def store_context() -> dict:
    """The current trace context and baggage as a string map (``traceparent``, ``tracestate``, ``baggage`` as
    ``OTEL_PROPAGATORS`` writes them), to save with an outbox row and give to :func:`outbox` (MQ8)."""
    carrier: dict = {}
    propagate.inject(carrier)
    return {k: v for k, v in carrier.items() if isinstance(k, str) and isinstance(v, str)}


class _OutboxScope:
    __slots__ = ("stored", "baggage", "relay")

    def __init__(self, stored: SpanContext | None, entries: dict, relay: SpanContext) -> None:
        self.stored = stored
        self.baggage = entries
        self.relay = relay


class _VarScope:
    """A context manager that sets a context variable and resets it on exit (sync and async ``with``)."""

    def __init__(self, var: contextvars.ContextVar, value: Any) -> None:
        self._var, self._value, self._token = var, value, None

    def __enter__(self) -> Any:
        self._token = self._var.set(self._value)
        return self._value

    def __exit__(self, *exc: Any) -> bool:
        if self._token is not None:
            try:
                self._var.reset(self._token)
            except ValueError:  # exited in another context: leave the variable as it is
                pass
            self._token = None
        return False

    async def __aenter__(self) -> Any:
        return self.__enter__()

    async def __aexit__(self, *exc: Any) -> bool:
        return self.__exit__(*exc)


def outbox(stored: Mapping) -> _VarScope:
    """A scope in which every publish is a send span child of ``stored`` (a map from :func:`store_context`), with
    a link to the span current when the scope is entered (the relay's span), injecting its own context and the
    stored baggage (MQ8, design MQ-D9).

    A map without a valid trace context leaves the send spans under the current context, with the same link, and
    writes one diagnostics line per reason (``missing traceparent`` / ``malformed traceparent``): the first
    occurrence at once, then at most one per reason every 5 minutes with the count since the previous line. The
    map's values are never printed. With a propagator that reads no ``traceparent`` (``OTEL_PROPAGATORS=none``) no
    line is written.

    Raises:
        TypeError: ``stored`` is not a mapping (contract R8).
    """
    if not isinstance(stored, Mapping):
        raise TypeError(f"outbox() needs the mapping store_context() returned, got {type(stored).__name__}")
    carrier = {k: v for k, v in stored.items() if isinstance(k, str) and isinstance(v, str)}
    extracted = propagate.extract(carrier, context=Context())
    span_context = trace.get_current_span(extracted).get_span_context()
    entries = dict(_baggage.get_all(extracted) or {})
    relay = trace.get_current_span().get_span_context()
    valid = span_context if span_context.is_valid else None
    if valid is None and "traceparent" in _propagator_fields():
        reason = REASON_MALFORMED if carrier.get("traceparent") else REASON_MISSING
        count, due, first = _outbox_reasons[reason].occur()
        if due and first:
            _log.warning("[OtelHelper] RabbitMQ: an outbox stored context has no valid trace context (%s); the "
                         "send spans of the scope use the current context (first occurrence).", reason)
        elif due:
            _log.warning("[OtelHelper] RabbitMQ: an outbox stored context has no valid trace context (%s); the "
                         "send spans of the scope use the current context (%d since the last line).", reason, count)
    return _VarScope(_OUTBOX, _OutboxScope(valid, entries, relay))


def send_links(*links: Any) -> _VarScope:
    """A scope whose publishes start their send spans with these links (``Link`` or ``SpanContext``), after the
    links of an enclosing scope (MQ9, design MQ-D10). Invalid span contexts are dropped."""
    return _VarScope(_SEND_LINKS, tuple(_SEND_LINKS.get()) + tuple(_valid_links(links)))


def send_template(template: str) -> _VarScope:
    """A scope whose publishes use ``template`` as ``messaging.destination.template`` and in the span name, instead
    of the exchange (MQ3, design MQ-D6).

    Raises:
        TypeError / ValueError: ``template`` is not a non-empty ``str`` (contract R8).
    """
    if not isinstance(template, str):
        raise TypeError(f"send_template() needs a str, got {type(template).__name__}")
    if not template:
        raise ValueError("send_template() needs a non-empty template")
    return _VarScope(_SEND_TEMPLATE, template)


# ── send spans (MQ2, MQ5, MQ6, MQ10, MQ11; design MQ-D24) ─────────────────

class _Send:
    """One send span between its start and its end."""

    __slots__ = ("settings", "span", "start_ns", "template", "address", "done")

    def __init__(self, settings: _Settings, span: Any, start_ns: int, template: str, address: tuple | None) -> None:
        self.settings, self.span, self.start_ns = settings, span, start_ns
        self.template, self.address = template, address
        self.done = False

    def finish(self, exc: BaseException | None) -> None:
        """End the span (Unset, or ERROR with ``error.type`` for a failure, never a record: MQ12) and record the
        duration and the sent count with the span current. Never raises."""
        if self.done:
            return
        self.done = True
        try:
            end_ns = time.time_ns()
            failure = None
            if exc is not None and not is_cancellation(exc):
                failure = send_error_type(exc)
                self.span.set_attribute(K_ERROR_TYPE, failure)
                self.span.set_status(Status(StatusCode.ERROR))
            self.span.end(end_time=end_ns)
            base = {K_SYSTEM: _SYSTEM, K_OPERATION_NAME: _PUBLISH}
            tail = {K_DESTINATION_TEMPLATE: self.template, **_server_attributes(self.address)}
            if failure is not None:
                tail[K_ERROR_TYPE] = failure
            instruments = self.settings.instruments()
            with trace.use_span(self.span, end_on_exit=False, record_exception=False, set_status_on_exception=False):
                instruments.operation_duration.record(max(0, end_ns - self.start_ns) / 1e9,
                                                      {**base, K_OPERATION_TYPE: _SEND, **tail})
                instruments.sent.add(1, {**base, **tail})
        except Exception as e:  # noqa: BLE001
            warn_contained(_log, "rabbitmq:send-end", e, "[OtelHelper] A RabbitMQ send span or point was not "
                           "completed (%s).", type(e).__name__)


def _server_attributes(address: tuple | None) -> dict:
    if not address or not address[0]:
        return {}
    out = {K_SERVER_ADDRESS: address[0]}
    if isinstance(address[1], int) and not isinstance(address[1], bool) and address[1] > 0:
        out[K_SERVER_PORT] = address[1]
    return out


def _start_send(settings: _Settings, exchange: str, routing_key: str, headers: Mapping | None,
                message_id: Any, correlation_id: Any, address: tuple | None) -> tuple[_Send, dict | None]:
    """Start the send span of a publish; returns it with the headers to publish (a copy carrying the injection)."""
    exchange = exchange if isinstance(exchange, str) else ""
    routing_key = routing_key if isinstance(routing_key, str) else ""
    template = _SEND_TEMPLATE.get() or default_send_template(exchange, routing_key)
    parent = _context.get_current()
    inject_entries = dict(_baggage.get_all(parent) or {})
    links: list = []
    scope = _OUTBOX.get()
    if scope is not None:
        if scope.relay.is_valid:
            links.append(Link(scope.relay))
        if scope.stored is not None:
            parent = trace.set_span_in_context(trace.NonRecordingSpan(scope.stored), parent)
        inject_entries = scope.baggage
    links.extend(_SEND_LINKS.get())
    attributes = {K_SYSTEM: _SYSTEM, K_OPERATION_NAME: _PUBLISH, K_OPERATION_TYPE: _SEND,
                  K_DESTINATION_NAME: send_destination(exchange, routing_key), K_DESTINATION_TEMPLATE: template}
    if routing_key:
        attributes[K_ROUTING_KEY] = routing_key
    if isinstance(message_id, str) and message_id:
        attributes[K_MESSAGE_ID] = message_id
    if isinstance(correlation_id, str) and correlation_id:
        attributes[K_CONVERSATION_ID] = correlation_id
    attributes.update(_server_attributes(address))
    start_ns = time.time_ns()
    span = settings.tracer().start_span(f"{_PUBLISH} {template}", context=parent, kind=SpanKind.PRODUCER,
                                        attributes=attributes, links=links or None, start_time=start_ns)
    inject_ctx = _with_baggage(trace.set_span_in_context(span, parent), inject_entries)
    return _Send(settings, span, start_ns, template, address), inject_headers(inject_ctx, headers)


# ── process spans (MQ2, MQ5, MQ7, MQ10–MQ13; design MQ-D8, MQ-D11, MQ-D12) ──

class _Delivery:
    """What a process span reads from one delivery, whatever the client."""

    __slots__ = ("key", "exchange", "routing_key", "tag", "headers", "message_id", "correlation_id",
                 "consumer_tag", "address")

    def __init__(self, key: Any, exchange: Any, routing_key: Any, tag: Any, headers: Any, message_id: Any,
                 correlation_id: Any, consumer_tag: Any, address: tuple | None) -> None:
        self.key = key
        self.exchange = exchange if isinstance(exchange, str) else ""
        self.routing_key = routing_key if isinstance(routing_key, str) else ""
        self.tag = tag if isinstance(tag, int) and not isinstance(tag, bool) else None
        self.headers = headers if isinstance(headers, Mapping) else {}
        self.message_id = message_id if isinstance(message_id, str) and message_id else None
        self.correlation_id = correlation_id if isinstance(correlation_id, str) and correlation_id else None
        self.consumer_tag = consumer_tag if isinstance(consumer_tag, str) and consumer_tag else None
        self.address = address


class _ProcessState:
    """One active process span: the settlement attributes go on it while it is active (MQ13)."""

    __slots__ = ("span", "key", "tag", "active", "lock")

    def __init__(self, span: Any, key: Any, tag: int | None) -> None:
        self.span, self.key, self.tag = span, key, tag
        self.active = True
        self.lock = threading.Lock()

    def settle(self, settlement: str, requeue: Any) -> None:
        with self.lock:
            if self.active:
                self.span.set_attributes({K_SETTLEMENT: settlement, K_REQUEUE: bool(requeue)})

    def same(self, delivery: _Delivery) -> bool:
        return self.key is delivery.key and self.tag == delivery.tag


def _register_active(state: _ProcessState) -> None:
    if state.key is None or state.tag is None:
        return
    with _registry_lock:
        try:
            _active.setdefault(state.key, {})[state.tag] = state
        except TypeError:  # a key that cannot be weakly referenced: no settlement interception
            pass


def _unregister_active(state: _ProcessState) -> None:
    with state.lock:
        state.active = False
    if state.key is None or state.tag is None:
        return
    with _registry_lock:
        try:
            spans = _active.get(state.key)
        except TypeError:
            return
        if spans is not None and spans.get(state.tag) is state:
            del spans[state.tag]


def _settle(key: Any, tag: Any, multiple: Any, settlement: str, requeue: Any) -> None:
    """Record a nack / reject on the active span of ``tag`` on the channel ``key``; with ``multiple`` on every
    active span whose tag is <= ``tag`` (every one for tag 0, AMQP's "all outstanding"). Never raises."""
    try:
        if not isinstance(tag, int) or isinstance(tag, bool):
            return
        with _registry_lock:
            spans = dict(_active.get(key) or {})
        for state_tag, state in spans.items():
            if state_tag == tag or (multiple and (tag == 0 or state_tag <= tag)):
                state.settle(settlement, requeue)
    except Exception as e:  # noqa: BLE001
        warn_contained(_log, "rabbitmq:settle", e, "[OtelHelper] A RabbitMQ settlement was not recorded (%s).",
                       type(e).__name__)


def _remember(store: weakref.WeakKeyDictionary, owner: Any, key: Any, value: Any) -> None:
    """``store[owner][key] = value``, at most :data:`_REGISTRY_MAX` keys per owner (oldest leave first)."""
    if owner is None:
        return
    with _registry_lock:
        try:
            entries = store.get(owner)
            if entries is None:
                entries = collections.OrderedDict()
                store[owner] = entries
        except TypeError:
            return
        entries[key] = value
        entries.move_to_end(key)
        while len(entries) > _REGISTRY_MAX:
            entries.popitem(last=False)


def _lookup(store: weakref.WeakKeyDictionary, owner: Any, key: Any) -> Any:
    if owner is None or key is None:
        return None
    with _registry_lock:
        try:
            entries = store.get(owner)
        except TypeError:
            return None
        return entries.get(key) if entries is not None else None


def _connection_of(channel_key: Any) -> Any:
    return getattr(channel_key, "connection", None)


class _ProcessCall:
    """The process span of one delivery: :meth:`start`, then :meth:`finish` with the handler's outcome."""

    def __init__(self, settings: _Settings, delivery: _Delivery, *, queue: str | None = None,
                 anonymous: bool = False, temporary: bool = False, link_only: bool | None = None,
                 links: Iterable = (), template: str | None = None) -> None:
        self.settings = settings
        self.delivery = delivery
        known = queue
        if known is None:
            entry = _lookup(_tags, delivery.key, delivery.consumer_tag)
            if entry is not None:
                known, anon, temp = entry
                anonymous, temporary = anonymous or anon, temporary or temp
        if known is not None:
            declared = _lookup(_declared, _connection_of(delivery.key), known)
            if declared is not None:
                anonymous, temporary = anonymous or declared[0], temporary or declared[1]
            anonymous = anonymous or known == "" or known.startswith(_SERVER_NAMED)
        self.queue = known or ""
        self.anonymous, self.temporary = anonymous, temporary
        self.queue_part = "" if anonymous or temporary else self.queue
        self.template = template or self.queue_part or None
        self.destination = process_destination(delivery.exchange, delivery.routing_key, self.queue, self.queue_part)
        self.link_only = settings.link_only if link_only is None else bool(link_only)
        self.extra = _valid_links(links)
        self.span: Any = None
        self.state: _ProcessState | None = None
        self.handler_context: Any = None
        self.start_ns = 0
        self.done = False

    def start(self) -> None:
        delivery = self.delivery
        ambient_ctx = _context.get_current()
        extracted = propagate.extract(delivery.headers, context=Context(), getter=_GETTER)
        creation = trace.get_current_span(extracted).get_span_context()
        entries = dict(_baggage.get_all(extracted) or {})
        ambient = trace.get_current_span(ambient_ctx).get_span_context()
        base = _with_baggage(ambient_ctx, entries) if entries else ambient_ctx
        start_ctx = base
        links: list = []
        if creation.is_valid:
            links.append(Link(creation))
            if not self.link_only:
                start_ctx = trace.set_span_in_context(trace.NonRecordingSpan(creation), base)
                if ambient.is_valid and (ambient.trace_id, ambient.span_id) != (creation.trace_id, creation.span_id):
                    links.append(Link(ambient))
        links.extend(self.extra)
        attributes: dict = {K_SYSTEM: _SYSTEM, K_OPERATION_NAME: _PROCESS, K_OPERATION_TYPE: _PROCESS}
        if self.destination:
            attributes[K_DESTINATION_NAME] = self.destination
        if self.template:
            attributes[K_DESTINATION_TEMPLATE] = self.template
        if self.anonymous:
            attributes[K_DESTINATION_ANONYMOUS] = True
        if self.temporary:
            attributes[K_DESTINATION_TEMPORARY] = True
        if delivery.routing_key:
            attributes[K_ROUTING_KEY] = delivery.routing_key
        if delivery.tag is not None:
            attributes[K_DELIVERY_TAG] = delivery.tag
        if delivery.message_id:
            attributes[K_MESSAGE_ID] = delivery.message_id
        if delivery.correlation_id:
            attributes[K_CONVERSATION_ID] = delivery.correlation_id
        attributes.update(_server_attributes(delivery.address))
        name = f"{_PROCESS} {self.template}" if self.template else _PROCESS
        self.start_ns = time.time_ns()
        self.span = self.settings.tracer().start_span(name, context=start_ctx, kind=SpanKind.CONSUMER,
                                                      attributes=attributes, links=links or None,
                                                      start_time=self.start_ns)
        self.state = _ProcessState(self.span, delivery.key, delivery.tag)
        _register_active(self.state)
        self.handler_context = trace.set_span_in_context(self.span, base)

    def finish(self, exc: BaseException | None) -> None:
        """End the span with the outcome of ``exc`` (MQ11), write the record (MQ12) and the two points (MQ10).
        Never raises."""
        if self.done or self.span is None:
            return
        self.done = True
        try:
            if self.state is not None:
                _unregister_active(self.state)
            failure = None
            if exc is not None and not is_cancellation(exc):
                failure = error_type(exc)
                self.span.set_attribute(K_ERROR_TYPE, failure)
                self.span.set_status(Status(StatusCode.ERROR))
                self._record(exc, failure)
            end_ns = time.time_ns()
            self.span.end(end_time=end_ns)
            attributes = {K_SYSTEM: _SYSTEM, K_OPERATION_NAME: _PROCESS,
                          K_DESTINATION_TEMPLATE: metric_destination(self.template, self.delivery.exchange),
                          **_server_attributes(self.delivery.address)}
            instruments = self.settings.instruments()
            with trace.use_span(self.span, end_on_exit=False, record_exception=False, set_status_on_exception=False):
                instruments.consumed.add(1, attributes)
                if failure is not None:
                    attributes = {**attributes, K_ERROR_TYPE: failure}
                instruments.process_duration.record(max(0, end_ns - self.start_ns) / 1e9, attributes)
        except Exception as e:  # noqa: BLE001
            warn_contained(_log, "rabbitmq:process-end", e, "[OtelHelper] A RabbitMQ process span or point was not "
                           "completed (%s).", type(e).__name__)

    def _record(self, exc: BaseException, failure: str) -> None:
        message, attributes = exception_attributes(exc, error_type(exc))
        attributes[K_SYSTEM] = _SYSTEM
        if self.destination:
            attributes[K_DESTINATION_NAME] = self.destination
        attributes[K_OPERATION_NAME] = _PROCESS
        attributes[K_ERROR_TYPE] = failure
        emit_exception_record(self.span, message, attributes, logger=_record_log)


class _Running:
    """Runs a handler in a started process call: the span and the extracted baggage current, the state set for the
    settlement interception and for an inner :func:`process` of the same delivery."""

    def __init__(self, call: _ProcessCall) -> None:
        self.call = call
        self._tokens: tuple = ()

    def enter(self) -> Any:
        self.call.start()
        state_token = _ACTIVE_PROCESS.set(self.call.state)
        context_token = _context.attach(self.call.handler_context)
        self._tokens = (state_token, context_token)
        return self.call.span

    def exit(self, exc: BaseException | None) -> None:
        if self._tokens:
            state_token, context_token = self._tokens
            self._tokens = ()
            try:
                _context.detach(context_token)
            except Exception:  # noqa: BLE001 - detached in another context
                pass
            try:
                _ACTIVE_PROCESS.reset(state_token)
            except ValueError:
                pass
        self.call.finish(exc)


def _nested(delivery: _Delivery) -> _ProcessState | None:
    """The active process state of the same delivery (MQ17: no second span)."""
    state = _ACTIVE_PROCESS.get()
    return state if state is not None and state.active and state.same(delivery) else None


def _run_sync(call: _ProcessCall, fn: Callable[[], Any]) -> Any:
    if _nested(call.delivery) is not None:
        return fn()
    running = _Running(call)
    try:
        running.enter()
    except Exception as e:  # noqa: BLE001 - the handler still runs
        warn_contained(_log, "rabbitmq:process-start", e, "[OtelHelper] A RabbitMQ process span was not started "
                       "(%s).", type(e).__name__)
        return fn()
    try:
        result = fn()
    except BaseException as exc:
        running.exit(exc)
        raise
    running.exit(None)
    return result


async def _run_async(call: _ProcessCall, fn: Callable[[], Any]) -> Any:
    if _nested(call.delivery) is not None:
        result = fn()
        return await result if inspect.isawaitable(result) else result
    running = _Running(call)
    try:
        running.enter()
    except Exception as e:  # noqa: BLE001
        warn_contained(_log, "rabbitmq:process-start", e, "[OtelHelper] A RabbitMQ process span was not started "
                       "(%s).", type(e).__name__)
        result = fn()
        return await result if inspect.isawaitable(result) else result
    try:
        result = fn()
        if inspect.isawaitable(result):
            result = await result
    except BaseException as exc:
        running.exit(exc)
        raise
    running.exit(None)
    return result


# ── deliveries per client ─────────────────────────────────────────────────

def _pika_impl(channel: Any) -> Any:
    """The ``pika.channel.Channel`` of a ``BlockingChannel`` (its ``_impl``), else the channel itself."""
    blocking = _clients.get("pika_blocking_channel")
    if blocking is None:
        blocking = getattr(sys.modules.get("pika.adapters.blocking_connection"), "BlockingChannel", None)
    if isinstance(blocking, type) and isinstance(channel, blocking):
        return getattr(channel, "_impl", channel)
    return channel


def _pika_address(impl: Any) -> tuple | None:
    """The configured broker of a pika channel: its connection's parameters host and port (MQ-D6)."""
    params = getattr(getattr(impl, "connection", None), "params", None)
    host, port = getattr(params, "host", None), getattr(params, "port", None)
    if not isinstance(host, str) or not host:
        return None
    return host, port if isinstance(port, int) and not isinstance(port, bool) else None


def _url_address(url: Any) -> tuple | None:
    """The host and port of a yarl URL (aio-pika / aiormq), the scheme's default port when it has none."""
    host = getattr(url, "host", None)
    if not isinstance(host, str) or not host:
        return None
    port = getattr(url, "explicit_port", None)
    if port is None:
        port = getattr(url, "port", None)
    if not isinstance(port, int) or isinstance(port, bool):
        port = _DEFAULT_PORTS.get(getattr(url, "scheme", ""), None)
    return host, port


def _pika_delivery(channel: Any, method: Any, properties: Any) -> _Delivery:
    impl = _pika_impl(channel)
    return _Delivery(impl, getattr(method, "exchange", ""), getattr(method, "routing_key", ""),
                     getattr(method, "delivery_tag", None), getattr(properties, "headers", None),
                     getattr(properties, "message_id", None), getattr(properties, "correlation_id", None),
                     getattr(method, "consumer_tag", None), _pika_address(impl))


def _aio_channel(message: Any) -> Any:
    """The aiormq channel of an aio-pika ``IncomingMessage`` (its private field: the property raises once closed)."""
    channel = getattr(message, "_IncomingMessage__channel", None)
    if channel is None:
        try:
            channel = message.channel
        except Exception:  # noqa: BLE001 - closed
            channel = None
    return channel


def _aio_delivery(message: Any) -> _Delivery:
    channel = _aio_channel(message)
    return _Delivery(channel, getattr(message, "exchange", ""), getattr(message, "routing_key", ""),
                     getattr(message, "delivery_tag", None), getattr(message, "headers", None),
                     getattr(message, "message_id", None), getattr(message, "correlation_id", None),
                     getattr(message, "consumer_tag", None),
                     _url_address(getattr(getattr(channel, "connection", None), "url", None)))


def _is_aio_message(value: Any) -> bool:
    return hasattr(value, "delivery_tag") and hasattr(value, "headers") and hasattr(value, "nack") and not hasattr(
        value, "basic_publish")


def _delivery_of(args: tuple) -> _Delivery:
    """An aio-pika message, or a pika ``(channel, method, properties[, body])`` whose method has a delivery tag."""
    if len(args) == 1 and _is_aio_message(args[0]):
        return _aio_delivery(args[0])
    if len(args) in (3, 4) and hasattr(args[1], "delivery_tag"):
        return _pika_delivery(args[0], args[1], args[2])
    raise TypeError("process() needs an aio-pika IncomingMessage, or a pika (channel, method, properties[, body])")


def _find_delivery(args: tuple) -> _Delivery | None:
    """The delivery among a handler's positional arguments: at ``args[0:]``, else at ``args[1:]`` (a method whose
    first argument is ``self``). An aio-pika message first, then a pika ``channel, method, properties``."""
    for rest in (args, args[1:]):
        if rest and _is_aio_message(rest[0]):
            return _aio_delivery(rest[0])
        if len(rest) >= 3 and hasattr(rest[1], "delivery_tag"):
            return _pika_delivery(rest[0], rest[1], rest[2])
    return None


class _ProcessScope:
    """The context manager :func:`process` returns (sync ``with`` and ``async with``)."""

    def __init__(self, call: _ProcessCall) -> None:
        self._call = call
        self._running: _Running | None = None
        self._nested = False

    def __enter__(self) -> Any:
        state = _nested(self._call.delivery)
        if state is not None:
            self._nested = True
            return state.span
        running = _Running(self._call)
        try:
            span = running.enter()
        except Exception as e:  # noqa: BLE001
            warn_contained(_log, "rabbitmq:process-start", e, "[OtelHelper] A RabbitMQ process span was not "
                           "started (%s).", type(e).__name__)
            return trace.INVALID_SPAN
        self._running = running
        return span

    def __exit__(self, exc_type: Any, exc: BaseException | None, tb: Any) -> bool:
        running, self._running = self._running, None
        if running is not None:
            running.exit(exc)
        return False

    async def __aenter__(self) -> Any:
        return self.__enter__()

    async def __aexit__(self, exc_type: Any, exc: BaseException | None, tb: Any) -> bool:
        return self.__exit__(exc_type, exc, tb)


def _check_options(link_only: Any, template: Any, queue: Any, anonymous: Any, temporary: Any) -> None:
    if link_only is not None and not isinstance(link_only, bool):
        raise TypeError(f"link_only must be a bool, got {type(link_only).__name__}")
    for name, value in (("anonymous", anonymous), ("temporary", temporary)):
        if not isinstance(value, bool):
            raise TypeError(f"{name} must be a bool, got {type(value).__name__}")
    if template is not None and (not isinstance(template, str) or not template):
        raise ValueError("template must be a non-empty str")
    if queue is not None and not isinstance(queue, str):
        raise TypeError(f"queue must be a str, got {type(queue).__name__}")


def process(*delivery: Any, queue: str | None = None, link_only: bool | None = None, links: Iterable = (),
            template: str | None = None, anonymous: bool = False, temporary: bool = False) -> _ProcessScope:
    """A CONSUMER process span "process {queue}" around the handling of one delivery (MQ2, MQ5, MQ7; design MQ-D8).

    ``delivery`` is an aio-pika ``IncomingMessage``, or a pika ``channel, method, properties`` (``body`` may
    follow), as ``BlockingChannel.consume()`` and ``basic_get`` give them. Use it as ``with`` or ``async with``;
    it gives the span. The span is a child of the creation context extracted from the message headers with the
    global propagator, links to it, and to the span current at the call when that one is valid and different;
    with ``link_only`` its parent is the current span (or a root) and it links to the creation context. ``links``
    (``Link`` or ``SpanContext``) are added; invalid ones are dropped. The block runs with the span current and
    the extracted baggage.

    The queue is ``queue``, else the one of the consume that delivered it (every ``basic_consume``, ``consume()``,
    ``Queue.consume`` and ``queue.iterator()`` seen by :func:`instrument_rabbitmq`), else unknown (left out of the
    name and the destination). A server-named (``amq.gen-*``), exclusive or auto-delete queue (declared through
    the instrumented client, or ``anonymous`` / ``temporary``) is left out of the name ("process"), the
    destination and the template, and sets ``messaging.destination.anonymous`` / ``temporary``.

    An exception leaving the block ends the span ERROR without description, ``error.type`` its D15 type, and
    writes one ERROR record in the span's context on ``staffops_otel_helper.failure.rabbitmq`` (sampled or not);
    a cancellation (``asyncio.CancelledError``, ``KeyboardInterrupt``, ``SystemExit``) leaves it Unset. A nack or
    reject of the delivery inside the block sets ``otelhelper.messaging.settlement`` / ``requeue`` without changing
    the status. The helper never settles the delivery. Inside an automatic process span (a consume callback) of
    the same delivery, no second span is made. Works without :func:`instrument_rabbitmq` (global providers).

    Raises:
        TypeError / ValueError: an invalid delivery or option (contract R8).
    """
    _check_options(link_only, template, queue, anonymous, temporary)
    call = _ProcessCall(_current_settings(), _delivery_of(delivery), queue=queue, anonymous=anonymous,
                        temporary=temporary, link_only=link_only, links=tuple(links or ()), template=template)
    return _ProcessScope(call)


def processor(*, queue: str | None = None, link_only: bool | None = None, links: Iterable = (),
              template: str | None = None, anonymous: bool = False, temporary: bool = False) -> Callable:
    """A decorator form of :func:`process` for a handler whose arguments are the delivery: an aio-pika
    ``handler(message)`` or a pika ``handler(channel, method, properties, body)`` (a coroutine function works too).
    A method works as well: a first argument that is not part of the delivery (``self``) is skipped, so
    ``handler(self, message)`` and ``handler(self, channel, method, properties, body)`` get the span. A call whose
    arguments are not a delivery runs without a span (one diagnostics line)."""
    _check_options(link_only, template, queue, anonymous, temporary)
    options = {"queue": queue, "link_only": link_only, "links": tuple(links or ()), "template": template,
               "anonymous": anonymous, "temporary": temporary}

    def decorate(fn: Callable) -> Callable:
        def call_for(args: tuple) -> _ProcessCall | None:
            delivery = _find_delivery(args)
            if delivery is None:
                warn_once_per_process(_log, "rabbitmq:processor-args", "[OtelHelper] RabbitMQ processor: the "
                                      "handler was not called with a delivery; it runs without a span.")
                return None
            return _ProcessCall(_current_settings(), delivery, **options)

        if inspect.iscoroutinefunction(fn):
            @functools.wraps(fn)
            async def async_handler(*args: Any, **kwargs: Any) -> Any:
                call = call_for(args)
                if call is None:
                    return await fn(*args, **kwargs)
                return await _run_async(call, lambda: fn(*args, **kwargs))

            return async_handler

        @functools.wraps(fn)
        def handler(*args: Any, **kwargs: Any) -> Any:
            call = call_for(args)
            if call is None:
                return fn(*args, **kwargs)
            return _run_sync(call, lambda: fn(*args, **kwargs))

        return handler

    return decorate


def nack(target: Any, delivery_tag: int | None = None, *, multiple: bool = False, requeue: bool = True) -> Any:
    """Nack a delivery and record the settlement on its active process span (MQ13): an aio-pika
    ``IncomingMessage`` (returns the coroutine of ``message.nack``, to await), or a pika channel and delivery tag
    (``channel.basic_nack``). The client's own ``basic_nack`` / ``nack()`` are intercepted the same way once
    :func:`instrument_rabbitmq` ran."""
    if _is_aio_message(target):
        if not _patched_attr("aio_pika", "nack"):
            _settle(_aio_channel(target), getattr(target, "delivery_tag", None), multiple, "nack", requeue)
        return target.nack(multiple=multiple, requeue=requeue)
    if not _patched_attr("pika", "basic_nack"):
        _settle(_pika_impl(target), delivery_tag, multiple, "nack", requeue)
    return target.basic_nack(delivery_tag=delivery_tag or 0, multiple=multiple, requeue=requeue)


def reject(target: Any, delivery_tag: int | None = None, *, requeue: bool = True) -> Any:
    """:func:`nack` for a reject (aio-pika ``message.reject``, pika ``channel.basic_reject``)."""
    if _is_aio_message(target):
        if not _patched_attr("aio_pika", "reject"):
            _settle(_aio_channel(target), getattr(target, "delivery_tag", None), False, "reject", requeue)
        return target.reject(requeue=requeue)
    if not _patched_attr("pika", "basic_reject"):
        _settle(_pika_impl(target), delivery_tag, False, "reject", requeue)
    return target.basic_reject(delivery_tag=delivery_tag or 0, requeue=requeue)


def _patched_attr(client: str, attribute: str) -> bool:
    with _lock:
        patched = tuple(_patched)
    return _settings[0] is not None and any(
        attr == attribute and getattr(cls, "__module__", "").startswith(client) for cls, attr in patched)


# ── contrib guard (MQ17, design MQ-D17) ───────────────────────────────────

_CONTRIB = {"pika": ("opentelemetry.instrumentation.pika", "PikaInstrumentor"),
            "aio_pika": ("opentelemetry.instrumentation.aio_pika", "AioPikaInstrumentor")}


def _contrib_active(client: str) -> bool:
    """True when contrib's instrumentor of ``client`` is active (its singleton reports it); one line, once."""
    module_name, class_name = _CONTRIB[client]
    module = sys.modules.get(module_name)
    if module is None:
        return False
    try:
        instance = getattr(getattr(module, class_name, None), "_instance", None)
        active = bool(getattr(instance, "_is_instrumented_by_opentelemetry", False))
    except Exception:  # noqa: BLE001
        return False
    if active:
        warn_once_per_process(_log, f"rabbitmq:contrib:{client}",
                              "[OtelHelper] RabbitMQ: %s.%s is active, so the helper's %s spans are off (no double "
                              "spans or headers); remove it to get the helper's.", module_name, class_name, client)
    return active


# ── pika patches ──────────────────────────────────────────────────────────

def _arg(args: tuple, kwargs: dict, index: int, name: str, default: Any = None) -> Any:
    if name in kwargs:
        return kwargs[name]
    return args[index] if len(args) > index else default


def _replace(args: tuple, kwargs: dict, index: int, name: str, value: Any) -> tuple[tuple, dict]:
    if name in kwargs or len(args) <= index:
        return args, {**kwargs, name: value}
    return args[:index] + (value,) + args[index + 1:], kwargs


def _pika_properties(pika: Any, properties: Any, headers: dict | None) -> Any:
    """A copy of ``properties`` with ``headers`` (a new ``BasicProperties`` when there were none)."""
    if properties is None:
        return pika.BasicProperties(headers=headers) if headers is not None else None
    out = copy.copy(properties)
    out.headers = headers
    return out


def _pika_send(original: Callable, self: Any, args: tuple, kwargs: dict, guarded: bool) -> Any:
    """A pika ``basic_publish`` (blocking or impl) inside a send span; the impl's, called by the blocking one,
    passes through (``guarded``)."""
    settings = _settings[0]
    if settings is None or (guarded and _SENDING.get()) or _contrib_active("pika"):
        return original(self, *args, **kwargs)
    try:
        exchange, routing_key = _arg(args, kwargs, 0, "exchange", ""), _arg(args, kwargs, 1, "routing_key", "")
        properties = _arg(args, kwargs, 3, "properties")
        send, headers = _start_send(settings, exchange, routing_key, getattr(properties, "headers", None),
                                    getattr(properties, "message_id", None),
                                    getattr(properties, "correlation_id", None), _pika_address(_pika_impl(self)))
        if headers is not None or properties is not None:
            args, kwargs = _replace(args, kwargs, 3, "properties",
                                    _pika_properties(_clients["pika"], properties, headers))
    except Exception as e:  # noqa: BLE001 - the publish goes on without a span
        warn_contained(_log, "rabbitmq:pika-send", e, "[OtelHelper] A RabbitMQ send span was not started (%s).",
                       type(e).__name__)
        return original(self, *args, **kwargs)
    token = _SENDING.set(True)
    try:
        result = original(self, *args, **kwargs)
    except BaseException as exc:
        _SENDING.reset(token)
        send.finish(exc)
        raise
    _SENDING.reset(token)
    send.finish(None)
    return result


def _wrap_blocking_publish(original: Callable) -> Callable:
    @functools.wraps(original)
    def basic_publish(self: Any, *args: Any, **kwargs: Any) -> Any:
        return _pika_send(original, self, args, kwargs, guarded=False)

    return basic_publish


def _wrap_impl_publish(original: Callable) -> Callable:
    @functools.wraps(original)
    def basic_publish(self: Any, *args: Any, **kwargs: Any) -> Any:
        return _pika_send(original, self, args, kwargs, guarded=True)

    return basic_publish


def _pika_callback(callback: Callable, queue: str) -> Callable:
    """The application's ``on_message_callback`` inside an automatic process span (queue known from the call)."""

    @functools.wraps(callback)
    def on_message(channel: Any, method: Any, properties: Any, body: Any) -> Any:
        settings = _settings[0]
        if settings is None or _contrib_active("pika"):
            return callback(channel, method, properties, body)
        try:
            call = _ProcessCall(settings, _pika_delivery(channel, method, properties), queue=queue)
        except Exception as e:  # noqa: BLE001
            warn_contained(_log, "rabbitmq:pika-process", e, "[OtelHelper] A RabbitMQ process span was not started "
                           "(%s).", type(e).__name__)
            return callback(channel, method, properties, body)
        return _run_sync(call, lambda: callback(channel, method, properties, body))

    on_message._staffops_rabbitmq = True  # type: ignore[attr-defined]
    return on_message


def _wrap_blocking_consume(original: Callable) -> Callable:
    @functools.wraps(original)
    def basic_consume(self: Any, *args: Any, **kwargs: Any) -> Any:
        callback = _arg(args, kwargs, 1, "on_message_callback")
        if _settings[0] is not None and callable(callback) and not getattr(callback, "_staffops_rabbitmq", False):
            queue = _arg(args, kwargs, 0, "queue", "")
            args, kwargs = _replace(args, kwargs, 1, "on_message_callback",
                                    _pika_callback(callback, queue if isinstance(queue, str) else ""))
        return original(self, *args, **kwargs)

    return basic_consume


def _wrap_impl_consume(original: Callable) -> Callable:
    @functools.wraps(original)
    def basic_consume(self: Any, *args: Any, **kwargs: Any) -> Any:
        queue = _arg(args, kwargs, 0, "queue", "")
        queue = queue if isinstance(queue, str) else ""
        callback = _arg(args, kwargs, 1, "on_message_callback")
        blocking = _clients.get("pika_blocking_channel")
        internal = isinstance(getattr(callback, "__self__", None), blocking) if isinstance(blocking, type) else False
        if (_settings[0] is not None and callable(callback) and not internal
                and not getattr(callback, "_staffops_rabbitmq", False)):
            args, kwargs = _replace(args, kwargs, 1, "on_message_callback", _pika_callback(callback, queue))
        tag = original(self, *args, **kwargs)
        if _settings[0] is not None and isinstance(tag, str) and tag:
            declared = _lookup(_declared, getattr(self, "connection", None), queue)
            anonymous, temporary = declared if declared is not None else (False, False)
            _remember(_tags, self, tag, (queue, anonymous or queue == "", temporary))
        return tag

    return basic_consume


def _wrap_impl_settle(original: Callable, settlement: str) -> Callable:
    multiple_index = 1 if settlement == "nack" else None

    @functools.wraps(original)
    def settle(self: Any, *args: Any, **kwargs: Any) -> Any:
        if _settings[0] is not None:
            tag = _arg(args, kwargs, 0, "delivery_tag", 0)
            multiple = _arg(args, kwargs, multiple_index, "multiple", False) if multiple_index is not None else False
            requeue = _arg(args, kwargs, 2 if settlement == "nack" else 1, "requeue", True)
            _settle(self, tag, multiple, settlement, requeue)
        return original(self, *args, **kwargs)

    return settle


def _wrap_impl_declare(original: Callable) -> Callable:
    @functools.wraps(original)
    def queue_declare(self: Any, *args: Any, **kwargs: Any) -> Any:
        if _settings[0] is None or _arg(args, kwargs, 1, "passive", False):
            return original(self, *args, **kwargs)
        queue = _arg(args, kwargs, 0, "queue", "")
        anonymous = queue == ""
        temporary = bool(_arg(args, kwargs, 3, "exclusive", False) or _arg(args, kwargs, 4, "auto_delete", False))
        if not (anonymous or temporary):
            return original(self, *args, **kwargs)
        connection = getattr(self, "connection", None)
        callback = _arg(args, kwargs, 6, "callback")
        if isinstance(queue, str) and queue:
            _remember(_declared, connection, queue, (anonymous, temporary))
        if callable(callback):
            def on_declared(frame: Any, *rest: Any, **kw: Any) -> Any:
                name = getattr(getattr(frame, "method", None), "queue", None)
                if isinstance(name, str) and name:
                    _remember(_declared, connection, name, (anonymous, temporary))
                return callback(frame, *rest, **kw)

            args, kwargs = _replace(args, kwargs, 6, "callback", on_declared)
        return original(self, *args, **kwargs)

    return queue_declare


# ── aio-pika patches ──────────────────────────────────────────────────────

def _aio_message_copy(message: Any, headers: dict | None) -> Any:
    """A copy of an aio-pika message with ``headers`` (``Message.__copy__``); the application's is untouched."""
    out = copy.copy(message)
    if out is message:
        raise TypeError("the message cannot be copied")
    out.headers = headers if headers is not None else {}
    return out


def _wrap_aio_publish(original: Callable) -> Callable:
    @functools.wraps(original)
    async def publish(self: Any, message: Any, *args: Any, **kwargs: Any) -> Any:
        settings = _settings[0]
        if settings is None or _contrib_active("aio_pika"):
            return await original(self, message, *args, **kwargs)
        try:
            routing_key = _arg(args, kwargs, 0, "routing_key", "")
            send, headers = _start_send(
                settings, getattr(self, "name", ""), routing_key, getattr(message, "headers", None),
                getattr(message, "message_id", None), getattr(message, "correlation_id", None),
                _url_address(getattr(getattr(getattr(self, "channel", None), "_connection", None), "url", None)))
        except Exception as e:  # noqa: BLE001
            warn_contained(_log, "rabbitmq:aio-send", e, "[OtelHelper] A RabbitMQ send span was not started (%s).",
                           type(e).__name__)
            return await original(self, message, *args, **kwargs)
        try:
            outgoing = _aio_message_copy(message, headers)
        except Exception as e:  # noqa: BLE001 - published as given, without propagation
            warn_contained(_log, "rabbitmq:aio-copy", e, "[OtelHelper] A RabbitMQ message could not be copied to "
                           "carry the trace context (%s); it is published without it.", type(e).__name__)
            outgoing = message
        try:
            result = await original(self, outgoing, *args, **kwargs)
        except BaseException as exc:
            send.finish(exc)
            raise
        send.finish(None)
        return result

    return publish


def _aio_callback(callback: Callable, queue: str, anonymous: bool, temporary: bool) -> Callable:
    """The application's ``Queue.consume`` callback inside an automatic process span."""
    try:
        from aio_pika.tools import ensure_awaitable

        inner = ensure_awaitable(callback)  # keeps aio-pika's warning for a plain function
    except Exception:  # noqa: BLE001
        inner = callback

    @functools.wraps(callback)
    async def on_message(message: Any) -> Any:
        settings = _settings[0]
        if settings is None or _contrib_active("aio_pika"):
            result = inner(message)
            return await result if inspect.isawaitable(result) else result
        try:
            call = _ProcessCall(settings, _aio_delivery(message), queue=queue, anonymous=anonymous,
                                temporary=temporary)
        except Exception as e:  # noqa: BLE001
            warn_contained(_log, "rabbitmq:aio-process", e, "[OtelHelper] A RabbitMQ process span was not started "
                           "(%s).", type(e).__name__)
            result = inner(message)
            return await result if inspect.isawaitable(result) else result
        return await _run_async(call, lambda: inner(message))

    on_message._staffops_rabbitmq = True  # type: ignore[attr-defined]
    return on_message


def _wrap_aio_consume(original: Callable) -> Callable:
    @functools.wraps(original)
    async def consume(self: Any, *args: Any, **kwargs: Any) -> Any:
        if _settings[0] is None:
            return await original(self, *args, **kwargs)
        name = getattr(self, "name", "")
        name = name if isinstance(name, str) else ""
        anonymous = name == "" or name.startswith(_SERVER_NAMED)
        temporary = bool(getattr(self, "exclusive", False) or getattr(self, "auto_delete", False))
        callback = _arg(args, kwargs, 0, "callback")
        iterator_cls = _clients.get("aio_pika_iterator")
        owner = getattr(callback, "__self__", None)
        from_iterator = isinstance(iterator_cls, type) and isinstance(owner, iterator_cls)
        if callable(callback) and not from_iterator and not getattr(callback, "_staffops_rabbitmq", False):
            args, kwargs = _replace(args, kwargs, 0, "callback", _aio_callback(callback, name, anonymous, temporary))
        tag = await original(self, *args, **kwargs)
        try:
            channel = await self.channel.get_underlay_channel()
            if isinstance(tag, str) and tag:
                _remember(_tags, channel, tag, (name, anonymous, temporary))
        except Exception:  # noqa: BLE001 - a closed channel: the queue stays unknown to process()
            pass
        return tag

    return consume


def _wrap_aio_settle(original: Callable, settlement: str) -> Callable:
    @functools.wraps(original)
    async def settle(self: Any, *args: Any, **kwargs: Any) -> Any:
        if _settings[0] is not None:
            if settlement == "nack":
                multiple, requeue = _arg(args, kwargs, 0, "multiple", False), _arg(args, kwargs, 1, "requeue", True)
            else:
                multiple, requeue = False, _arg(args, kwargs, 0, "requeue", False)
            _settle(_aio_channel(self), getattr(self, "delivery_tag", None), multiple, settlement, requeue)
        return await original(self, *args, **kwargs)

    return settle


# ── instrumentation entry point ───────────────────────────────────────────

def _minor(version_text: Any) -> tuple | None:
    try:
        major, minor = str(version_text).split(".")[:2]
        return int(major), int("".join(itertools.takewhile(str.isdigit, minor)))
    except Exception:  # noqa: BLE001
        return None


def _distribution_version(name: str, module: Any) -> Any:
    try:
        from importlib.metadata import version

        return version(name)
    except Exception:  # noqa: BLE001
        return getattr(module, "__version__", None)


def _pika_targets(pika: Any) -> list:
    from pika import channel as pika_channel
    from pika.adapters import blocking_connection

    blocking, impl = blocking_connection.BlockingChannel, pika_channel.Channel
    _clients["pika_blocking_channel"] = blocking
    return [
        (blocking, "basic_publish", _wrap_blocking_publish),
        (blocking, "basic_consume", _wrap_blocking_consume),
        (impl, "basic_publish", _wrap_impl_publish),
        (impl, "basic_consume", _wrap_impl_consume),
        (impl, "basic_nack", lambda o: _wrap_impl_settle(o, "nack")),
        (impl, "basic_reject", lambda o: _wrap_impl_settle(o, "reject")),
        (impl, "queue_declare", _wrap_impl_declare),
    ]


def _aio_targets(aio_pika: Any) -> list:
    from aio_pika import exchange, message, queue

    _clients["aio_pika_iterator"] = queue.QueueIterator
    return [
        (exchange.Exchange, "publish", _wrap_aio_publish),
        (queue.Queue, "consume", _wrap_aio_consume),
        (message.IncomingMessage, "nack", lambda o: _wrap_aio_settle(o, "nack")),
        (message.IncomingMessage, "reject", lambda o: _wrap_aio_settle(o, "reject")),
    ]


#: Expected leading parameters of the patch targets (checked at patch time, as ext.mongo does).
_SIGNATURES = {
    "basic_publish": ["self", "exchange", "routing_key", "body", "properties"],
    "basic_consume": ["self", "queue", "on_message_callback"],
    "basic_nack": ["self", "delivery_tag", "multiple", "requeue"],
    "basic_reject": ["self", "delivery_tag", "requeue"],
    "queue_declare": ["self", "queue", "passive", "durable", "exclusive", "auto_delete", "arguments", "callback"],
    "publish": ["self", "message", "routing_key"],
    "consume": ["self", "callback", "no_ack"],
    "nack": ["self", "multiple", "requeue"],
    "reject": ["self", "requeue"],
}


def _resolve(targets: list, client: str) -> list:
    """Every target as (class, attribute, original, factory); LookupError names the first missing or reshaped."""
    found = []
    for cls, attribute, factory in targets:
        original = _patched.get((cls, attribute), cls.__dict__.get(attribute))
        if not callable(original):
            raise LookupError(f"{cls.__name__}.{attribute}")
        expected = _SIGNATURES[attribute]
        if list(inspect.signature(original).parameters)[:len(expected)] != expected:
            raise LookupError(f"{cls.__name__}.{attribute} signature")
        if client == "aio_pika" and not inspect.iscoroutinefunction(original):
            raise LookupError(f"{cls.__name__}.{attribute} is not a coroutine function")
        found.append((cls, attribute, original, factory))
    return found


def _instrument_client(client: str, distribution: str, supported: tuple, targets: Callable) -> bool:
    """Patch one client; False (one line, nothing patched) when it is outside ``supported`` or lacks a target."""
    module = sys.modules.get(client)
    installed = _distribution_version(distribution, module)
    version = _minor(installed)
    if version is None or not supported[0] <= version <= supported[1]:
        warn_once_per_process(
            _log, f"rabbitmq:unsupported:{client}",
            "[OtelHelper] RabbitMQ: %s %s is outside the tested versions %d.%d to %d.%d.x and is not instrumented; "
            "the application is not affected.", distribution, installed, *supported[0], *supported[1])
        return False
    try:
        resolved = _resolve(targets(module), client)
    except (ImportError, LookupError, TypeError, ValueError) as e:
        warn_once_per_process(
            _log, f"rabbitmq:missing-target:{client}",
            "[OtelHelper] RabbitMQ: %s %s lacks %s and is not instrumented; the application is not affected.",
            distribution, installed, str(e) if isinstance(e, LookupError) else type(e).__name__)
        return False
    _clients[client] = module
    for cls, attribute, original, factory in resolved:
        if (cls, attribute) in _patched:
            continue
        wrapper = factory(original)
        wrapper._staffops_original = original  # type: ignore[attr-defined]
        setattr(cls, attribute, wrapper)
        _patched[(cls, attribute)] = original
    return True


def instrument_rabbitmq(*, link_only: bool = False, tracer_provider: Any = None, meter_provider: Any = None) -> bool:
    """Trace pika and aio-pika publishes and consumer callbacks, and record the messaging metrics
    (specs/messaging-instrumentation, MQ1–MQ18), under the scope ``StaffOps.OtelHelper.RabbitMQ``.

    - Send: a PRODUCER span "publish {template}": the :func:`send_template` value, else the exchange, else, for
      the default exchange, the routing key (the target queue; ``amq.default`` for an empty, ``amq.gen-*`` or
      ``amq.rabbitmq.reply-to`` key; :func:`default_send_template`) per pika ``basic_publish``
      (``BlockingConnection``, ``SelectConnection`` and the other adapters) and aio-pika ``Exchange.publish``,
      injecting its context and the baggage into a copy of the message headers with the global propagator.
      It ends when the call returns: with a pika blocking channel in confirm mode, or an aio-pika channel with
      publisher confirms, a broker nack ends it ERROR with ``error.type=broker-nack``; a pika
      ``SelectConnection`` confirm is not mapped (design MQ-D24). Inside :func:`outbox` it is a child of the
      stored context; :func:`send_links` adds links.
    - Process: an automatic CONSUMER span around every callback registered with pika ``basic_consume`` or
      aio-pika ``Queue.consume``; :func:`process` for a ``consume()`` generator, ``basic_get``, ``Queue.get`` and
      ``queue.iterator()``.
    - Settlement: pika ``basic_nack`` / ``basic_reject`` and aio-pika ``nack()`` / ``reject()`` set the MQ13
      attributes on the delivery's active process span.
    - Metrics: ``messaging.client.operation.duration``, ``messaging.client.sent.messages``,
      ``messaging.client.consumed.messages``, ``messaging.process.duration``, recorded sampled or not, with the
      span current (exemplars); destination ``messaging.destination.template``, never the composite name.

    Warning: ``message_id`` and ``correlation_id`` are exported as ``messaging.message.id`` and
    ``messaging.message.conversation_id`` (MQ5, Q10); never put business identifiers in them.

    Call it before creating connections and consumers (patches are per class; a callback registered earlier has
    no automatic span). A second call replaces the options; nothing is patched twice. When contrib's
    ``PikaInstrumentor`` / ``AioPikaInstrumentor`` is active, that client's spans stay contrib's (one line).

    Args:
        link_only: the process spans' default: parent = the current span (or a root), a link to the creation
            context, instead of a child of it (MQ7).
        tracer_provider: the provider of the spans; default the global one, resolved at each call.
        meter_provider: the provider of the metrics; default the global one, resolved at each call.

    Returns True when at least one client is patched. A client outside its tested minor versions
    (:data:`SUPPORTED_PIKA`, :data:`SUPPORTED_AIO_PIKA`) or lacking a patch target is left alone, with one
    diagnostics line.

    Raises:
        TypeError: ``link_only`` is not a bool (contract R8).
        ImportError: neither pika nor aio-pika is installed (install the ``[rabbitmq]`` extra).
    """
    if not isinstance(link_only, bool):
        raise TypeError(f"instrument_rabbitmq(link_only=...) must be a bool, got {type(link_only).__name__}")
    available = []
    first_error: ImportError | None = None
    for client in ("pika", "aio_pika"):
        try:
            __import__(client)
            available.append(client)
        except ImportError as e:
            first_error = first_error or e
        except Exception as e:  # noqa: BLE001 - a client that fails on import: left alone, one line
            warn_once_per_process(_log, f"rabbitmq:import:{client}", "[OtelHelper] RabbitMQ: %s could not be "
                                  "imported (%s) and is not instrumented.", client, type(e).__name__)
    if not available and first_error is None:
        return False
    if not available:
        raise ImportError(_missing_hint(first_error, "rabbitmq", "RabbitMQ", library="pika", module="pika")) \
            from first_error
    patched = False
    with _lock:
        _settings[0] = _Settings(link_only, tracer_provider, meter_provider)
        if "pika" in available:
            patched = _instrument_client("pika", "pika", SUPPORTED_PIKA, _pika_targets) or patched
        if "aio_pika" in available:
            patched = _instrument_client("aio_pika", "aio-pika", SUPPORTED_AIO_PIKA, _aio_targets) or patched
        if not patched:
            _settings[0] = None
    return patched


def _uninstrument() -> None:
    """Restore the clients and forget the options and registries (tests)."""
    with _lock:
        for (cls, attribute), original in _patched.items():
            setattr(cls, attribute, original)
        _patched.clear()
        _settings[0] = None
        _default_settings[0] = None
    with _registry_lock:
        _tags.clear()
        _declared.clear()
        _active.clear()


# ── queue-depth gauge (MQ14; design MQ-D13, task MX13) ────────────────────

_GAUGE_THREAD_PREFIX = "otelhelper-rabbitmq-queue-depth"
_gauge_ids = itertools.count(1)
_gauges_lock = threading.Lock()
#: meter provider -> the registered QueueDepth objects; the entry leaves with its last gauge.
_gauges: dict = {}
#: meter provider -> its observable instrument (kept: the SDK cannot drop one, and a second instrument of the
#: same name would be a duplicate-instrument warning); its callback reads :data:`_gauges`.
_gauge_instruments: dict = {}
_pika_filter_installed: list = [False]


class _GaugeThreadFilter(logging.Filter):
    """Drops pika's own log records written on a gauge thread: the gauge's expected 404s would otherwise be pika
    WARNING lines that quote the virtual host (MQ18); the gauge writes its own line, naming the queue only."""

    def filter(self, record: logging.LogRecord) -> bool:
        return not str(getattr(record, "threadName", "")).startswith(_GAUGE_THREAD_PREFIX)


def _install_pika_filter() -> None:
    if _pika_filter_installed[0]:
        return
    _pika_filter_installed[0] = True
    gauge_filter = _GaugeThreadFilter()
    manager = logging.Logger.manager
    for name in list(manager.loggerDict):
        if name == "pika" or name.startswith("pika."):
            logging.getLogger(name).addFilter(gauge_filter)


class _Request:
    __slots__ = ("queues", "results", "failures", "event", "lock", "abandoned", "done")

    def __init__(self, queues: list) -> None:
        self.queues = queues
        self.results: dict = {}
        self.failures: dict = {}
        self.event = threading.Event()
        self.lock = threading.Lock()
        self.abandoned = False
        self.done = False


_CONNECT = object()


class QueueDepth:
    """A registered queue-depth gauge (:func:`register_queue_depth`); :meth:`unregister` stops it."""

    def __init__(self, pika: Any, parameters: Any, vhost: str, queues: list, timeout: float, provider: Any) -> None:
        self._pika = pika
        self._parameters = parameters
        self._vhost = vhost
        self._queues = list(queues)
        self._timeout = timeout
        self._provider = provider
        self._inbox: _queue_mod.Queue = _queue_mod.Queue()
        self._busy = threading.Event()
        self._closed = False
        self._kinds: dict = {}
        self._failing: set = set()
        self._state_lock = threading.Lock()
        self._connection: Any = None
        self._channel: Any = None
        self._thread = threading.Thread(target=self._run, name=f"{_GAUGE_THREAD_PREFIX}-{next(_gauge_ids)}",
                                        daemon=True)
        self._thread.start()
        self._inbox.put(_CONNECT)

    # The SDK's reader thread.
    def observe(self) -> list:
        """One collection: at most ``timeout`` seconds; the queues not read have no point (one line per change)."""
        if self._closed:
            return []
        from opentelemetry.metrics import Observation

        with self._state_lock:
            failing = set(self._failing)
        order = [q for q in self._queues if q not in failing] + [q for q in self._queues if q in failing]
        if self._busy.is_set():
            results, failures = {}, {}  # the previous read is still running: no new request piles up
        else:
            request = _Request(order)
            self._inbox.put(request)
            request.event.wait(self._timeout)
            with request.lock:
                if not request.done:
                    request.abandoned = True
                results, failures = dict(request.results), dict(request.failures)
        out = []
        for queue in self._queues:
            if queue in results:
                self._recovered(queue)
                out.append(Observation(results[queue], {K_GAUGE_QUEUE: queue, K_GAUGE_VHOST: self._vhost}))
            else:
                self._fail(queue, failures.get(queue, KIND_TIMEOUT))
        return out

    def _fail(self, queue: str, kind: str) -> None:
        with self._state_lock:
            self._failing.add(queue)
            if self._kinds.get(queue) == kind:
                return
            self._kinds[queue] = kind
        _log.warning("[OtelHelper] RabbitMQ: queue depth not read for queue %s (%s); no point until it is read "
                     "again.", queue, kind)

    def _recovered(self, queue: str) -> None:
        with self._state_lock:
            self._failing.discard(queue)
            if self._kinds.pop(queue, None) is None:
                return
        _log.info("[OtelHelper] RabbitMQ: queue depth read again for queue %s.", queue)

    # The owner thread: the only one that touches its pika connection (pika is not thread-safe).
    def _run(self) -> None:
        while True:
            request = self._inbox.get()
            if request is None:
                break
            if request is _CONNECT:
                try:
                    self._ensure_channel()
                except Exception:  # noqa: BLE001 - the first collection reports it
                    self._drop()
                continue
            self._busy.set()
            issued = False
            try:
                issued = self._serve(request)
            except Exception as e:  # noqa: BLE001
                warn_contained(_log, "rabbitmq:gauge", e, "[OtelHelper] RabbitMQ queue depth: a collection failed "
                               "(%s).", type(e).__name__)
                self._drop()
            finally:
                with request.lock:
                    late = request.abandoned
                    request.done = True
                request.event.set()
                self._busy.clear()
            if late and issued:
                self._drop()  # a read that outlived its collection: the next one starts on a new connection
        self._drop()

    def _ensure_channel(self) -> Any:
        if self._connection is None or not getattr(self._connection, "is_open", False):
            self._drop()
            self._connection = self._pika.BlockingConnection(self._parameters)
        if self._channel is None or not getattr(self._channel, "is_open", False):
            self._channel = self._connection.channel()
        return self._channel

    def _drop(self) -> None:
        connection, self._connection, self._channel = self._connection, None, None
        if connection is not None:
            try:
                if getattr(connection, "is_open", False):
                    connection.close()
            except Exception:  # noqa: BLE001 - already gone
                pass

    def _serve(self, request: _Request) -> bool:
        """Read the request's queues in order; True once a call went to the broker."""
        exceptions = self._pika.exceptions
        issued = False
        for index, queue in enumerate(request.queues):
            with request.lock:
                if request.abandoned:
                    return issued
            issued = True
            try:
                channel = self._ensure_channel()
                frame = channel.queue_declare(queue=queue, passive=True)
                count = getattr(getattr(frame, "method", None), "message_count", None)
                with request.lock:
                    if isinstance(count, int):
                        request.results[queue] = count
                    else:
                        request.failures[queue] = KIND_READ_FAILED
            except exceptions.ChannelClosedByBroker as e:
                code = getattr(e, "reply_code", None)
                kind = {404: KIND_MISSING_QUEUE, 403: KIND_ACCESS_REFUSED}.get(code, KIND_READ_FAILED)
                self._channel = None  # closed by the broker: the next queue reads on a new channel
                with request.lock:
                    request.failures[queue] = kind
            except (exceptions.AMQPConnectionError, exceptions.ConnectionClosed, OSError) as e:
                auth = type(e).__name__ in ("ProbableAuthenticationError", "ProbableAccessDeniedError",
                                            "AuthenticationError")
                kind = KIND_ACCESS_REFUSED if auth else KIND_CONNECTION_LOST
                self._drop()
                with request.lock:
                    for rest in request.queues[index:]:
                        request.failures[rest] = kind
                return issued
            except Exception:  # noqa: BLE001 - a channel error, a hostile reply: this queue only
                self._channel = None
                with request.lock:
                    request.failures[queue] = KIND_READ_FAILED
        return issued

    def unregister(self) -> None:
        """Stop the gauge: no more points from it; its thread closes its connection."""
        if self._closed:
            return
        self._closed = True
        with _gauges_lock:
            registered = _gauges.get(self._provider)
            if registered is not None and self in registered:
                registered.remove(self)
            if registered is not None and not registered:
                del _gauges[self._provider]  # the instrument stays; its callback then observes nothing
        self._inbox.put(None)


def _observe_all(provider: Any) -> Callable:
    def callback(options: Any = None) -> list:  # noqa: ARG001
        with _gauges_lock:
            registered = list(_gauges.get(provider) or ())
        out = []
        for gauge in registered:
            try:
                out.extend(gauge.observe())
            except Exception as e:  # noqa: BLE001
                warn_contained(_log, "rabbitmq:gauge-observe", e, "[OtelHelper] RabbitMQ queue depth: a collection "
                               "failed (%s).", type(e).__name__)
        return out

    return callback


def register_queue_depth(parameters: Any, queues: Iterable[str], *, timeout: float = DEFAULT_QUEUE_DEPTH_TIMEOUT,
                         meter_provider: Any = None) -> QueueDepth:
    """Register the observable gauge ``otelhelper.rabbitmq.queue.messages`` (``{message}``), one point per queue
    with ``otelhelper.rabbitmq.queue.name`` and ``otelhelper.rabbitmq.vhost.name``: the ready count a passive queue
    declare reports (the Collector receiver's ``rabbitmq.message.current{state="ready"}``; MQ14, design MQ-D13).

    ``parameters`` are pika connection parameters (``ConnectionParameters`` / ``URLParameters``) or an
    ``amqp://`` URL. The gauge opens a pika connection of its own, owned by a dedicated thread; each collection
    asks that thread for the queues (in order, the failing ones last) and waits at most ``timeout`` seconds. It
    never consumes, acknowledges, purges or declares a queue. A queue that is missing, refused, not read in time,
    or not read because the connection is down has no point in that collection, and one WARNING line per queue
    and change of failure kind names it (one INFO line when it is read again). A read still running at the
    deadline is abandoned: later collections have no point until it returns, then the thread closes its
    connection and opens a new one for the next collection. pika's own log records of that thread are dropped
    (they would quote the virtual host).

    Several gauges registered on one meter provider share one observable instrument, whose callback reads them
    one after the other: a collection can take up to the sum of their timeouts (N gauges x ``timeout``).

    Raises:
        TypeError / ValueError: invalid queues, timeout or parameters (contract R8).
        ImportError: pika is not installed (install the ``[rabbitmq]`` extra).
    """
    if isinstance(queues, str) or not isinstance(queues, Iterable):
        raise TypeError("register_queue_depth() needs a list of queue names")
    names = list(queues)
    if not names:
        raise ValueError("register_queue_depth() needs at least one queue")
    for name in names:
        if not isinstance(name, str) or not name:
            raise ValueError("register_queue_depth(): every queue name must be a non-empty str")
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not timeout > 0:
        raise ValueError(f"register_queue_depth(timeout=...) must be a positive number of seconds, got {timeout!r}")
    try:
        import pika
        from pika.adapters import blocking_connection  # noqa: F401 - pika's loggers exist for the filter
    except ImportError as e:
        raise ImportError(_missing_hint(e, "rabbitmq", "RabbitMQ", library="pika", module="pika")) from e
    if isinstance(parameters, str):
        parameters = pika.URLParameters(parameters)
    if not isinstance(parameters, pika.connection.Parameters):
        raise TypeError("register_queue_depth() needs pika connection parameters or an amqp:// URL")
    vhost = getattr(parameters, "virtual_host", None)
    vhost = vhost if isinstance(vhost, str) else "/"
    _install_pika_filter()
    provider = meter_provider if meter_provider is not None else metrics.get_meter_provider()
    gauge = QueueDepth(pika, parameters, vhost, names, float(timeout), provider)
    with _gauges_lock:
        if provider not in _gauge_instruments:
            meter = provider.get_meter(SCOPE, _scope.version() or None, _scope.SCHEMA_URL)
            _gauge_instruments[provider] = meter.create_observable_gauge(
                M_QUEUE_MESSAGES, callbacks=[_observe_all(provider)], unit="{message}",
                description="Messages ready in the queue, from a passive queue declare.")
        _gauges.setdefault(provider, []).append(gauge)
    return gauge


__all__ = [
    "DEFAULT_QUEUE_DEPTH_TIMEOUT", "QueueDepth", "SCOPE", "SUPPORTED_AIO_PIKA", "SUPPORTED_PIKA",
    "instrument_rabbitmq", "nack", "outbox", "process", "processor", "register_queue_depth", "reject",
    "send_links", "send_template", "store_context",
]
