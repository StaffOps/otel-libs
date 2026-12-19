"""specs/messaging-instrumentation MX7: the [kafka] extra without a broker.

Send spans through a producer stand-in with confluent-kafka's ``produce()`` signature, process spans
through message stand-ins, and a real confluent-kafka producer whose broker is unreachable (a local
``_MSG_TIMED_OUT`` delivery report). The tests against a real broker are in test_mx7_kafka_broker.py and
the parity runner (``kind_kafka_message`` in parity_driver.py).
"""

from __future__ import annotations

import asyncio
import copy
import logging
import re
import sys
import types
from pathlib import Path

import pytest

confluent_kafka = pytest.importorskip("confluent_kafka")

from opentelemetry import baggage as otel_baggage  # noqa: E402
from opentelemetry import context as otel_context  # noqa: E402
from opentelemetry import trace  # noqa: E402
from opentelemetry.propagate import set_global_textmap  # noqa: E402
from opentelemetry.propagators.composite import CompositePropagator  # noqa: E402
from opentelemetry.trace import INVALID_SPAN_CONTEXT, Link, SpanContext, SpanKind, StatusCode, TraceFlags  # noqa: E402

from kafka_support import (  # noqa: E402
    DIAG_LOGGER, SCOPE, FakeError, FakeMessage, FakeProducer, Telemetry)
from staffops_otel_helper import _scope  # noqa: E402
from staffops_otel_helper.ext import kafka  # noqa: E402

_PY = Path(__file__).resolve().parents[1]
_TRACE = 0x0AF7651916CD43DD8448EB211C80319C
_STORED = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"
_DECOY = "00-11111111111111111111111111111111-2222222222222222-01"
CONF = {"bootstrap.servers": "kafka-1.example.com:9093,kafka-2.example.com:9093", "client.id": "orders-api"}


@pytest.fixture(autouse=True)
def _clean_outbox_state():
    kafka._reset_outbox_diagnostics()
    kafka._reset_unbound_diagnostics()
    clock = kafka._clock[0]
    yield
    kafka._reset_outbox_diagnostics()
    kafka._reset_unbound_diagnostics()
    kafka._clock[0] = clock


def _producer(t: Telemetry, conf: dict | None = None, **options):
    fake = FakeProducer()
    wrapped = kafka.instrument_producer(fake, CONF if conf is None else conf, **t.providers(), **options)
    assert isinstance(wrapped, kafka.KafkaProducer)
    return fake, wrapped


def _consumer(t: Telemetry, conf: dict | None = None, **options):
    raw = types.SimpleNamespace(close=lambda: None)
    wrapped = kafka.instrument_consumer(raw, {**CONF, "group.id": "billing"} if conf is None else conf,
                                        **t.providers(), **options)
    assert isinstance(wrapped, kafka.KafkaConsumer)
    return wrapped


def _diag_lines(caplog) -> list:
    return [r.getMessage() for r in caplog.records if r.name == DIAG_LOGGER]


def _headers(fake: FakeProducer, i: int = -1) -> dict:
    return dict(fake.calls[i]["headers"])


def _context(trace_id: int, span_id: int) -> SpanContext:
    return SpanContext(trace_id, span_id, is_remote=True, trace_flags=TraceFlags(TraceFlags.SAMPLED))


# ── constants and packaging ───────────────────────────────────────────────

def test_keys_are_the_semconv_v145_strings():
    """MQ3, MQ-D4: v1.45 keys only, as local constants; the scope and schema URL of MQ16."""
    assert (kafka.SYSTEM_NAME, kafka.OPERATION_NAME, kafka.OPERATION_TYPE, kafka.DESTINATION_NAME,
            kafka.DESTINATION_TEMPLATE, kafka.PARTITION_ID, kafka.CONSUMER_GROUP, kafka.CLIENT_ID) == (
        "messaging.system.name", "messaging.operation.name", "messaging.operation.type",
        "messaging.destination.name", "messaging.destination.template", "messaging.destination.partition.id",
        "messaging.consumer.group.name", "messaging.client.id")
    assert (kafka.KAFKA_OFFSET, kafka.KAFKA_TOMBSTONE, kafka.KAFKA_KEY) == (
        "kafka.offset", "kafka.message.tombstone", "kafka.message.key")
    assert (kafka.OPERATION_DURATION, kafka.SENT_MESSAGES, kafka.CONSUMED_MESSAGES, kafka.PROCESS_DURATION) == (
        "messaging.client.operation.duration", "messaging.client.sent.messages",
        "messaging.client.consumed.messages", "messaging.process.duration")
    assert kafka.SCOPE == "StaffOps.OtelHelper.Kafka" == _scope.KAFKA
    assert _scope.RECORD_LOGGERS["staffops_otel_helper.failure.kafka"] == SCOPE
    assert kafka.BUCKETS == (0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1, 2.5, 5, 7.5, 10)
    assert kafka._PROTOCOL_NAMES[10] == "MESSAGE_TOO_LARGE" and len(kafka._PROTOCOL_NAMES) == 137


def test_extra_range_matches_the_ci_files_and_the_gate():
    """MQ1, MQ-D3: [kafka] holds confluent-kafka, not in "all"; the lower leg pins the floor; SUPPORTED agrees."""
    from importlib.metadata import requires

    from packaging.requirements import Requirement

    text = (_PY / "pyproject.toml").read_text(encoding="utf-8")
    extra = re.search(r'^kafka = \["confluent-kafka>=(\d+)\.(\d+),<(\d+)"\]$', text, re.M)
    assert extra, "pyproject.toml has the kafka extra"
    assert kafka.SUPPORTED == ((int(extra[1]), int(extra[2])), int(extra[3]))
    assert "kafka" not in re.search(r'^all = \[(.*)\]$', text, re.M)[1]
    lower = (_PY / "ci" / "lower.txt").read_text(encoding="utf-8").splitlines()
    assert f"confluent-kafka=={extra[1]}.{extra[2]}.0" in lower
    meta = [Requirement(r) for r in requires("staffops-otel-helper") if r.startswith("confluent-kafka")]
    assert len(meta) == 1 and meta[0].marker.evaluate({"extra": "kafka"})
    assert not meta[0].marker.evaluate({"extra": "all"})


@pytest.mark.parametrize("servers, want", [
    ("kafka.example.com:9093", ("kafka.example.com", 9093)),
    ("kafka.example.com", ("kafka.example.com", 9092)),
    (" a.example.com:1, b.example.com:2", ("a.example.com", 1)),
    ("SASL_SSL://user:secret@b.example.com:9094", ("b.example.com", 9094)),
    ("[::1]:9095", ("::1", 9095)),
    ("[::1]", ("::1", 9092)),
    ("::1", ("::1", 9092)),
    ("[::1]x", (None, None)),
    ("[]:1", (None, None)),
    ("host:notaport", (None, None)),
    ("host:0", (None, None)),
    ("host:70000", (None, None)),
    (":9092", (None, None)),
    ("", (None, None)),
    (None, (None, None)),
    (["a:1"], (None, None)),
])
def test_server_address_is_the_first_bootstrap_entry(servers, want):
    """MQ-D6, MQ18: the configured address; user information never becomes server.address."""
    assert kafka.parse_bootstrap(servers) == want


@pytest.mark.parametrize("key, want", [
    (None, None),
    (b"\xff\xfe", None),
    ("\ud800", None),
    (42, None),
    (b"order-1", "order-1"),
    (bytearray(b"order-2"), "order-2"),
    ("é" * 300, "é" * 256),
    ("x" * 256, "x" * 256),
])
def test_message_key_is_cut_to_256_code_points(key, want):
    """MQ15, MQ-D15: UTF-8 only, first 256 code points, never split."""
    assert kafka.message_key(key) == want


def test_error_types_follow_the_kafka_protocol_and_librdkafka_names():
    """MQ11, MQ-D11: protocol names for broker codes, librdkafka names for local codes, else _OTHER."""
    assert kafka.kafka_error_type(FakeError(10, "MSG_SIZE_TOO_LARGE")) == "MESSAGE_TOO_LARGE"
    assert kafka.kafka_error_type(FakeError(3)) == "UNKNOWN_TOPIC_OR_PARTITION"
    assert kafka.kafka_error_type(FakeError(-1, "UNKNOWN")) == "UNKNOWN_SERVER_ERROR"
    assert kafka.kafka_error_type(FakeError(-192, "_MSG_TIMED_OUT")) == "_MSG_TIMED_OUT"
    assert kafka.kafka_error_type(FakeError(-192, "MSG_TIMED_OUT")) == "_OTHER"
    assert kafka.kafka_error_type(FakeError(9999)) == "_OTHER"
    assert kafka.kafka_error_type(FakeError(0)) == "_OTHER"
    assert kafka.kafka_error_type(FakeError(True)) == "_OTHER"
    assert kafka.kafka_error_type(object()) == "_OTHER"

    class NoName(FakeError):
        def name(self):  # noqa: ANN201
            raise RuntimeError("x")

    assert kafka.kafka_error_type(NoName(-185)) == "_OTHER"
    real = confluent_kafka.KafkaError(confluent_kafka.KafkaError.MSG_SIZE_TOO_LARGE)
    assert kafka.kafka_error_type(real) == "MESSAGE_TOO_LARGE"
    local = confluent_kafka.KafkaError(confluent_kafka.KafkaError._MSG_TIMED_OUT)
    assert kafka.kafka_error_type(local) == "_MSG_TIMED_OUT"
    assert kafka.send_error_type(confluent_kafka.KafkaException(real)) == "MESSAGE_TOO_LARGE"
    assert kafka.send_error_type(BufferError("Local: Queue full")) == "_QUEUE_FULL"
    custom = ValueError("x")
    custom.__otel_error_type__ = "app.bad_value"
    assert kafka.send_error_type(custom) == "app.bad_value"


# ── send ──────────────────────────────────────────────────────────────────

def test_send_span_shape_headers_and_metrics():
    """MQ2-MQ4, MQ6, MQ10: one PRODUCER span; headers copied, propagation keys replaced; two send metrics."""
    with Telemetry() as t:
        fake, producer = _producer(t)
        caller = [("x-app", b"1"), ("traceparent", _DECOY.encode()), ("tracestate", "stale=1")]
        token = otel_context.attach(otel_baggage.set_baggage("tenant", "t1"))
        try:
            with trace.get_tracer("app", tracer_provider=t.tracer_provider).start_as_current_span("parent") as parent:
                producer.produce("orders", b"payload", key=b"k1", headers=caller)
        finally:
            otel_context.detach(token)
        assert caller[1] == ("traceparent", _DECOY.encode()), "the caller's list is never mutated"
        sent = fake.calls[0]["headers"]
        assert [name for name, _ in sent] == ["x-app", "baggage", "traceparent"]
        assert dict(sent)["baggage"] == "tenant=t1"
        assert t.spans() == [], "the span ends with the delivery report"
        fake.deliver(partition=3, offset=12)
        (span,) = t.spans()
        assert span.name == "send orders" and span.kind is SpanKind.PRODUCER
        assert span.parent.span_id == parent.get_span_context().span_id
        assert dict(sent)["traceparent"].split("-")[2] == f"{span.context.span_id:016x}"
        assert span.status.status_code is StatusCode.UNSET and not span.events and not span.links
        assert dict(span.attributes) == {
            "messaging.system.name": "kafka", "messaging.operation.name": "send", "messaging.operation.type": "send",
            "messaging.destination.name": "orders", "server.address": "kafka-1.example.com", "server.port": 9093,
            "messaging.client.id": "orders-api", "messaging.destination.partition.id": "3", "kafka.offset": 12}
        assert span.instrumentation_scope.schema_url == "https://opentelemetry.io/schemas/1.45.0"
        common = {"messaging.system.name": "kafka", "messaging.operation.name": "send",
                  "messaging.destination.name": "orders", "server.address": "kafka-1.example.com",
                  "server.port": 9093}
        assert t.attribute_sets(kafka.SENT_MESSAGES) == [common]
        assert t.attribute_sets(kafka.OPERATION_DURATION) == [{**common, "messaging.operation.type": "send"}]
        (scope, metric, point), = t.points(kafka.OPERATION_DURATION)
        assert scope.schema_url == _scope.SCHEMA_URL and metric.unit == "s" and point.count == 1
        assert t.points(kafka.SENT_MESSAGES)[0][1].unit == "{message}"
        assert t.records() == []


def test_dict_headers_tombstone_key_option_and_no_headers():
    """MQ4, MQ15: a null value is a tombstone; the key only with the option; dict headers become a list."""
    with Telemetry() as t:
        fake, producer = _producer(t, record_message_key=True)
        producer.produce("orders", None, "é" * 300, headers={"x-app": "1"})
        producer.produce(topic="orders", value=b"v")
        producer.flush()
        first, second = t.spans()
        assert first.attributes["kafka.message.tombstone"] is True
        assert first.attributes["kafka.message.key"] == "é" * 256
        assert "kafka.message.key" not in second.attributes and "kafka.message.tombstone" not in second.attributes
        assert [n for n, _ in fake.calls[0]["headers"]] == ["x-app", "traceparent"]
        assert all("kafka.message.key" not in a for a in t.attribute_sets(kafka.SENT_MESSAGES))


def test_delivery_callbacks_are_chained_after_the_span_ends():
    """MQ-D24: the application's per-message callback, else the configuration's on_delivery, runs after the span
    ended; ``callback`` wins over ``on_delivery`` as in confluent-kafka."""
    seen = []

    def make(name):  # noqa: ANN001,ANN202
        def callback(error, message):  # noqa: ANN001,ANN202
            seen.append((name, error, message.offset(), len(t.spans())))
            return name
        return callback

    with Telemetry() as t:
        fake, producer = _producer(t, {**CONF, "on_delivery": make("conf")})
        producer.produce("orders", b"1")
        producer.produce("orders", b"2", on_delivery=make("per-message"))
        producer.produce("orders", b"3", callback=make("callback"), on_delivery=make("ignored"))
        producer.flush()
        assert [(name, n) for name, _, _, n in seen] == [("conf", 1), ("per-message", 2), ("callback", 3)]
        assert all(c["callback"] is None and callable(c["on_delivery"]) for c in fake.calls)
        fake2, bare = _producer(t, {"bootstrap.servers": "k:1"})
        bare.produce("orders", b"4")
        fake2.flush()
        assert len(t.spans()) == 4


def test_failed_delivery_report_marks_the_span_without_a_record():
    """MQ11, MQ12 (send rule): ERROR without description, the protocol name, no record, no event."""
    with Telemetry() as t:
        fake, producer = _producer(t)
        producer.produce("orders", b"x" * 2048)
        fake.deliver(error=FakeError(10, "MSG_SIZE_TOO_LARGE"))
        (span,) = t.spans()
        assert span.status.status_code is StatusCode.ERROR and span.status.description is None
        assert span.attributes["error.type"] == "MESSAGE_TOO_LARGE" and not span.events
        assert "messaging.destination.partition.id" not in span.attributes
        assert t.attribute_sets(kafka.SENT_MESSAGES)[0]["error.type"] == "MESSAGE_TOO_LARGE"
        assert t.attribute_sets(kafka.OPERATION_DURATION)[0]["error.type"] == "MESSAGE_TOO_LARGE"
        assert t.records() == []


def test_produce_raising_ends_the_span_and_reraises():
    """MQ11: a synchronous failure is a failed send; a cancellation is not."""
    with Telemetry() as t:
        fake, producer = _producer(t)
        fake.raise_on_produce = BufferError("Local: Queue full")
        with pytest.raises(BufferError):
            producer.produce("orders", b"v")
        fake.raise_on_produce = confluent_kafka.KafkaException(
            confluent_kafka.KafkaError(confluent_kafka.KafkaError._UNKNOWN_TOPIC))
        with pytest.raises(confluent_kafka.KafkaException):
            producer.produce("orders", b"v")
        fake.raise_on_produce = KeyboardInterrupt()
        with pytest.raises(KeyboardInterrupt):
            producer.produce("orders", b"v")
        first, second, third = t.spans()
        assert first.attributes["error.type"] == "_QUEUE_FULL"
        assert second.attributes["error.type"] == "_UNKNOWN_TOPIC"
        assert third.status.status_code is StatusCode.UNSET and "error.type" not in third.attributes
        assert len(t.points(kafka.SENT_MESSAGES)) == 3


def test_delivery_report_only_error_ends_the_span_at_enqueue():
    """MQ-D24 correction (MX7): with delivery.report.only.error the client calls no callback for a success."""
    calls = []
    with Telemetry() as t:
        fake, producer = _producer(t, {**CONF, "delivery.report.only.error": True})
        producer.produce("orders", b"v", on_delivery=lambda e, m: calls.append(e))
        (span,) = t.spans()
        assert span.status.status_code is StatusCode.UNSET and "kafka.offset" not in span.attributes
        fake.deliver(error=FakeError(10))
        assert len(calls) == 1 and t.spans()[0].status.status_code is StatusCode.UNSET
        # The documented limit of instrument_producer(): that failure counts as a success.
        assert [a.get("error.type") for a in t.attribute_sets(kafka.SENT_MESSAGES)] == [None]


def test_kafka_producer_emulates_delivery_report_only_error(monkeypatch):
    """MQ11, MQ-D24 correction (MX7 review M3): kafka_producer() drops the key from the client's configuration
    and calls the application's (or the configured) callback for failures only; spans and metrics are complete."""
    built = []

    def make(conf):  # noqa: ANN001,ANN202
        built.append(conf)
        return FakeProducer()

    monkeypatch.setattr(confluent_kafka, "Producer", make)
    configured, per_message = [], []
    with Telemetry() as t:
        producer = kafka.kafka_producer({**CONF, "delivery.report.only.error": True,
                                         "on_delivery": lambda e, m: configured.append(e)}, **t.providers())
        assert "delivery.report.only.error" not in built[0] and callable(built[0]["on_delivery"])
        fake = producer.wrapped
        producer.produce("orders", b"ok")
        producer.produce("orders", b"bad", on_delivery=lambda e, m: per_message.append(e))
        producer.produce("orders", b"bad")
        assert t.spans() == [], "the spans wait for their reports"
        fake.deliver(partition=1, offset=5)
        fake.deliver(error=FakeError(10))
        fake.deliver(error=FakeError(-192, "_MSG_TIMED_OUT"))
        ok, bad, timed_out = t.spans()
        assert ok.status.status_code is StatusCode.UNSET and ok.attributes["kafka.offset"] == 5
        assert bad.attributes["error.type"] == "MESSAGE_TOO_LARGE"
        assert timed_out.attributes["error.type"] == "_MSG_TIMED_OUT"
        assert [type(e) for e in per_message] == [FakeError] and len(configured) == 1
        assert sorted(str(a.get("error.type")) for a in t.attribute_sets(kafka.SENT_MESSAGES)) == [
            "MESSAGE_TOO_LARGE", "None", "_MSG_TIMED_OUT"]
        # A helper failure still emulates the setting: the send goes untraced, successes reach no callback.
        monkeypatch.setattr(kafka._Settings, "tracer", lambda self: (_ for _ in ()).throw(RuntimeError("x")))
        producer.produce("orders", b"untraced")
        fake.deliver()
        assert len(configured) == 1 and len(t.spans()) == 3


def test_asyncio_clients_are_left_alone(caplog):
    """MX7 review M1: confluent_kafka.aio clients refuse headers; they are returned unwrapped, one line."""

    class AsyncProducer:
        async def produce(self, topic, value=None, **kwargs):  # noqa: ANN001,ANN003,ANN202
            return None

    aio_type = type("AIOConsumer", (), {"__module__": "confluent_kafka.aio._AIOConsumer"})
    with caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
        producer, consumer = AsyncProducer(), aio_type()
        assert kafka.instrument_producer(producer, CONF) is producer
        assert kafka.instrument_consumer(consumer, CONF) is consumer
    assert len([line for line in _diag_lines(caplog) if "confluent_kafka.aio" in line]) == 1


def test_produce_batch_is_forwarded_untraced(caplog):
    """MX7 review M2: produce_batch() gives no span; one line per process."""

    class Batching(FakeProducer):
        def produce_batch(self, topic, messages, **kwargs):  # noqa: ANN001,ANN003,ANN201
            return len(messages)

    with Telemetry() as t, caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
        producer = kafka.instrument_producer(Batching(), CONF, **t.providers())
        assert producer.produce_batch("orders", [{"value": b"1"}, {"value": b"2"}]) == 2
        assert producer.produce_batch("orders", []) == 0
        assert t.spans() == []
    assert len([line for line in _diag_lines(caplog) if "produce_batch() is not traced" in line]) == 1


@pytest.mark.parametrize("headers", [[("x-app", b"1"), "junk"], [("a", b"1", "extra")], "x-app", 42])
def test_malformed_headers_pass_through_untraced(headers):
    """MX7 review L2: headers the client would reject go through untraced, unchanged."""
    with Telemetry() as t:
        fake, producer = _producer(t)
        producer.produce("orders", b"v", headers=headers)
        assert fake.calls[0]["headers"] is headers and t.spans() == []


def test_unreadable_produce_calls_pass_through_untraced():
    """A call the helper cannot read is the client's to reject: no span, the same arguments."""
    with Telemetry() as t:
        fake, producer = _producer(t)
        with pytest.raises(TypeError):
            producer.produce("orders", b"v", None, -1, None, None, 0, None, "extra")
        with pytest.raises(TypeError):
            producer.produce("orders", bogus=1)
        with pytest.raises(TypeError):
            producer.produce("orders", b"v", value=b"twice")
        producer.produce(b"orders")
        assert [c["topic"] for c in fake.calls] == [b"orders"] and t.spans() == []


def test_serializing_producer_takes_the_key_first(monkeypatch):
    """confluent-kafka's SerializingProducer.produce(topic, key, value, ...)."""

    class Serializing(FakeProducer):
        def produce(self, topic, key=None, value=None, partition=-1, on_delivery=None, timestamp=0,  # noqa: ANN001
                    headers=None):  # noqa: ANN001
            return super().produce(topic, value=value, key=key, partition=partition, on_delivery=on_delivery,
                                   timestamp=timestamp, headers=headers)

    monkeypatch.setattr(kafka, "_serializing_type", lambda: Serializing)
    with Telemetry() as t:
        fake = Serializing()
        producer = kafka.instrument_producer(fake, CONF, record_message_key=True, **t.providers())
        producer.produce("orders", "the-key", None)
        fake.flush()
        (span,) = t.spans()
        assert span.attributes["kafka.message.key"] == "the-key" and span.attributes["kafka.message.tombstone"]


def test_destination_template_replaces_the_topic_in_names_and_metrics(caplog):
    """MQ3, MQ-D6: the application's template; a failing or empty one falls back to the topic."""

    def template(topic):  # noqa: ANN001,ANN202
        if topic == "boom":
            raise RuntimeError("template bug")
        return "" if topic == "plain" else "orders.{tenant}"

    with Telemetry() as t, caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
        fake, producer = _producer(t, destination_template=template)
        for topic in ("orders.t1", "boom", "plain"):
            producer.produce(topic, b"v")
        fake.flush()
        templated, failed, plain = t.spans()
        assert templated.name == "send orders.{tenant}"
        assert templated.attributes["messaging.destination.template"] == "orders.{tenant}"
        assert templated.attributes["messaging.destination.name"] == "orders.t1"
        assert failed.name == "send boom" and plain.name == "send plain"
        dests = sorted(a.get("messaging.destination.template") or a["messaging.destination.name"]
                       for a in t.attribute_sets(kafka.SENT_MESSAGES))
        assert dests == ["boom", "orders.{tenant}", "plain"]
        assert any("destination template function failed" in line for line in _diag_lines(caplog))


def test_unsampled_sends_and_processes_record_every_metric():
    """MQ10, MQ-D14: metrics sampled or not; propagation still injects the (unsampled) context."""
    with Telemetry(sampled=False) as t:
        fake, producer = _producer(t)
        producer.produce("orders", b"v")
        fake.flush()
        assert "traceparent" in _headers(fake)
        consumer = _consumer(t)
        with consumer.process(FakeMessage(headers=list(fake.calls[0]["headers"]))):
            pass
        assert t.exporter.get_finished_spans() == ()
        for name in (kafka.OPERATION_DURATION, kafka.SENT_MESSAGES, kafka.CONSUMED_MESSAGES, kafka.PROCESS_DURATION):
            assert len(t.points(name)) == 1, name
        (consumed,) = t.attribute_sets(kafka.CONSUMED_MESSAGES)
        assert consumed == {"messaging.system.name": "kafka", "messaging.operation.name": "process",
                            "messaging.destination.name": "orders", "messaging.consumer.group.name": "billing",
                            "server.address": "kafka-1.example.com", "server.port": 9093}


def test_propagators_none_injects_nothing():
    """MQ6: with OTEL_PROPAGATORS=none the headers are sent unchanged and the process span has no creation link."""
    set_global_textmap(CompositePropagator([]))
    with Telemetry() as t:
        fake, producer = _producer(t)
        producer.produce("orders", b"v", headers=[("x-app", b"1")])
        fake.flush()
        assert fake.calls[0]["headers"] == [("x-app", b"1")]
        with _consumer(t).process(FakeMessage(headers=[("traceparent", _STORED)])):
            pass
        process = t.spans()[-1]
        assert process.parent is None and not process.links


# ── outbox and send links ─────────────────────────────────────────────────

def test_outbox_send_is_a_child_of_the_stored_context():
    """MQ8, MQ-D9: child of the stored context, link to the relay span, own context and stored baggage injected."""
    with Telemetry() as t:
        fake, producer = _producer(t)
        with trace.get_tracer("app", tracer_provider=t.tracer_provider).start_as_current_span("relay") as relay:
            stored = {"traceparent": _STORED, "baggage": "parity=stored", "ignored": 1}
            with kafka.outbox(stored):
                producer.produce("orders", b"v")
        fake.flush()
        (span,) = t.spans()
        assert (span.context.trace_id, span.parent.span_id) == (_TRACE, 0xB7AD6B7169203331)
        assert [link.context.span_id for link in span.links] == [relay.get_span_context().span_id]
        headers = _headers(fake)
        assert headers["baggage"] == "parity=stored"
        assert headers["traceparent"].split("-")[2] == f"{span.context.span_id:016x}"


def test_store_context_round_trips_through_the_outbox():
    with Telemetry() as t:
        token = otel_context.attach(otel_baggage.set_baggage("tenant", "t9"))
        try:
            with trace.get_tracer("app", tracer_provider=t.tracer_provider).start_as_current_span("business") as b:
                stored = kafka.store_context()
        finally:
            otel_context.detach(token)
        assert set(stored) == {"traceparent", "baggage"} and stored["baggage"] == "tenant=t9"
        fake, producer = _producer(t)
        with kafka.outbox(stored):
            producer.produce("orders", b"v")
        fake.flush()
        (span,) = t.spans()
        assert span.parent.span_id == b.get_span_context().span_id and not span.links


@pytest.mark.parametrize("stored, reason", [
    ({"baggage": "parity=stored"}, "missing traceparent"),
    ({"traceparent": "  "}, "missing traceparent"),
    ({"traceparent": "00-parity-not-a-traceparent-01"}, "malformed traceparent"),
])
def test_invalid_outbox_map_falls_back_and_rate_limits_its_line(stored, reason, caplog):
    """MQ8 (owner ruling 2026-12-12): the first line at once with count 1, then at most one per reason every five
    minutes with the count since the last line; the map's values are never printed."""
    now = [1000.0]
    kafka._clock[0] = lambda: now[0]
    with Telemetry() as t, caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
        fake, producer = _producer(t)
        with trace.get_tracer("app", tracer_provider=t.tracer_provider).start_as_current_span("relay") as relay:
            for step in (0, 10, 20, 299):
                now[0] = 1000.0 + step
                with kafka.outbox(stored):
                    producer.produce("orders", b"v")
            now[0] = 1301.0
            with kafka.outbox(stored):
                producer.produce("orders", b"v")
        fake.flush()
        lines = _diag_lines(caplog)
        assert len(lines) == 2 and all(reason in line for line in lines)
        assert "(%s, 1 since" % reason in lines[0] and "(%s, 4 since" % reason in lines[1]
        assert not any("parity-not-a-traceparent" in line or "parity=stored" in line for line in lines)
        relay_id = relay.get_span_context().span_id
        for span in t.spans():
            assert span.parent.span_id == relay_id and [lk.context.span_id for lk in span.links] == [relay_id]


def test_outbox_without_a_traceparent_reading_propagator_writes_no_line(caplog):
    """MQ-D9 correction (MX5): no line when the propagator reads no traceparent."""
    from opentelemetry.baggage.propagation import W3CBaggagePropagator

    set_global_textmap(CompositePropagator([W3CBaggagePropagator()]))
    with caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
        with kafka.outbox({"traceparent": "bad"}):
            pass
    assert _diag_lines(caplog) == []


def test_outbox_rejects_a_non_mapping():
    with pytest.raises(TypeError, match="mapping"):
        kafka.outbox(["traceparent"])


def test_scopes_cannot_be_entered_twice_at_once():
    """MX7 review L4: a re-entered scope would lose its token; one scope object per with block (reusable after)."""
    scope, links = kafka.outbox({"traceparent": _STORED}), kafka.send_links(_context(_TRACE, 1))
    with scope, links:
        with pytest.raises(RuntimeError, match="already entered"):
            scope.__enter__()
        with pytest.raises(RuntimeError, match="already entered"):
            links.__enter__()
    with scope, links:
        assert kafka._OUTBOX.get() is not None and len(kafka._SEND_LINKS.get()) == 1
    assert kafka._OUTBOX.get() is None and kafka._SEND_LINKS.get() == ()


def test_send_links_add_up_and_drop_invalid_contexts():
    """MQ9, MQ-D10: links at start, after the relay link; nested scopes add up; invalid contexts dropped."""
    a, b = _context(_TRACE, 0xE000000000000001), _context(_TRACE, 0xE000000000000002)
    with Telemetry() as t:
        fake, producer = _producer(t)
        with kafka.send_links(a, INVALID_SPAN_CONTEXT, "not a context"):
            with kafka.send_links(Link(b, {"why": "batch"}), Link(INVALID_SPAN_CONTEXT)):
                producer.produce("orders", b"v")
            producer.produce("orders", b"w")
        producer.produce("orders", b"x")
        fake.flush()
        inner, outer, none = t.spans()
        assert [lk.context.span_id for lk in inner.links] == [a.span_id, b.span_id]
        assert dict(inner.links[1].attributes) == {"why": "batch"}
        assert [lk.context.span_id for lk in outer.links] == [a.span_id] and not none.links


# ── process ───────────────────────────────────────────────────────────────

def _creation_headers(t: Telemetry, extra: list | None = None) -> tuple:
    """Headers carrying a send span's context and the baggage parity=1."""
    fake, producer = _producer(t)
    token = otel_context.attach(otel_baggage.set_baggage("parity", "1"))
    try:
        producer.produce("orders", b"v", headers=extra or [])
    finally:
        otel_context.detach(token)
    fake.flush()
    return t.spans()[-1], [(k, v.encode() if isinstance(v, str) else v) for k, v in fake.calls[-1]["headers"]]


def test_process_span_is_a_child_of_the_creation_context_and_links_to_it():
    """MQ2, MQ4, MQ6, MQ7 default: child + link; the handler sees the extracted baggage, restored after."""
    with Telemetry() as t:
        send, headers = _creation_headers(t)
        consumer = _consumer(t)
        token = otel_context.attach(otel_baggage.set_baggage("parity", "ambient"))
        try:
            with consumer.process(FakeMessage(headers=headers)) as span:
                assert trace.get_current_span() is span
                assert otel_baggage.get_baggage("parity") == "1"
            assert otel_baggage.get_baggage("parity") == "ambient"
        finally:
            otel_context.detach(token)
        process = t.spans()[-1]
        assert process.name == "process orders" and process.kind is SpanKind.CONSUMER
        assert process.parent.span_id == send.context.span_id
        assert [lk.context.span_id for lk in process.links] == [send.context.span_id]
        assert dict(process.attributes) == {
            "messaging.system.name": "kafka", "messaging.operation.name": "process",
            "messaging.operation.type": "process", "messaging.destination.name": "orders",
            "messaging.consumer.group.name": "billing", "messaging.destination.partition.id": "2",
            "kafka.offset": 41, "server.address": "kafka-1.example.com", "server.port": 9093,
            "messaging.client.id": "orders-api"}
        assert t.attribute_sets(kafka.PROCESS_DURATION) == t.attribute_sets(kafka.CONSUMED_MESSAGES)


def test_process_links_to_a_different_ambient_span_and_takes_extra_links():
    """MQ7, MQ9: ambient link after the creation link, then the valid extra links."""
    extra = _context(_TRACE, 0xE000000000000001)
    with Telemetry() as t:
        send, headers = _creation_headers(t)
        consumer = _consumer(t)
        with trace.get_tracer("app", tracer_provider=t.tracer_provider).start_as_current_span("poll") as ambient:
            with consumer.process(FakeMessage(headers=headers), links=[extra, INVALID_SPAN_CONTEXT, Link(extra)]):
                pass
        process = [s for s in t.spans() if s.name.startswith("process")][0]
        assert [lk.context.span_id for lk in process.links] == [
            send.context.span_id, ambient.get_span_context().span_id, extra.span_id, extra.span_id]
        # The ambient span being the creation context itself gives one link.
        remote = trace.NonRecordingSpan(send.context)
        with trace.use_span(remote):
            with consumer.process(FakeMessage(headers=headers)):
                pass
        assert len(t.spans()[-1].links) == 1


def test_link_only_and_no_creation_context():
    """MQ7: link-only = child of the ambient (root without one) + creation link; no creation = ambient, no link."""
    with Telemetry() as t:
        send, headers = _creation_headers(t)
        with kafka.process(FakeMessage(headers=headers), _consumer(t), link_only=True):
            pass
        with _consumer(t, link_only=True).process(FakeMessage(headers=headers)):
            pass
        with _consumer(t, link_only=True).process(FakeMessage(headers=headers), link_only=False):
            pass
        with _consumer(t).process(FakeMessage(headers=[("x-app", b"1")])):
            pass
        link_only, configured, overridden, bare = t.spans()[1:]
        for span in (link_only, configured):
            assert span.parent is None and [lk.context.span_id for lk in span.links] == [send.context.span_id]
        assert overridden.parent.span_id == send.context.span_id
        assert bare.parent is None and not bare.links


def test_duplicate_traceparent_last_wins_with_string_and_byte_values():
    """MQ6, MQ-D7: the last value of a repeated header wins; str and bytes are read."""
    real = "00-0af7651916cd43dd8448eb211c80319c-00f067aa0ba902b7-01"
    with Telemetry() as t:
        consumer = _consumer(t)
        with consumer.process(FakeMessage(headers=[("traceparent", _DECOY.encode()), ("traceparent", real)])):
            pass
        with consumer.process(FakeMessage(headers={"traceparent": real.encode()})):
            pass
        with consumer.process(FakeMessage(headers=[("traceparent", None), "junk", ("traceparent", real)])):
            pass
        for span in t.spans():
            assert span.parent.span_id == 0x00F067AA0BA902B7
    assert kafka._GETTER.keys([("a", b"1"), ("a", b"2"), ("b", None)]) == ["a", "b"]
    assert kafka._GETTER.get(None, "a") is None and kafka._GETTER.get(42, "a") is None


class _Failure(Exception):
    __otel_error_type__ = "app.handler_error"


def test_handler_failure_marks_the_span_and_writes_one_correlated_record():
    """MQ11, MQ12: ERROR without description, the D15 type, no event, one record in the span's context."""
    with Telemetry() as t:
        _, headers = _creation_headers(t, [("x-secret", b"header-value")])
        with pytest.raises(_Failure):
            with _consumer(t).process(FakeMessage(headers=headers, value=b"payload-value", key=b"key-value")):
                raise _Failure("handler failed for order 7")
        process = t.spans()[-1]
        assert process.status.status_code is StatusCode.ERROR and process.status.description is None
        assert process.attributes["error.type"] == "app.handler_error" and not process.events
        (record,) = t.records()
        assert record.body == "handler failed for order 7" and record.severity_text == "ERROR"
        assert record.span_id == process.context.span_id and record.trace_id == process.context.trace_id
        attrs = dict(record.attributes)
        assert {k: attrs[k] for k in ("exception.type", "exception.message", "messaging.system.name",
                                      "messaging.destination.name", "messaging.operation.name", "error.type")} == {
            "exception.type": "app.handler_error", "exception.message": "handler failed for order 7",
            "messaging.system.name": "kafka", "messaging.destination.name": "orders",
            "messaging.operation.name": "process", "error.type": "app.handler_error"}
        assert "_Failure" in attrs["exception.stacktrace"]
        assert not any(v in str(attrs) for v in ("payload-value", "key-value", "header-value"))
        assert t.record_scopes() == [(SCOPE, _scope.version() or None)]
        (duration,) = t.attribute_sets(kafka.PROCESS_DURATION)
        assert duration["error.type"] == "app.handler_error"
        assert "error.type" not in t.attribute_sets(kafka.CONSUMED_MESSAGES)[0]


@pytest.mark.parametrize("exc", [asyncio.CancelledError(), KeyboardInterrupt()])
def test_cancellation_is_not_a_failure(exc):
    """MQ11, D15: the caller's cancellation leaves the span Unset, without error.type or record."""
    with Telemetry() as t:
        with pytest.raises(type(exc)):
            with _consumer(t).process(FakeMessage()):
                raise exc
        (span,) = t.spans()
        assert span.status.status_code is StatusCode.UNSET and "error.type" not in span.attributes
        assert t.records() == []


def test_nested_process_for_the_same_message_reuses_the_span():
    """MQ17: never two process spans from the helper for one message."""
    message, other = FakeMessage(), FakeMessage(topic="audit")
    with Telemetry() as t:
        consumer = _consumer(t)
        with consumer.process(message) as outer:
            with kafka.process(message) as inner:
                assert inner is outer
            with consumer.process(other):
                pass
        assert [s.name for s in t.spans()] == ["process orders", "process audit"]
        assert t.spans()[1].parent.span_id == t.spans()[0].context.span_id


def test_process_without_consumer_and_unusual_messages():
    """Without a consumer: no group, client id or address; a message without methods gives a bare process span."""
    with Telemetry() as t:
        kafka._DEFAULT_SETTINGS.clear()
        trace.set_tracer_provider(t.tracer_provider)
        from opentelemetry import metrics

        metrics.set_meter_provider(t.meter_provider)
        with kafka.process(FakeMessage(partition=None, offset=-1001, value=None)):
            pass
        with kafka.process(object()):
            pass
        first, second = t.spans()
        assert dict(first.attributes) == {
            "messaging.system.name": "kafka", "messaging.operation.name": "process",
            "messaging.operation.type": "process", "messaging.destination.name": "orders",
            "kafka.message.tombstone": True}
        assert second.name == "process" and "messaging.destination.name" not in second.attributes
        kafka._DEFAULT_SETTINGS.clear()


def test_unbound_process_with_a_template_configured_writes_one_line(caplog):
    """MX14 L4: process() without its consumer drops the group, server.*, the template and the key option; with
    a destination template configured on an entry point, one diagnostics line per process says so."""
    with Telemetry() as t, caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
        with kafka.process(FakeMessage()):
            pass
        assert not [line for line in _diag_lines(caplog) if "without its consumer" in line]
        consumer = _consumer(t, destination_template=lambda topic: "orders.{tenant}")
        with consumer.process(FakeMessage()):
            pass
        assert not [line for line in _diag_lines(caplog) if "without its consumer" in line]
        for _ in range(2):
            with kafka.process(FakeMessage()):
                pass

        @kafka.processor()
        def handle(message):  # noqa: ANN001,ANN202
            return message

        handle(FakeMessage())
        (line,) = [line for line in _diag_lines(caplog) if "without its consumer" in line]
        assert "destination template" in line and "Pass the KafkaConsumer" in line
        assert [s.name for s in t.spans()] == ["process orders.{tenant}"], "only the bound span is on this provider"
    kafka._DEFAULT_SETTINGS.clear()


def test_processor_decorates_sync_and_async_handlers():
    with Telemetry() as t:
        consumer = _consumer(t, record_message_key=True)

        @kafka.processor(consumer)
        def handle(message, suffix):  # noqa: ANN001,ANN202
            return trace.get_current_span().get_span_context().span_id, suffix

        @kafka.processor(consumer, link_only=True)
        async def handle_async(message):  # noqa: ANN001,ANN202
            await asyncio.sleep(0)
            return trace.get_current_span().get_span_context().span_id

        span_id, suffix = handle(FakeMessage(key=b"k-1"), "s")
        async_id = asyncio.run(handle_async(FakeMessage()))
        sync_span, async_span = t.spans()
        assert (span_id, suffix) == (sync_span.context.span_id, "s") and async_id == async_span.context.span_id
        assert sync_span.attributes["kafka.message.key"] == "k-1"
        assert handle.__name__ == "handle" and handle_async.__name__ == "handle_async"


def test_process_options_fail_fast():
    """Contract R8: invalid values in code fail fast."""
    with pytest.raises(TypeError):
        kafka.process(FakeMessage(), consumer=object())
    with pytest.raises(TypeError):
        kafka.process(FakeMessage(), link_only="yes")
    with pytest.raises(TypeError):
        kafka.processor(consumer=object())
    with pytest.raises(TypeError):
        kafka.processor(link_only=1)
    with Telemetry() as t:
        with pytest.raises(TypeError):
            _consumer(t).process(FakeMessage(), link_only="no")


# ── entry points, guards, proxies ─────────────────────────────────────────

@pytest.mark.parametrize("call", [
    lambda: kafka.instrument_producer(FakeProducer(), ["bootstrap.servers"]),
    lambda: kafka.instrument_producer(FakeProducer(), CONF, record_message_key="yes"),
    lambda: kafka.instrument_producer(FakeProducer(), CONF, destination_template="orders"),
    lambda: kafka.instrument_consumer(object(), CONF, link_only=1),
    lambda: kafka.kafka_producer("bootstrap.servers=k:1"),
    lambda: kafka.kafka_producer(CONF, record_message_key=None),
    lambda: kafka.kafka_consumer(CONF, link_only="no"),
])
def test_entry_points_fail_fast_on_invalid_options(call):
    with pytest.raises(TypeError):
        call()


def test_already_wrapped_clients_are_returned_as_they_are():
    with Telemetry() as t:
        _, producer = _producer(t)
        assert kafka.instrument_producer(producer, CONF) is producer
        consumer = _consumer(t)
        assert kafka.instrument_consumer(consumer, CONF) is consumer


def test_contrib_instrumentation_is_left_alone(monkeypatch, caplog):
    """MQ17, MQ-D17: a contrib proxy, or contrib's instrumentor active, leaves the client unwrapped; one line."""
    contrib_type = type("ProxiedProducer", (), {"__module__": "opentelemetry.instrumentation.confluent_kafka"})
    with caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
        proxied = contrib_type()
        assert kafka.instrument_producer(proxied, CONF) is proxied
        module = types.ModuleType("opentelemetry.instrumentation.confluent_kafka")

        class ConfluentKafkaInstrumentor:
            is_instrumented_by_opentelemetry = True

        module.ConfluentKafkaInstrumentor = ConfluentKafkaInstrumentor
        monkeypatch.setitem(sys.modules, "opentelemetry.instrumentation.confluent_kafka", module)
        raw = FakeProducer()
        assert kafka.instrument_producer(raw, CONF) is raw
        assert kafka.instrument_consumer(raw, CONF) is raw
    lines = [line for line in _diag_lines(caplog) if "opentelemetry-instrumentation-confluent-kafka" in line]
    assert len(lines) == 1
    module.ConfluentKafkaInstrumentor = lambda: (_ for _ in ()).throw(RuntimeError("layout"))
    assert isinstance(kafka.instrument_producer(FakeProducer(), CONF), kafka.KafkaProducer)


@pytest.mark.parametrize("version", ["2.10.1", "3.0.0", "garbage"])
def test_version_gate(monkeypatch, caplog, version):
    """MQ-D3: outside the tested versions nothing is wrapped; one line."""
    monkeypatch.setattr(confluent_kafka, "version", lambda: (version, 0))
    with caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
        raw = FakeProducer()
        assert kafka.instrument_producer(raw, CONF) is raw
    assert any("outside the tested versions" in line and version in line for line in _diag_lines(caplog))
    monkeypatch.setattr(confluent_kafka, "version", lambda: (_ for _ in ()).throw(RuntimeError("x")))
    assert kafka.instrument_producer(raw, CONF) is raw


def test_missing_client_names_the_extra(monkeypatch):
    monkeypatch.setitem(sys.modules, "confluent_kafka", None)
    with pytest.raises(ImportError, match=r"\[kafka\]"):
        kafka.kafka_producer(CONF)
    with pytest.raises(ImportError, match=r"\[kafka\]"):
        kafka.instrument_consumer(object(), CONF)
    monkeypatch.setitem(sys.modules, "confluent_kafka", None)
    assert kafka._serializing_type() is None


def test_proxies_forward_everything_else():
    class Client(FakeProducer):
        entered = exited = 0

        def __enter__(self):  # noqa: ANN204
            Client.entered += 1
            return self

        def __exit__(self, *exc):  # noqa: ANN002,ANN204
            Client.exited += 1
            return False

    with Telemetry() as t:
        fake, producer = _producer(t)
        producer.produce("orders", b"v")
        assert len(producer) == 1 and producer.flush(1) == 0 and fake.flushed == 1
        assert producer.wrapped is fake
        with pytest.raises(AttributeError):
            producer._staffops_missing  # noqa: B018
        assert copy.copy(producer).wrapped is fake
        with producer as same:
            assert same is producer
        client = Client()
        wrapped = kafka.instrument_producer(client, CONF, **t.providers())
        with wrapped:
            pass
        assert (Client.entered, Client.exited) == (1, 1)
        raw = types.SimpleNamespace(poll=lambda timeout: "polled")
        consumer = kafka.instrument_consumer(raw, CONF, **t.providers())
        assert consumer.poll(1.0) == "polled" and consumer.wrapped is raw
        with pytest.raises(AttributeError):
            consumer._staffops_missing  # noqa: B018
        with consumer as same:
            assert same is consumer
        entering = kafka.instrument_consumer(Client(), CONF, **t.providers())
        with entering:
            pass
        assert (Client.entered, Client.exited) == (2, 2)


def test_helper_failures_never_reach_the_call(monkeypatch, caplog):
    """D16: a failure of the helper's own code is contained: the send or the handler runs, one line."""
    with Telemetry() as t, caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
        fake, producer = _producer(t)
        seen = []
        monkeypatch.setattr(kafka._Settings, "tracer", lambda self: (_ for _ in ()).throw(RuntimeError("tracer")))
        producer.produce("orders", b"v", on_delivery=lambda e, m: seen.append(e))
        fake.flush()
        assert len(fake.calls) == 1 and seen == [None]
        with _consumer(t).process(FakeMessage()) as span:
            assert not span.get_span_context().is_valid
        monkeypatch.undo()
        monkeypatch.setattr(kafka._Settings, "instruments",
                            lambda self: (_ for _ in ()).throw(RuntimeError("meter")))
        producer.produce("orders", b"v", on_delivery=lambda e, m: seen.append("after"))
        fake.flush()
        assert seen[-1] == "after"
        with _consumer(t).process(FakeMessage()):
            pass
    text = "\n".join(_diag_lines(caplog))
    for fragment in ("send is not traced", "processed untraced", "send point was not recorded",
                     "consumed-message point was not recorded", "process point was not recorded"):
        assert fragment in text, fragment
    assert len(t.exporter.get_finished_spans()) == 2, "a failed point never leaves a span open"


def test_no_secret_reaches_telemetry_or_diagnostics(caplog):
    """MQ18: SASL settings, URL user information, header values and payloads never reach telemetry."""
    secret = "parity-secret-sasl"
    conf = {"bootstrap.servers": f"SASL_SSL://user:{secret}@kafka.example.com:9094", "sasl.password": secret,
            "sasl.username": "user", "client.id": "c", "group.id": "g"}
    with Telemetry() as t, caplog.at_level(logging.DEBUG, logger="staffops_otel_helper"):
        fake, producer = _producer(t, conf)
        producer.produce("orders", b"parity-secret-payload", headers=[("x-secret", b"parity-secret-header")])
        fake.deliver(error=FakeError(10))
        headers = [(k, v.encode() if isinstance(v, str) else v) for k, v in fake.calls[0]["headers"]]
        with pytest.raises(_Failure):
            with _consumer(t, conf).process(FakeMessage(headers=headers, value=b"parity-secret-payload")):
                raise _Failure("boom")
        dump = repr([dict(s.attributes) for s in t.spans()]) + repr([(r.body, dict(r.attributes)) for r in t.records()])
        assert t.records(), "the failed handler's record is part of the dump"
        for name in (kafka.OPERATION_DURATION, kafka.SENT_MESSAGES, kafka.CONSUMED_MESSAGES, kafka.PROCESS_DURATION):
            dump += repr(t.attribute_sets(name))
        dump += "\n".join(r.getMessage() for r in caplog.records)
        assert "parity-secret" not in dump
        assert t.spans()[0].attributes["server.address"] == "kafka.example.com"


def test_real_producer_without_a_broker_reports_a_local_timeout():
    """MQ11, MQ-D11 (librdkafka local errors), MQ-D24: a real producer, an unreachable broker, a short message
    timeout: the report served by flush() ends the span with librdkafka's name."""
    with Telemetry() as t:
        producer = kafka.kafka_producer({"bootstrap.servers": "127.0.0.1:1", "message.timeout.ms": 300,
                                         "client.id": "mx7-unit"}, **t.providers())
        assert isinstance(producer, kafka.KafkaProducer)
        reports = []
        producer.produce("mx7.unit", b"v", key="k", on_delivery=lambda e, m: reports.append(e))
        assert t.spans() == [], "open until a report is served"
        assert producer.flush(15) == 0
        (span,) = t.spans()
        assert len(reports) == 1 and reports[0] is not None and reports[0].code() < -1, "a librdkafka local error"
        assert span.attributes["error.type"] == reports[0].name() and reports[0].name().startswith("_")
        assert (span.attributes["server.address"], span.attributes["server.port"]) == ("127.0.0.1", 1)
        consumer = kafka.kafka_consumer({"bootstrap.servers": "127.0.0.1:1", "group.id": "mx7-unit"},
                                        **t.providers())
        assert isinstance(consumer, kafka.KafkaConsumer)
        consumer.close()


@pytest.mark.parametrize("reported", [("2.11.0", 0x020b00ff), "2.16.2", ["2.12.1", 0]])
def test_version_gate_reads_tuple_and_string_versions(reported):
    """confluent-kafka's version() is a (str, int) tuple up to 2.11 and a plain string later (2.16)."""
    class Module:
        @staticmethod
        def version():
            return reported

    assert kafka._supported(Module) is True


@pytest.mark.parametrize("acks", [0, "0", " 0 "])
def test_acks_zero_records_no_offset(acks):
    """MX15 (k8s01 run mx15a): under acks=0 librdkafka can report an offset the broker never confirmed, so the send
    span keeps the partition and records no kafka.offset, as Go does (MQ-D11, MX14 M1); the alias key counts too."""
    for key in ("acks", "request.required.acks"):
        with Telemetry() as t:
            fake, producer = _producer(t, {**CONF, key: acks})
            producer.produce("orders", b"x")
            fake.deliver(partition=2, offset=4)
            (span,) = t.spans()
            assert span.attributes["messaging.destination.partition.id"] == "2"
            assert "kafka.offset" not in span.attributes
    with Telemetry() as t:
        fake, producer = _producer(t, {**CONF, "acks": "all"})
        producer.produce("orders", b"x")
        fake.deliver(partition=2, offset=4)
        (span,) = t.spans()
        assert span.attributes["kafka.offset"] == 4
