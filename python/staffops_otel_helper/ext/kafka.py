"""Opt-in Kafka instrumentation for confluent-kafka (specs/messaging-instrumentation, task MX7).

confluent-kafka is a C extension: its instances cannot be patched, and contrib's
instrumentation emits an older key generation with a different process-span shape,
so it is not used (design MQ-D2). The helper owns the span shape instead:

- **Send.** A producer from :func:`kafka_producer` (or one wrapped by
  :func:`instrument_producer`) is a proxy whose ``produce()`` starts one PRODUCER
  span ``send {topic}``, injects its context into a copy of the message headers and
  passes its own per-message delivery callback. That callback ends the span (partition
  and offset after an acknowledgement, the failure rule otherwise), records the two send
  metrics with the span current, then calls the application's per-message callback, else
  the configuration's ``on_delivery`` (design MQ-D24: confluent-kafka's per-message
  callback replaces the global one). Reports are served only inside ``poll()`` /
  ``flush()``, so a send span stays open until the application polls.
- **Process.** ``with consumer.process(msg):`` (or :func:`process`, or the
  :func:`processor` decorator) runs the handler inside one CONSUMER span
  ``process {topic}``: a child of the creation context of the message headers and a link
  to it (design MQ-D8), with the extracted baggage current.
- **Outbox and links.** :func:`store_context`, :func:`outbox` and :func:`send_links`
  (design MQ-D9, MQ-D10), carried by ``contextvars``.

Spans, metrics and failure records use the scope ``StaffOps.OtelHelper.Kafka`` with the
schema URL of semantic conventions 1.45.0 and only v1.45 keys (design MQ-D4: the keys are
local constants; ``OTEL_SEMCONV_STABILITY_OPT_IN`` is ignored by this package).
"""

from __future__ import annotations

import contextvars
import functools
import inspect
import logging
import threading
import time
from collections.abc import Mapping
from typing import Any, Callable

from opentelemetry import baggage as otel_baggage
from opentelemetry import context as otel_context
from opentelemetry import metrics, trace
from opentelemetry.trace import Link, NonRecordingSpan, SpanContext, SpanKind, Status, StatusCode

from staffops_otel_helper import _scope
from staffops_otel_helper._diag import warn_contained, warn_once_per_process
from staffops_otel_helper._failure import emit_exception_record, error_type, exception_attributes, is_cancellation
from staffops_otel_helper._support import missing_dependency_hint as _missing_hint

_log = logging.getLogger("staffops_otel_helper.ext.kafka")
#: The record channel of this package: records exported under the package scope (_scope.RECORD_LOGGERS).
_record_log = logging.getLogger("staffops_otel_helper.failure.kafka")

SCOPE = _scope.KAFKA
#: Oldest tested confluent-kafka minor (inclusive) and first major outside the range (design MQ-D3). 2.11 is
#: the first release whose bundled librdkafka (2.11.0) runs a group consumer without JoinGroup v0, which Apache
#: Kafka 4.0 removed (librdkafka CHANGELOG 2.11.0, #5131); the CI broker is Kafka 4.4.0.
SUPPORTED = ((2, 11), 3)

# semantic conventions v1.45.0 keys (design MQ-D4: local constants, pinned by a test).
SYSTEM_NAME = "messaging.system.name"
OPERATION_NAME = "messaging.operation.name"
OPERATION_TYPE = "messaging.operation.type"
DESTINATION_NAME = "messaging.destination.name"
DESTINATION_TEMPLATE = "messaging.destination.template"
PARTITION_ID = "messaging.destination.partition.id"
CONSUMER_GROUP = "messaging.consumer.group.name"
CLIENT_ID = "messaging.client.id"
KAFKA_OFFSET = "kafka.offset"
KAFKA_TOMBSTONE = "kafka.message.tombstone"
KAFKA_KEY = "kafka.message.key"
SERVER_ADDRESS = "server.address"
SERVER_PORT = "server.port"
ERROR_TYPE = "error.type"

OPERATION_DURATION = "messaging.client.operation.duration"
SENT_MESSAGES = "messaging.client.sent.messages"
CONSUMED_MESSAGES = "messaging.client.consumed.messages"
PROCESS_DURATION = "messaging.process.duration"
#: semconv advisory buckets of the two messaging duration histograms (design MQ-D14).
BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1.0, 2.5, 5.0, 7.5, 10.0)

_SYSTEM = "kafka"
_SEND = "send"
_PROCESS = "process"
_OTHER = "_OTHER"
_DEFAULT_PORT = 9092
_MAX_KEY_CODE_POINTS = 256
#: Reasons of an outbox map without a valid trace context (design MQ-D9 item 4; parity/README.md texts).
REASON_MISSING = "missing traceparent"
REASON_MALFORMED = "malformed traceparent"
#: Shortest time between two outbox lines for one reason (requirements MQ8, owner ruling 2026-12-12).
OUTBOX_DIAG_INTERVAL_S = 300.0

#: Apache Kafka protocol error names by code (design MQ-D11 item 2), the names Go's franz-go uses (``kerr``),
#: so ``error.type`` is the same in every language. librdkafka's own names differ (``MSG_SIZE_TOO_LARGE``).
_PROTOCOL_NAMES = (
    "NONE OFFSET_OUT_OF_RANGE CORRUPT_MESSAGE UNKNOWN_TOPIC_OR_PARTITION INVALID_FETCH_SIZE LEADER_NOT_AVAILABLE "
    "NOT_LEADER_FOR_PARTITION REQUEST_TIMED_OUT BROKER_NOT_AVAILABLE REPLICA_NOT_AVAILABLE MESSAGE_TOO_LARGE "
    "STALE_CONTROLLER_EPOCH OFFSET_METADATA_TOO_LARGE NETWORK_EXCEPTION COORDINATOR_LOAD_IN_PROGRESS "
    "COORDINATOR_NOT_AVAILABLE NOT_COORDINATOR INVALID_TOPIC_EXCEPTION RECORD_LIST_TOO_LARGE NOT_ENOUGH_REPLICAS "
    "NOT_ENOUGH_REPLICAS_AFTER_APPEND INVALID_REQUIRED_ACKS ILLEGAL_GENERATION INCONSISTENT_GROUP_PROTOCOL "
    "INVALID_GROUP_ID UNKNOWN_MEMBER_ID INVALID_SESSION_TIMEOUT REBALANCE_IN_PROGRESS INVALID_COMMIT_OFFSET_SIZE "
    "TOPIC_AUTHORIZATION_FAILED GROUP_AUTHORIZATION_FAILED CLUSTER_AUTHORIZATION_FAILED INVALID_TIMESTAMP "
    "UNSUPPORTED_SASL_MECHANISM ILLEGAL_SASL_STATE UNSUPPORTED_VERSION TOPIC_ALREADY_EXISTS INVALID_PARTITIONS "
    "INVALID_REPLICATION_FACTOR INVALID_REPLICA_ASSIGNMENT INVALID_CONFIG NOT_CONTROLLER INVALID_REQUEST "
    "UNSUPPORTED_FOR_MESSAGE_FORMAT POLICY_VIOLATION OUT_OF_ORDER_SEQUENCE_NUMBER DUPLICATE_SEQUENCE_NUMBER "
    "INVALID_PRODUCER_EPOCH INVALID_TXN_STATE INVALID_PRODUCER_ID_MAPPING INVALID_TRANSACTION_TIMEOUT "
    "CONCURRENT_TRANSACTIONS TRANSACTION_COORDINATOR_FENCED TRANSACTIONAL_ID_AUTHORIZATION_FAILED SECURITY_DISABLED "
    "OPERATION_NOT_ATTEMPTED KAFKA_STORAGE_ERROR LOG_DIR_NOT_FOUND SASL_AUTHENTICATION_FAILED UNKNOWN_PRODUCER_ID "
    "REASSIGNMENT_IN_PROGRESS DELEGATION_TOKEN_AUTH_DISABLED DELEGATION_TOKEN_NOT_FOUND "
    "DELEGATION_TOKEN_OWNER_MISMATCH DELEGATION_TOKEN_REQUEST_NOT_ALLOWED DELEGATION_TOKEN_AUTHORIZATION_FAILED "
    "DELEGATION_TOKEN_EXPIRED INVALID_PRINCIPAL_TYPE NON_EMPTY_GROUP GROUP_ID_NOT_FOUND FETCH_SESSION_ID_NOT_FOUND "
    "INVALID_FETCH_SESSION_EPOCH LISTENER_NOT_FOUND TOPIC_DELETION_DISABLED FENCED_LEADER_EPOCH "
    "UNKNOWN_LEADER_EPOCH UNSUPPORTED_COMPRESSION_TYPE STALE_BROKER_EPOCH OFFSET_NOT_AVAILABLE MEMBER_ID_REQUIRED "
    "PREFERRED_LEADER_NOT_AVAILABLE GROUP_MAX_SIZE_REACHED FENCED_INSTANCE_ID ELIGIBLE_LEADERS_NOT_AVAILABLE "
    "ELECTION_NOT_NEEDED NO_REASSIGNMENT_IN_PROGRESS GROUP_SUBSCRIBED_TO_TOPIC INVALID_RECORD "
    "UNSTABLE_OFFSET_COMMIT THROTTLING_QUOTA_EXCEEDED PRODUCER_FENCED RESOURCE_NOT_FOUND DUPLICATE_RESOURCE "
    "UNACCEPTABLE_CREDENTIAL INCONSISTENT_VOTER_SET INVALID_UPDATE_VERSION FEATURE_UPDATE_FAILED "
    "PRINCIPAL_DESERIALIZATION_FAILURE SNAPSHOT_NOT_FOUND POSITION_OUT_OF_RANGE UNKNOWN_TOPIC_ID "
    "DUPLICATE_BROKER_REGISTRATION BROKER_ID_NOT_REGISTERED INCONSISTENT_TOPIC_ID INCONSISTENT_CLUSTER_ID "
    "TRANSACTIONAL_ID_NOT_FOUND FETCH_SESSION_TOPIC_ID_ERROR INELIGIBLE_REPLICA NEW_LEADER_ELECTED "
    "OFFSET_MOVED_TO_TIERED_STORAGE FENCED_MEMBER_EPOCH UNRELEASED_INSTANCE_ID UNSUPPORTED_ASSIGNOR "
    "STALE_MEMBER_EPOCH MISMATCHED_ENDPOINT_TYPE UNSUPPORTED_ENDPOINT_TYPE UNKNOWN_CONTROLLER_ID "
    "UNKNOWN_SUBSCRIPTION_ID TELEMETRY_TOO_LARGE INVALID_REGISTRATION TRANSACTION_ABORTABLE INVALID_RECORD_STATE "
    "SHARE_SESSION_NOT_FOUND INVALID_SHARE_SESSION_EPOCH FENCED_STATE_EPOCH INVALID_VOTER_KEY DUPLICATE_VOTER "
    "VOTER_NOT_FOUND INVALID_REGULAR_EXPRESSION REBOOTSTRAP_REQUIRED STREAMS_INVALID_TOPOLOGY "
    "STREAMS_INVALID_TOPOLOGY_EPOCH STREAMS_TOPOLOGY_FENCED SHARE_SESSION_LIMIT_REACHED GROUP_DELETION_FAILED "
    "STREAMS_TOPOLOGY_DESCRIPTION_UPDATE_FAILED CONTROLLER_ID_NOT_REGISTERED"
).split()
_UNKNOWN_SERVER_ERROR = "UNKNOWN_SERVER_ERROR"  # protocol code -1 (librdkafka RD_KAFKA_RESP_ERR_UNKNOWN)
_QUEUE_FULL = "_QUEUE_FULL"  # librdkafka RD_KAFKA_RESP_ERR__QUEUE_FULL, raised as BufferError

#: The positional parameters of ``produce()``: confluent-kafka's ``Producer`` (Producer.c ``kws``) and
#: ``SerializingProducer`` (key before value).
_PRODUCE_ORDER = ("topic", "value", "key", "partition", "callback", "on_delivery", "timestamp", "headers")
_SERIALIZING_ORDER = ("topic", "key", "value", "partition", "on_delivery", "timestamp", "headers")
_CONTRIB_MODULE = "opentelemetry.instrumentation.confluent_kafka"

#: The outbox scope of the sends made inside :func:`outbox` (MQ8).
_OUTBOX: contextvars.ContextVar = contextvars.ContextVar("staffops_otel_helper_kafka_outbox", default=None)
#: The extra links of the sends made inside :func:`send_links` (MQ9).
_SEND_LINKS: contextvars.ContextVar = contextvars.ContextVar("staffops_otel_helper_kafka_send_links", default=())
#: The message a running process span belongs to: a nested process call for it reuses the span (MQ17).
_PROCESSING: contextvars.ContextVar = contextvars.ContextVar("staffops_otel_helper_kafka_processing", default=None)

_outbox_lock = threading.Lock()
_outbox_reasons: dict = {}  # reason -> [count since the last line, time of the last line or None]
_clock: list = [time.monotonic]  # the outbox lines' clock (a list so tests can replace it)


# ── pure helpers ──────────────────────────────────────────────────────────

def parse_bootstrap(servers: Any) -> tuple[str | None, int | None]:
    """``(server.address, server.port)`` of the first entry of ``bootstrap.servers`` (design MQ-D6).

    librdkafka accepts ``[proto://]host[:port]``; anything up to a last ``@`` is dropped (MQ18: user
    information never becomes ``server.address``); an IPv6 address is in brackets; no port means 9092.
    """
    if not isinstance(servers, str):
        return None, None
    entry = servers.split(",", 1)[0].strip()
    if "://" in entry:
        entry = entry.split("://", 1)[1]
    entry = entry.rsplit("@", 1)[-1].strip().rstrip("/")
    if not entry:
        return None, None
    if entry.startswith("["):
        end = entry.find("]")
        if end <= 1:
            return None, None
        host, rest = entry[1:end], entry[end + 1:]
        if not rest:
            return host, _DEFAULT_PORT
        port = _port(rest[1:]) if rest.startswith(":") else None
        return (host, port) if port is not None else (None, None)
    if entry.count(":") > 1:
        return entry, _DEFAULT_PORT  # an IPv6 literal without brackets
    if ":" not in entry:
        return entry, _DEFAULT_PORT
    host, _, text = entry.partition(":")
    port = _port(text)
    return (host, port) if host and port is not None else (None, None)


def _port(text: str) -> int | None:
    if not text.isascii() or not text.isdigit():
        return None
    value = int(text)
    return value if 1 <= value <= 65535 else None


def message_key(key: Any) -> str | None:
    """``kafka.message.key`` of a key (MQ15): its first 256 code points when it is a ``str`` or valid UTF-8
    bytes; ``None`` for a null key, a non-UTF-8 one or any other type."""
    if isinstance(key, (bytes, bytearray, memoryview)):
        try:
            key = bytes(key).decode("utf-8")
        except UnicodeDecodeError:
            return None
    if not isinstance(key, str):
        return None
    try:
        key.encode("utf-8")  # a lone surrogate is not valid UTF-8
    except UnicodeEncodeError:
        return None
    return key[:_MAX_KEY_CODE_POINTS]


def _code(error: Any) -> Any:
    try:
        return error.code()
    except Exception:  # noqa: BLE001 - not a KafkaError
        return None


def kafka_error_type(error: Any) -> str:
    """``error.type`` of a ``KafkaError`` (design MQ-D11): the Apache Kafka protocol name of a broker code,
    librdkafka's name (``_MSG_TIMED_OUT``) of a local (negative) code, else ``_OTHER``."""
    code = _code(error)
    if not isinstance(code, int) or isinstance(code, bool):
        return _OTHER
    if 0 < code < len(_PROTOCOL_NAMES):
        return _PROTOCOL_NAMES[code]
    if code == -1:
        return _UNKNOWN_SERVER_ERROR
    if code < -1:
        try:
            name = error.name()
        except Exception:  # noqa: BLE001
            name = None
        if isinstance(name, str) and name.startswith("_"):
            return name
    return _OTHER


def send_error_type(exc: BaseException) -> str:
    """``error.type`` of an exception ``produce()`` raised: a ``KafkaException`` carries its ``KafkaError`` as
    its first argument (mapped by :func:`kafka_error_type`); ``BufferError`` is how confluent-kafka raises
    librdkafka's ``_QUEUE_FULL`` (Producer.c), so it gets that name; anything else has its D15 type."""
    if isinstance(exc, BufferError):
        return _QUEUE_FULL
    args = getattr(exc, "args", ())
    first = args[0] if isinstance(args, tuple) and args else None
    if first is not None and callable(getattr(first, "code", None)) and callable(getattr(first, "name", None)):
        return kafka_error_type(first)
    return error_type(exc)


def _span_name(operation: str, destination: str | None) -> str:
    return f"{operation} {destination}" if destination else operation


def _valid_links(links: Any) -> tuple:
    """The valid ones of ``links`` (``Link`` or ``SpanContext`` items) as ``Link`` objects; MQ9 drops the rest."""
    out = []
    for item in links or ():
        context = item.context if isinstance(item, Link) else item
        if isinstance(context, SpanContext) and context.is_valid:
            out.append(item if isinstance(item, Link) else Link(context))
    return tuple(out)


def _replace_baggage(context: Any, entries: Mapping) -> Any:
    """``context`` with its baggage replaced by ``entries`` (the Go helper's ``ContextWithBaggage``)."""
    context = otel_baggage.clear(context)
    for name, value in entries.items():
        context = otel_baggage.set_baggage(name, value, context)
    return context


def _text(value: Any) -> str | None:
    if isinstance(value, str):
        return value
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).decode("utf-8", "replace")
    return None


class _HeaderGetter:
    """Reads confluent-kafka headers (a list of ``(key, value)`` tuples or a dict) for the propagator:
    for a repeated key the **last** value wins (design MQ-D7); string and byte values."""

    def get(self, carrier: Any, key: str) -> list[str] | None:
        found = None
        for name, value in _pairs(carrier):
            if name == key:
                found = value
        text = _text(found)
        return [text] if text is not None else None

    def keys(self, carrier: Any) -> list[str]:
        seen: list[str] = []
        for name, _ in _pairs(carrier):
            if isinstance(name, str) and name not in seen:
                seen.append(name)
        return seen


_GETTER = _HeaderGetter()


def _pairs(headers: Any) -> list:
    """The ``(key, value)`` pairs of confluent-kafka headers, in order; anything malformed is skipped."""
    if headers is None:
        return []
    if isinstance(headers, Mapping):
        return list(headers.items())
    out = []
    try:
        for item in headers:
            if isinstance(item, tuple) and len(item) == 2:
                out.append(item)
    except TypeError:
        return []
    return out


def _malformed_headers(headers: Any) -> bool:
    """True when confluent-kafka would reject ``headers``: neither None, a mapping, nor an iterable of
    ``(key, value)`` pairs. The send then goes through untraced, and the client raises as without the helper."""
    if headers is None or isinstance(headers, Mapping):
        return False
    if isinstance(headers, (str, bytes, bytearray)):
        return True
    try:
        return any(not (isinstance(item, tuple) and len(item) == 2) for item in headers)
    except TypeError:
        return True


def inject_headers(context: Any, headers: Any) -> Any:
    """The headers to send: the caller's pairs (never mutated) without the keys the global propagator owns,
    then the injected ones (MQ6, design MQ-D7). Unchanged when the propagator injects nothing."""
    from opentelemetry.propagate import get_global_textmap

    propagator = get_global_textmap()
    carrier: dict = {}
    propagator.inject(carrier, context=context)
    if not carrier:
        return headers
    try:
        owned = set(propagator.fields) | set(carrier)
    except Exception:  # noqa: BLE001 - a propagator without fields
        owned = set(carrier)
    kept = [(name, value) for name, value in _pairs(headers) if name not in owned]
    return kept + [(name, carrier[name]) for name in sorted(carrier)]


# ── settings ──────────────────────────────────────────────────────────────

class _Settings:
    """What an entry point configured; providers resolved per call (a later setup is followed)."""

    def __init__(self, record_message_key: bool, link_only: bool, destination_template: Any,
                 tracer_provider: Any, meter_provider: Any) -> None:
        if not isinstance(record_message_key, bool):
            raise TypeError(f"record_message_key must be a bool, got {type(record_message_key).__name__}")
        if not isinstance(link_only, bool):
            raise TypeError(f"link_only must be a bool, got {type(link_only).__name__}")
        if destination_template is not None and not callable(destination_template):
            raise TypeError("destination_template must be a callable (topic -> template) or None, "
                            f"got {type(destination_template).__name__}")
        self.record_message_key = record_message_key
        self.link_only = link_only
        self.template = destination_template
        if destination_template is not None:
            _unbound[0] = True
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

    def instruments(self) -> dict:
        provider = self._meter_provider if self._meter_provider is not None else metrics.get_meter_provider()
        owner, instruments = self._instruments
        if owner is not provider:
            meter = provider.get_meter(SCOPE, _scope.version() or None, _scope.SCHEMA_URL)
            instruments = {
                OPERATION_DURATION: meter.create_histogram(
                    OPERATION_DURATION, unit="s", description="Duration of messaging operation initiated by a "
                    "producer or consumer client.", explicit_bucket_boundaries_advisory=list(BUCKETS)),
                SENT_MESSAGES: meter.create_counter(
                    SENT_MESSAGES, unit="{message}", description="Number of messages producer attempted to send "
                    "to the broker."),
                CONSUMED_MESSAGES: meter.create_counter(
                    CONSUMED_MESSAGES, unit="{message}", description="Number of messages that were delivered to "
                    "the application."),
                PROCESS_DURATION: meter.create_histogram(
                    PROCESS_DURATION, unit="s", description="Duration of processing operation.",
                    explicit_bucket_boundaries_advisory=list(BUCKETS)),
            }
            self._instruments = (provider, instruments)
        return instruments

    def destination(self, topic: str | None) -> tuple[str | None, bool]:
        """``(destination in names and metrics, is a template)``: the application's template, else the topic."""
        if self.template is None or not topic:
            return topic, False
        try:
            value = self.template(topic)
        except Exception as e:  # noqa: BLE001 - the application's function must not fail the send
            warn_contained(_log, "kafka:destination-template", e,
                           "[OtelHelper] A Kafka destination template function failed (%s); the topic is used.",
                           type(e).__name__)
            return topic, False
        return (value, True) if isinstance(value, str) and value else (topic, False)


class _Binding:
    """What the telemetry takes from a client's configuration: address, client id, group (MQ4, MQ-D6)."""

    __slots__ = ("address", "port", "client_id", "group", "no_ack")

    def __init__(self, conf: Mapping | None) -> None:
        conf = conf or {}
        servers = conf.get("bootstrap.servers", conf.get("metadata.broker.list"))
        self.address, self.port = parse_bootstrap(servers)
        client_id = conf.get("client.id")
        self.client_id = client_id if isinstance(client_id, str) and client_id else None
        group = conf.get("group.id")
        self.group = group if isinstance(group, str) and group else None
        # acks=0 (MX15 run mx15a): librdkafka can report an offset the broker never confirmed, so none is recorded,
        # as in Go (MQ-D11, MX14 M1). ``acks`` and its alias ``request.required.acks``; int or string.
        acks = conf.get("acks", conf.get("request.required.acks"))
        self.no_ack = str(acks).strip() == "0" if acks is not None and not isinstance(acks, bool) else False

    def server(self) -> dict:
        if self.address is None:
            return {}
        return {SERVER_ADDRESS: self.address, SERVER_PORT: self.port}


def _record_attributes(settings: _Settings, binding: _Binding, value: Any, key: Any) -> dict:
    """The attributes a send and a process span share: server, client id, tombstone, key option."""
    out = binding.server()
    if binding.client_id is not None:
        out[CLIENT_ID] = binding.client_id
    if value is None:
        out[KAFKA_TOMBSTONE] = True
    if settings.record_message_key:
        text = message_key(key)
        if text is not None:
            out[KAFKA_KEY] = text
    return out


def _destination_attribute(destination: str | None, is_template: bool) -> dict:
    if not destination:
        return {}
    return {DESTINATION_TEMPLATE if is_template else DESTINATION_NAME: destination}


def _current(span: Any) -> Any:
    return trace.use_span(span, end_on_exit=False, record_exception=False, set_status_on_exception=False)


# ── outbox and send links ─────────────────────────────────────────────────

def store_context() -> dict:
    """The current context as a string map (``traceparent``, and ``tracestate`` / ``baggage`` when not empty)
    written by the global propagator, for storage with an outbox row (MQ8, design MQ-D9)."""
    from opentelemetry.propagate import get_global_textmap

    carrier: dict = {}
    get_global_textmap().inject(carrier)
    return carrier


class _OutboxScope:
    __slots__ = ("stored", "entries", "relay")

    def __init__(self, stored: SpanContext | None, entries: Mapping, relay: SpanContext) -> None:
        self.stored, self.entries, self.relay = stored, entries, relay


def _note_invalid_outbox(reason: str) -> None:
    """Count one outbox scope with an invalid stored map; write a line when one is due (requirements MQ8 owner
    ruling of 2026-12-12): the first occurrence at once, then at most one per reason every five minutes with the
    count since the last line. The map's values are never printed."""
    with _outbox_lock:
        state = _outbox_reasons.setdefault(reason, [0, None])
        state[0] += 1
        now = _clock[0]()
        if state[1] is not None and now - state[1] < OUTBOX_DIAG_INTERVAL_S:
            return
        count, state[0], state[1] = state[0], 0, now
    _log.warning("[OtelHelper] A Kafka outbox scope's stored map holds no valid trace context (%s, %d since the "
                 "last line); its sends are children of the current context.", reason, count)


def _reset_outbox_diagnostics() -> None:
    """Forget the outbox counters (tests)."""
    with _outbox_lock:
        _outbox_reasons.clear()


def _invalid_reason(propagator: Any, stored: Mapping) -> str | None:
    """Why ``stored`` gave no trace context, or None when the propagator reads no ``traceparent``."""
    try:
        reads = "traceparent" in set(propagator.fields)
    except Exception:  # noqa: BLE001
        reads = False
    if not reads:
        return None
    value = stored.get("traceparent")
    return REASON_MISSING if not isinstance(value, str) or not value.strip() else REASON_MALFORMED


class outbox:  # noqa: N801 - used as ``with outbox(stored):``, like contextlib's managers
    """Send under a stored context (MQ8, design MQ-D9): ``with outbox(stored): producer.produce(...)``.

    Every send of an instrumented producer inside the scope is a child of the stored context (a map from
    :func:`store_context`), links to the span current when the scope is entered (the relay's span, when valid),
    injects its own context and the stored baggage. When the map holds no valid trace context, the sends are
    children of the current context and keep the relay link, and one diagnostics line names the reason
    (``missing traceparent`` / ``malformed traceparent``): the first time at once, then at most once per five
    minutes with the count since the last line; the map's values are never printed.

    Raises:
        TypeError: ``stored`` is not a mapping (contract R8).
    """

    def __init__(self, stored: Mapping) -> None:
        if not isinstance(stored, Mapping):
            raise TypeError(f"outbox() needs a mapping from store_context(), got {type(stored).__name__}")
        self._stored = {k: v for k, v in stored.items() if isinstance(k, str) and isinstance(v, str)}
        self._token: Any = None

    def __enter__(self) -> outbox:
        from opentelemetry.propagate import get_global_textmap

        if self._token is not None:
            raise RuntimeError("an outbox() scope is already entered; create one per with block")
        propagator = get_global_textmap()
        extracted = propagator.extract(self._stored, context=otel_context.Context())
        stored = trace.get_current_span(extracted).get_span_context()
        relay = trace.get_current_span().get_span_context()
        if not stored.is_valid:
            reason = _invalid_reason(propagator, self._stored)
            if reason is not None:
                _note_invalid_outbox(reason)
            stored = None
        self._token = _OUTBOX.set(_OutboxScope(stored, dict(otel_baggage.get_all(extracted)), relay))
        return self

    def __exit__(self, *exc: Any) -> None:
        token, self._token = self._token, None
        _OUTBOX.reset(token)


class send_links:  # noqa: N801
    """Add links to every send span made inside the scope (MQ9, design MQ-D10): ``with send_links(a, b):``.

    Items are ``opentelemetry.trace.Link`` or ``SpanContext`` objects; invalid span contexts are dropped. The
    links are added at span start, after the outbox relay link; nested scopes add up.
    """

    def __init__(self, *links: Any) -> None:
        self._links = _valid_links(links)
        self._token: Any = None

    def __enter__(self) -> send_links:
        if self._token is not None:
            raise RuntimeError("a send_links() scope is already entered; create one per with block")
        self._token = _SEND_LINKS.set(tuple(_SEND_LINKS.get()) + self._links)
        return self

    def __exit__(self, *exc: Any) -> None:
        token, self._token = self._token, None
        _SEND_LINKS.reset(token)


# ── send ──────────────────────────────────────────────────────────────────

class _Send:
    """One open send span, ended once (by the delivery report, or when ``produce()`` raised)."""

    __slots__ = ("settings", "binding", "span", "start_ns", "destination", "is_template", "lock", "ended")

    def __init__(self, settings: _Settings, binding: _Binding, span: Any, start_ns: int, destination: str | None,
                 is_template: bool) -> None:
        self.settings, self.binding, self.span, self.start_ns = settings, binding, span, start_ns
        self.destination, self.is_template = destination, is_template
        self.lock = threading.Lock()
        self.ended = False

    def end(self, error: Any = None, exc: BaseException | None = None, message: Any = None) -> None:
        """End the span with the outcome (a ``KafkaError`` of a report, or an exception ``produce()`` raised),
        and record the two send metrics with the span current (MQ10, MQ11). Never raises."""
        with self.lock:
            if self.ended:
                return
            self.ended = True
        try:
            failure: dict = {}
            if error is not None:
                failure = {ERROR_TYPE: kafka_error_type(error)}
            elif exc is not None and not is_cancellation(exc):
                failure = {ERROR_TYPE: send_error_type(exc)}
            elif exc is None and message is not None:
                self._acknowledged(message)
            if failure:
                self.span.set_attributes(failure)
                self.span.set_status(Status(StatusCode.ERROR))
            common = {SYSTEM_NAME: _SYSTEM, OPERATION_NAME: _SEND}
            common.update(_destination_attribute(self.destination, self.is_template))
            common.update(self.binding.server())
            common.update(failure)
            end_ns = time.time_ns()
            try:
                instruments = self.settings.instruments()
                with _current(self.span):
                    instruments[OPERATION_DURATION].record(max(0, end_ns - self.start_ns) / 1e9,
                                                           {**common, OPERATION_TYPE: _SEND})
                    instruments[SENT_MESSAGES].add(1, common)
            except Exception as e:  # noqa: BLE001 - the span still ends
                warn_contained(_log, "kafka:send-metrics", e, "[OtelHelper] A Kafka send point was not recorded (%s).",
                               type(e).__name__)
            self.span.end(end_time=end_ns)
        except Exception as e:  # noqa: BLE001
            warn_contained(_log, "kafka:send-end", e, "[OtelHelper] A Kafka send span or point was not completed (%s).",
                           type(e).__name__)

    def _acknowledged(self, message: Any) -> None:
        try:
            partition, offset = message.partition(), message.offset()
        except Exception:  # noqa: BLE001 - not a confluent-kafka Message
            return
        if isinstance(partition, int) and not isinstance(partition, bool) and partition >= 0:
            self.span.set_attribute(PARTITION_ID, str(partition))
        if (isinstance(offset, int) and not isinstance(offset, bool) and offset >= 0
                and not self.binding.no_ack):
            self.span.set_attribute(KAFKA_OFFSET, offset)


def _bind_produce(order: tuple, args: tuple, kwargs: dict) -> dict | None:
    """The keyword form of a ``produce()`` call, or None when it cannot be read (passed through untraced)."""
    if len(args) > len(order):
        return None
    bound = dict(zip(order, args))
    for name, value in kwargs.items():
        if name in bound or name not in order:
            return None
        bound[name] = value
    return bound if isinstance(bound.get("topic"), str) else None


class KafkaProducer:
    """A confluent-kafka producer whose ``produce()`` makes one send span per message (design MQ-D2, MQ-D24).

    Every other attribute and method is the wrapped producer's (``poll``, ``flush``, ``len()``, transactions);
    the producer itself is :attr:`wrapped`. The proxy is not an instance of ``confluent_kafka.Producer``: an
    ``isinstance`` check on it fails. The send span ends when the delivery report is served by ``poll()`` or
    ``flush()``; then the application's per-message callback, else the configuration's ``on_delivery``, runs.
    ``produce_batch()`` is forwarded untraced (one diagnostics line).

    ``delivery.report.only.error=True``: on a producer built by :func:`kafka_producer` the helper emulates it
    (the client reports every message; the application's callback runs for failures only), so spans and metrics
    are complete. On a producer given to :func:`instrument_producer` the client reports no success, so the span
    ends when ``produce()`` returns, and a later failed report reaches the application's callback but neither
    marks the span nor counts as a failure: ``messaging.client.sent.messages`` records it as a success.
    """

    def __init__(self, producer: Any, conf: Mapping, settings: _Settings, emulate_only_errors: bool = False) -> None:
        self._staffops_producer = producer
        self._staffops_settings = settings
        self._staffops_binding = _Binding(conf)
        default = conf.get("on_delivery")
        self._staffops_default_callback = default if callable(default) else None
        # The C client then calls a delivery callback only for failures (Producer.c dr_msg_cb); kafka_producer()
        # removes the key from the client's configuration and emulates it here instead.
        self._staffops_emulate = emulate_only_errors
        self._staffops_only_errors = conf.get("delivery.report.only.error") is True and not emulate_only_errors
        serializing = _serializing_type()
        self._staffops_order = _SERIALIZING_ORDER if serializing is not None and isinstance(producer, serializing) \
            else _PRODUCE_ORDER

    @property
    def wrapped(self) -> Any:
        """The confluent-kafka producer."""
        return self._staffops_producer

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_staffops"):  # never forwards its own state (copy, pickle: no recursion)
            raise AttributeError(name)
        return getattr(self._staffops_producer, name)

    def __len__(self) -> int:
        return len(self._staffops_producer)

    def __enter__(self) -> KafkaProducer:
        enter = getattr(self._staffops_producer, "__enter__", None)
        if enter is not None:
            enter()
        return self

    def __exit__(self, *exc: Any) -> Any:
        leave = getattr(self._staffops_producer, "__exit__", None)
        return leave(*exc) if leave is not None else None

    def produce(self, *args: Any, **kwargs: Any) -> Any:
        """``Producer.produce()`` with a send span (MQ2-MQ4), header propagation (MQ6), the outbox and send-links
        scopes (MQ8, MQ9) and the send metrics (MQ10).

        A call whose arguments the helper cannot read (too many, unknown or repeated names, a topic that is not a
        ``str``, malformed headers) is passed through untraced, and the client raises its own error. A readable
        call that the client then rejects (``TypeError``, ``ValueError``, ``KafkaException``, ``BufferError``)
        is a failed send: its span ends ERROR and ``messaging.client.sent.messages`` counts it with ``error.type``.
        """
        bound = _bind_produce(self._staffops_order, args, kwargs)
        if bound is None:
            return self._staffops_producer.produce(*args, **kwargs)
        send = self._start(bound)
        if send is None and not self._staffops_emulate:
            return self._staffops_producer.produce(*args, **kwargs)
        callback = bound.pop("callback", None)
        on_delivery = bound.pop("on_delivery", None)
        application = callback if callback is not None else on_delivery
        if application is None:
            application = self._staffops_default_callback
        failures_only = self._staffops_emulate

        def delivered(error: Any, message: Any) -> Any:
            if send is not None:
                send.end(error=error, message=message)
            if application is not None and (error is not None or not failures_only):
                return application(error, message)
            return None

        bound["on_delivery"] = delivered
        try:
            result = self._staffops_producer.produce(**bound)
        except BaseException as exc:
            if send is not None:
                send.end(exc=exc)
            raise
        if self._staffops_only_errors and send is not None:
            send.end()  # no report for a success will come: the span ends at enqueue (design MQ-D24 correction)
        return result

    def produce_batch(self, *args: Any, **kwargs: Any) -> Any:
        """``Producer.produce_batch()``, forwarded **untraced**: no send span, no propagation, no metrics (one
        diagnostics line per process). Batch sends are out of scope (specs/messaging-instrumentation)."""
        warn_once_per_process(_log, "kafka:produce-batch",
                              "[OtelHelper] Kafka produce_batch() is not traced: its messages get no send span, no "
                              "trace headers and no metrics; use produce() for traced sends.")
        return self._staffops_producer.produce_batch(*args, **kwargs)

    def _start(self, bound: dict) -> _Send | None:
        """Start the send span and inject its context into a copy of the headers; None after a helper failure
        or for headers the client would reject (the call then goes through untraced)."""
        if _malformed_headers(bound.get("headers")):
            return None
        try:
            settings, binding = self._staffops_settings, self._staffops_binding
            topic = bound["topic"]
            destination, is_template = settings.destination(topic)
            current = otel_context.get_current()
            parent = current
            links: list = []
            scope = _OUTBOX.get()
            if scope is not None:
                if scope.stored is not None:
                    parent = _replace_baggage(trace.set_span_in_context(NonRecordingSpan(scope.stored), current),
                                              scope.entries)
                if scope.relay.is_valid:
                    links.append(Link(scope.relay))
            links.extend(_SEND_LINKS.get())
            attributes = {SYSTEM_NAME: _SYSTEM, OPERATION_NAME: _SEND, OPERATION_TYPE: _SEND, DESTINATION_NAME: topic}
            if is_template:
                attributes[DESTINATION_TEMPLATE] = destination
            attributes.update(_record_attributes(settings, binding, bound.get("value"), bound.get("key")))
            start_ns = time.time_ns()
            span = settings.tracer().start_span(_span_name(_SEND, destination), context=parent, kind=SpanKind.PRODUCER,
                                                attributes=attributes, links=links, start_time=start_ns)
            bound["headers"] = inject_headers(trace.set_span_in_context(span, parent), bound.get("headers"))
            return _Send(settings, binding, span, start_ns, destination, is_template)
        except Exception as e:  # noqa: BLE001 - the send runs untraced
            warn_contained(_log, "kafka:send-start", e, "[OtelHelper] A Kafka send is not traced (%s).",
                           type(e).__name__)
            return None


# ── process ───────────────────────────────────────────────────────────────

def _call(message: Any, name: str) -> Any:
    try:
        return getattr(message, name)()
    except Exception:  # noqa: BLE001 - not a confluent-kafka Message
        return None


class _Process:
    """The process span of one message, as a context manager (MQ2, MQ6, MQ7, MQ10-MQ12)."""

    def __init__(self, message: Any, settings: _Settings, binding: _Binding, link_only: bool, links: tuple) -> None:
        self._message, self._settings, self._binding = message, settings, binding
        self._link_only, self._links = link_only, links
        self._span: Any = None
        self._token: Any = None
        self._marker: Any = None
        self._start_ns = 0
        self._base: dict = {}
        self._topic: str | None = None

    def __enter__(self) -> Any:
        if _PROCESSING.get() is self._message:  # inside a process span for the same message: reuse it (MQ17)
            return trace.get_current_span()
        try:
            self._start()
        except Exception as e:  # noqa: BLE001 - the handler runs untraced
            warn_contained(_log, "kafka:process-start", e, "[OtelHelper] A Kafka message is processed untraced (%s).",
                           type(e).__name__)
            self._span = None
        if self._span is None:
            return trace.get_current_span()
        return self._span

    def _start(self) -> None:
        from opentelemetry.propagate import get_global_textmap

        message, settings, binding = self._message, self._settings, self._binding
        topic = _call(message, "topic")
        self._topic = topic if isinstance(topic, str) and topic else None
        extracted = get_global_textmap().extract(_call(message, "headers"), context=otel_context.Context(),
                                                 getter=_GETTER)
        creation = trace.get_current_span(extracted).get_span_context()
        base = otel_context.get_current()
        entries = otel_baggage.get_all(extracted)
        if entries:
            base = _replace_baggage(base, entries)
        ambient = trace.get_current_span(base).get_span_context()
        parent = base
        links: list = []
        if creation.is_valid:
            links.append(Link(creation))
            if not self._link_only:
                parent = trace.set_span_in_context(NonRecordingSpan(creation), base)
                if ambient.is_valid and (ambient.trace_id, ambient.span_id) != (creation.trace_id, creation.span_id):
                    links.append(Link(ambient))
        links.extend(self._links)
        destination, is_template = settings.destination(self._topic)
        attributes = {SYSTEM_NAME: _SYSTEM, OPERATION_NAME: _PROCESS, OPERATION_TYPE: _PROCESS}
        if self._topic:
            attributes[DESTINATION_NAME] = self._topic
        if is_template:
            attributes[DESTINATION_TEMPLATE] = destination
        if binding.group is not None:
            attributes[CONSUMER_GROUP] = binding.group
        partition, offset = _call(message, "partition"), _call(message, "offset")
        if isinstance(partition, int) and not isinstance(partition, bool) and partition >= 0:
            attributes[PARTITION_ID] = str(partition)
        if isinstance(offset, int) and not isinstance(offset, bool) and offset >= 0:
            attributes[KAFKA_OFFSET] = offset
        attributes.update(_record_attributes(settings, binding, _call(message, "value"), _call(message, "key")))
        self._base = {SYSTEM_NAME: _SYSTEM, OPERATION_NAME: _PROCESS}
        self._base.update(_destination_attribute(destination, is_template))
        if binding.group is not None:
            self._base[CONSUMER_GROUP] = binding.group
        self._base.update(binding.server())
        self._start_ns = time.time_ns()
        self._span = settings.tracer().start_span(_span_name(_PROCESS, destination), context=parent,
                                                  kind=SpanKind.CONSUMER, attributes=attributes, links=links,
                                                  start_time=self._start_ns)
        self._token = otel_context.attach(trace.set_span_in_context(self._span, base))
        self._marker = _PROCESSING.set(message)
        try:
            settings.instruments()[CONSUMED_MESSAGES].add(1, self._base)
        except Exception as e:  # noqa: BLE001 - the span is open and current: only the point is lost
            warn_contained(_log, "kafka:process-count", e, "[OtelHelper] A Kafka consumed-message point was not "
                           "recorded (%s).", type(e).__name__)

    def __exit__(self, exc_type: Any, exc: BaseException | None, tb: Any) -> bool:
        if self._span is None:
            return False
        try:
            self._end(exc)
        except Exception as e:  # noqa: BLE001
            warn_contained(_log, "kafka:process-end", e,
                           "[OtelHelper] A Kafka process span or point was not completed (%s).", type(e).__name__)
        finally:
            _PROCESSING.reset(self._marker)
            otel_context.detach(self._token)
        return False

    def _end(self, exc: BaseException | None) -> None:
        attributes = self._base
        if exc is not None and not is_cancellation(exc):
            type_value = error_type(exc)
            failure = {ERROR_TYPE: type_value}
            self._span.set_attributes(failure)
            self._span.set_status(Status(StatusCode.ERROR))
            body, record = exception_attributes(exc, type_value)
            record[SYSTEM_NAME] = _SYSTEM
            if self._topic:
                record[DESTINATION_NAME] = self._topic
            record[OPERATION_NAME] = _PROCESS
            record[ERROR_TYPE] = type_value
            emit_exception_record(self._span, body, record, logger=_record_log)
            attributes = {**self._base, **failure}
        end_ns = time.time_ns()
        try:
            self._settings.instruments()[PROCESS_DURATION].record(max(0, end_ns - self._start_ns) / 1e9, attributes)
        except Exception as e:  # noqa: BLE001 - the span still ends
            warn_contained(_log, "kafka:process-metrics", e, "[OtelHelper] A Kafka process point was not recorded "
                           "(%s).", type(e).__name__)
        self._span.end(end_time=end_ns)


_DEFAULT_SETTINGS: list = []
#: [a destination template was configured on an entry point, the unbound process() line was written] (MX14 L4).
_unbound = [False, False]
_unbound_lock = threading.Lock()


def _reset_unbound_diagnostics() -> None:
    """Forget the configured template and the unbound process() line (tests)."""
    with _unbound_lock:
        _unbound[0] = _unbound[1] = False


def _warn_unbound_process() -> None:
    """One line per process when :func:`process` runs without a consumer while a destination template is
    configured: that span names the topic, not the template, and has no group, ``server.*`` or key (MX14 L4)."""
    with _unbound_lock:
        if not _unbound[0] or _unbound[1]:
            return
        _unbound[1] = True
    _log.warning("[OtelHelper] Kafka process() was called without its consumer while a destination template is "
                 "configured: that process span uses the topic, not the template, and has no consumer group, "
                 "server.* or message key. Pass the KafkaConsumer (process(msg, consumer) or consumer.process(msg)).")


def _default_settings() -> _Settings:
    if not _DEFAULT_SETTINGS:
        _DEFAULT_SETTINGS.append(_Settings(False, False, None, None, None))
    return _DEFAULT_SETTINGS[0]


def _process_options(link_only: Any, links: Any) -> tuple:
    if link_only is not None and not isinstance(link_only, bool):
        raise TypeError(f"link_only must be a bool or None, got {type(link_only).__name__}")
    return link_only, _valid_links(links)


def process(message: Any, consumer: Any = None, *, link_only: bool | None = None, links: Any = ()) -> _Process:
    """A context manager that runs its block as the CONSUMER span ``process {topic}`` of ``message``.

    ``consumer``: the :class:`KafkaConsumer` the message came from, for ``messaging.consumer.group.name``,
    ``messaging.client.id``, ``server.*``, the key option and the destination template; without it the span
    has none of them: its name and metrics use the topic even when an entry point has a ``destination_template``
    (one diagnostics line per process then, MX14 L4). ``link_only`` overrides the consumer's option; ``links``
    are extra links (``Link`` or ``SpanContext``; invalid ones dropped). See :meth:`KafkaConsumer.process`.

    Raises:
        TypeError: ``link_only`` is not a bool or None, or ``consumer`` is not a KafkaConsumer.
    """
    if consumer is not None and not isinstance(consumer, KafkaConsumer):
        raise TypeError(f"process(consumer=...) needs a KafkaConsumer, got {type(consumer).__name__}")
    if consumer is not None:
        return consumer.process(message, link_only=link_only, links=links)
    link_only, links = _process_options(link_only, links)
    _warn_unbound_process()
    settings = _default_settings()
    return _Process(message, settings, _Binding(None), bool(link_only), links)


def processor(consumer: Any = None, *, link_only: bool | None = None, links: Any = ()) -> Callable:
    """Decorator: run a handler whose first argument is the message inside :func:`process` (sync or ``async``)."""
    if consumer is not None and not isinstance(consumer, KafkaConsumer):
        raise TypeError(f"processor(consumer=...) needs a KafkaConsumer, got {type(consumer).__name__}")
    _process_options(link_only, links)

    def decorate(handler: Callable) -> Callable:
        if inspect.iscoroutinefunction(handler):
            @functools.wraps(handler)
            async def run_async(message: Any, *args: Any, **kwargs: Any) -> Any:
                with process(message, consumer, link_only=link_only, links=links):
                    return await handler(message, *args, **kwargs)
            return run_async

        @functools.wraps(handler)
        def run(message: Any, *args: Any, **kwargs: Any) -> Any:
            with process(message, consumer, link_only=link_only, links=links):
                return handler(message, *args, **kwargs)
        return run

    return decorate


class KafkaConsumer:
    """A confluent-kafka consumer that knows its group, client id and bootstrap address (design MQ-D2).

    Every attribute and method is the wrapped consumer's (``subscribe``, ``poll``, ``commit``, ``close``…);
    :meth:`process` gives the process span of a message it returned. The consumer itself is :attr:`wrapped`; the
    proxy is not an instance of ``confluent_kafka.Consumer``.
    """

    def __init__(self, consumer: Any, conf: Mapping, settings: _Settings) -> None:
        self._staffops_consumer = consumer
        self._staffops_settings = settings
        self._staffops_binding = _Binding(conf)

    @property
    def wrapped(self) -> Any:
        """The confluent-kafka consumer."""
        return self._staffops_consumer

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_staffops"):
            raise AttributeError(name)
        return getattr(self._staffops_consumer, name)

    def __enter__(self) -> KafkaConsumer:
        enter = getattr(self._staffops_consumer, "__enter__", None)
        if enter is not None:
            enter()
        return self

    def __exit__(self, *exc: Any) -> Any:
        leave = getattr(self._staffops_consumer, "__exit__", None)
        return leave(*exc) if leave is not None else None

    def process(self, message: Any, *, link_only: bool | None = None, links: Any = ()) -> _Process:
        """``with consumer.process(msg):`` runs the block as the CONSUMER span ``process {topic}`` (MQ2, MQ7).

        - The creation context and baggage come from the message headers through the global propagator (the
          last value of a repeated header wins); the block runs with that baggage and the span current.
        - By default the span is a child of the creation context and links to it, then to the span current at
          entry when that one is valid and different; link-only (``link_only=True``, or the consumer's option)
          makes it a child of the current span (a root without one) with a link to the creation context. Extra
          ``links`` follow.
        - ``messaging.client.consumed.messages`` is counted at entry and ``messaging.process.duration``
          recorded at exit, with the span current; sampled or not.
        - An exception leaving the block sets ERROR without description and ``error.type`` (its D15 type,
          ``__otel_error_type__`` first) and writes one ERROR record in the span's context on
          ``staffops_otel_helper.failure.kafka``; a cancellation (``asyncio.CancelledError``,
          ``KeyboardInterrupt``) leaves the span Unset. The exception is never swallowed.

        Inside a running process span for the same message object, the block reuses that span.
        """
        link_only, links = _process_options(link_only, links)
        settings = self._staffops_settings
        return _Process(message, settings, self._staffops_binding,
                        settings.link_only if link_only is None else link_only, links)


# ── entry points ──────────────────────────────────────────────────────────

def _serializing_type() -> Any:
    try:
        from confluent_kafka import SerializingProducer
    except Exception:  # noqa: BLE001
        return None
    return SerializingProducer


def _import_client() -> Any:
    try:
        import confluent_kafka
    except ImportError as e:
        raise ImportError(_missing_hint(e, "kafka", "Kafka", library="confluent_kafka",
                                        module="confluent_kafka")) from e
    return confluent_kafka


def _version_text(confluent_kafka: Any) -> str:
    """The client version string: ``version()`` is a ``(str, int)`` tuple up to 2.11 and a plain string in later
    releases (2.16 returns ``"2.16.2"``), so the first item of a string would be its first character."""
    value = confluent_kafka.version()
    if isinstance(value, (tuple, list)):
        value = value[0]
    return str(value)


def _version(confluent_kafka: Any) -> tuple | None:
    try:
        text = _version_text(confluent_kafka)
        major, minor = text.split(".")[:2]
        return int(major), int(minor)
    except Exception:  # noqa: BLE001
        return None


def _supported(confluent_kafka: Any) -> bool:
    version = _version(confluent_kafka)
    if version is not None and SUPPORTED[0] <= version and version[0] < SUPPORTED[1]:
        return True
    try:
        text = _version_text(confluent_kafka)
    except Exception:  # noqa: BLE001
        text = "?"
    warn_once_per_process(
        _log, "kafka:unsupported-version",
        "[OtelHelper] Kafka is not instrumented: confluent-kafka %s is outside the tested versions %d.%d to %d.x; "
        "the application is not affected.", text, SUPPORTED[0][0], SUPPORTED[0][1], SUPPORTED[1] - 1)
    return False


def _foreign(client: Any) -> bool:
    """True, with one diagnostics line, when contrib's confluent-kafka instrumentation is active (design MQ-D17)."""
    foreign = type(client).__module__.startswith(_CONTRIB_MODULE)
    if not foreign:
        import sys

        module = sys.modules.get(_CONTRIB_MODULE)
        instrumentor = getattr(module, "ConfluentKafkaInstrumentor", None) if module is not None else None
        try:
            foreign = bool(instrumentor is not None and instrumentor().is_instrumented_by_opentelemetry)
        except Exception:  # noqa: BLE001 - an unknown contrib layout: not reported
            foreign = False
    if foreign:
        warn_once_per_process(
            _log, "kafka:foreign",
            "[OtelHelper] Kafka is already instrumented by opentelemetry-instrumentation-confluent-kafka: the helper "
            "leaves this client to it (no helper span); remove that instrumentation to get the helper's spans.")
    return foreign


def _asyncio_client(client: Any) -> bool:
    """True, with one diagnostics line, for a ``confluent_kafka.aio`` client (``AIOProducer`` /
    ``AIOConsumer``): its ``produce()`` is a coroutine that refuses ``headers``, so the helper cannot propagate."""
    cls = type(client)
    asyncio_client = cls.__module__.startswith("confluent_kafka.aio") or any(
        inspect.iscoroutinefunction(getattr(cls, name, None)) for name in ("produce", "poll"))
    if asyncio_client:
        warn_once_per_process(
            _log, "kafka:asyncio-client",
            "[OtelHelper] confluent_kafka.aio clients are not instrumented: the helper leaves this client "
            "unwrapped (no span); use the synchronous Producer / Consumer.")
    return asyncio_client


def _conf(conf: Any) -> Mapping:
    if not isinstance(conf, Mapping):
        raise TypeError(f"conf must be the client's configuration dict, got {type(conf).__name__}")
    return conf


def instrument_producer(producer: Any, conf: Mapping, *, record_message_key: bool = False,
                        destination_template: Callable[[str], str | None] | None = None,
                        tracer_provider: Any = None, meter_provider: Any = None) -> Any:
    """Wrap a confluent-kafka ``Producer`` (or ``SerializingProducer``) built from ``conf`` (design MQ-D3).

    ``conf`` is the configuration the producer was built with: the helper reads ``bootstrap.servers`` (the first
    entry is ``server.address`` / ``server.port``), ``client.id``, ``on_delivery`` (chained, MQ-D24) and
    ``delivery.report.only.error``; nothing else, and never a credential. Returns a :class:`KafkaProducer`, or
    the producer unwrapped, with one diagnostics line, when contrib's instrumentation already handles it, it is a
    ``confluent_kafka.aio`` client, or the installed confluent-kafka is outside the tested versions. An already
    wrapped producer is returned as is.

    With ``delivery.report.only.error=True`` in ``conf`` the client reports no success, so each send span ends
    when ``produce()`` returns, and a later failed report neither marks it nor counts as a failure:
    ``messaging.client.sent.messages`` records that send as a success. :func:`kafka_producer` has no such limit.

    Args:
        record_message_key: record ``kafka.message.key`` (first 256 code points of a UTF-8 key; spans only).
        destination_template: a function of the topic returning its low-cardinality template (or None): set as
            ``messaging.destination.template`` and used instead of the topic in span names and on metrics.
        tracer_provider / meter_provider: default the global ones, resolved at each call.

    Raises:
        TypeError: ``conf`` is not a mapping, or an option has the wrong type (contract R8).
        ImportError: confluent-kafka is not installed (install the ``[kafka]`` extra).
    """
    conf = _conf(conf)
    settings = _Settings(record_message_key, False, destination_template, tracer_provider, meter_provider)
    return _instrument_producer(producer, conf, settings, False)


def _instrument_producer(producer: Any, conf: Mapping, settings: _Settings, emulate_only_errors: bool) -> Any:
    if isinstance(producer, KafkaProducer):
        return producer
    confluent_kafka = _import_client()
    if _foreign(producer) or _asyncio_client(producer) or not _supported(confluent_kafka):
        return producer
    return KafkaProducer(producer, conf, settings, emulate_only_errors)


def kafka_producer(conf: Mapping, *, record_message_key: bool = False,
                   destination_template: Callable[[str], str | None] | None = None,
                   tracer_provider: Any = None, meter_provider: Any = None) -> Any:
    """``confluent_kafka.Producer(conf)`` wrapped by :func:`instrument_producer` (same options and returns).

    ``delivery.report.only.error=True`` is not passed to the client: the helper emulates it (the application's
    callback, or the configuration's ``on_delivery``, runs for failed reports only), so every send span ends with
    its outcome and the metrics count failures (MQ11)."""
    conf = _conf(conf)
    settings = _Settings(record_message_key, False, destination_template, tracer_provider, meter_provider)
    confluent_kafka = _import_client()
    emulate = conf.get("delivery.report.only.error") is True
    producer = confluent_kafka.Producer({k: v for k, v in conf.items()
                                         if not (emulate and k == "delivery.report.only.error")})
    return _instrument_producer(producer, conf, settings, emulate)


def instrument_consumer(consumer: Any, conf: Mapping, *, record_message_key: bool = False, link_only: bool = False,
                        destination_template: Callable[[str], str | None] | None = None,
                        tracer_provider: Any = None, meter_provider: Any = None) -> Any:
    """Wrap a confluent-kafka ``Consumer`` built from ``conf`` for :meth:`KafkaConsumer.process` (design MQ-D3).

    The helper reads ``bootstrap.servers``, ``client.id`` and ``group.id``; nothing else. ``link_only`` is the
    default of every :meth:`KafkaConsumer.process` call. Returns a :class:`KafkaConsumer`, or the consumer
    unwrapped (one diagnostics line) as :func:`instrument_producer` does.

    Raises:
        TypeError: ``conf`` is not a mapping, or an option has the wrong type (contract R8).
        ImportError: confluent-kafka is not installed (install the ``[kafka]`` extra).
    """
    conf = _conf(conf)
    settings = _Settings(record_message_key, link_only, destination_template, tracer_provider, meter_provider)
    if isinstance(consumer, KafkaConsumer):
        return consumer
    confluent_kafka = _import_client()
    if _foreign(consumer) or _asyncio_client(consumer) or not _supported(confluent_kafka):
        return consumer
    return KafkaConsumer(consumer, conf, settings)


def kafka_consumer(conf: Mapping, *, record_message_key: bool = False, link_only: bool = False,
                   destination_template: Callable[[str], str | None] | None = None,
                   tracer_provider: Any = None, meter_provider: Any = None) -> Any:
    """``confluent_kafka.Consumer(conf)`` wrapped by :func:`instrument_consumer` (same options and returns)."""
    conf = _conf(conf)
    _Settings(record_message_key, link_only, destination_template, tracer_provider, meter_provider)
    confluent_kafka = _import_client()
    consumer = confluent_kafka.Consumer(dict(conf))
    return instrument_consumer(consumer, conf, record_message_key=record_message_key, link_only=link_only,
                               destination_template=destination_template, tracer_provider=tracer_provider,
                               meter_provider=meter_provider)


__all__ = [
    "KafkaConsumer", "KafkaProducer", "instrument_consumer", "instrument_producer", "kafka_consumer",
    "kafka_producer", "outbox", "process", "processor", "send_links", "store_context",
]
