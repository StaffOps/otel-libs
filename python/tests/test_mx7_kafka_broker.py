"""specs/messaging-instrumentation MX7: the [kafka] extra against a real broker (PARITY_KAFKA_BOOTSTRAP).

A subscribed group consumer (the floor's reason: no JoinGroup v0 on Kafka 4), a round trip with the process span
child of the send span and its link, the broker's MESSAGE_TOO_LARGE on a fire-and-forget send, headers as the
broker returns them, and the record of a failed handler. The broker is the Kafka service of the CI job (topic
auto-creation off): each test creates its own topics and deletes them at the end. Without the variable the tests
skip; with PARITY_REQUIRE_KAFKA set they fail.
"""

from __future__ import annotations

import os
import time
import uuid

import pytest

confluent_kafka = pytest.importorskip("confluent_kafka")

from confluent_kafka.admin import AdminClient, NewTopic  # noqa: E402
from opentelemetry import baggage as otel_baggage  # noqa: E402
from opentelemetry import context as otel_context  # noqa: E402
from opentelemetry.trace import SpanKind, StatusCode  # noqa: E402

from kafka_support import Telemetry, kafka_bootstrap  # noqa: E402
from staffops_otel_helper.ext import kafka  # noqa: E402

_TIMEOUT_S = 30.0


@pytest.fixture
def broker():
    """``(bootstrap, topic, small topic)``: two new one-partition topics, the second with max.message.bytes=1024."""
    bootstrap = kafka_bootstrap()
    admin = AdminClient({"bootstrap.servers": bootstrap})
    suffix = uuid.uuid4().hex[:12]
    topic, small = f"mx7.{suffix}", f"mx7.small.{suffix}"
    futures = admin.create_topics([NewTopic(topic, 1, 1), NewTopic(small, 1, 1, config={"max.message.bytes": "1024"})],
                                  operation_timeout=_TIMEOUT_S, request_timeout=_TIMEOUT_S)
    for future in futures.values():
        future.result(_TIMEOUT_S)
    yield bootstrap, topic, small
    for future in admin.delete_topics([topic, small], operation_timeout=_TIMEOUT_S).values():
        try:
            future.result(_TIMEOUT_S)
        except Exception:  # noqa: BLE001 - clean-up only
            pass


def _poll_one(consumer, deadline_s: float = _TIMEOUT_S):  # noqa: ANN001,ANN202
    deadline = time.monotonic() + deadline_s
    while time.monotonic() < deadline:
        message = consumer.poll(1.0)
        if message is not None and message.error() is None:
            return message
    pytest.fail("no message was consumed")
    return None


def test_round_trip_with_a_subscribed_group_consumer(broker):
    """MQ2-MQ4, MQ6, MQ7, MQ10: send span acknowledged by the broker; the group consumer's process span is its
    child with a link; the handler sees the baggage; the four metrics with the configured address."""
    bootstrap, topic, _ = broker
    group = f"mx7-group-{uuid.uuid4().hex[:8]}"
    with Telemetry() as t:
        producer = kafka.kafka_producer({"bootstrap.servers": bootstrap, "client.id": "mx7-producer"},
                                        record_message_key=True, **t.providers())
        token = otel_context.attach(otel_baggage.set_baggage("tenant", "t1"))
        try:
            producer.produce(topic, b"payload", key="order-1", headers=[("x-app", b"1")])
        finally:
            otel_context.detach(token)
        assert producer.flush(_TIMEOUT_S) == 0
        consumer = kafka.kafka_consumer({"bootstrap.servers": bootstrap, "client.id": "mx7-consumer",
                                         "group.id": group, "auto.offset.reset": "earliest",
                                         "enable.auto.commit": False}, record_message_key=True, **t.providers())
        try:
            consumer.subscribe([topic])
            message = _poll_one(consumer)
            assert sorted(name for name, _ in message.headers()) == ["baggage", "traceparent", "x-app"]
            with consumer.process(message):
                seen = otel_baggage.get_baggage("tenant")
        finally:
            consumer.close()
        send, process = t.spans()
        assert seen == "t1"
        assert send.kind is SpanKind.PRODUCER and process.kind is SpanKind.CONSUMER
        assert send.name == f"send {topic}" and process.name == f"process {topic}"
        assert send.attributes["messaging.destination.partition.id"] == "0"
        assert send.attributes["kafka.offset"] == process.attributes["kafka.offset"] == message.offset()
        assert process.attributes["messaging.consumer.group.name"] == group
        assert send.attributes["kafka.message.key"] == process.attributes["kafka.message.key"] == "order-1"
        assert process.parent.span_id == send.context.span_id
        assert [link.context.span_id for link in process.links] == [send.context.span_id]
        host, port = kafka.parse_bootstrap(bootstrap)
        for span in (send, process):
            assert (span.attributes["server.address"], span.attributes["server.port"]) == (host, port)
            assert span.status.status_code is StatusCode.UNSET
        for name in (kafka.OPERATION_DURATION, kafka.SENT_MESSAGES, kafka.CONSUMED_MESSAGES, kafka.PROCESS_DURATION):
            (attrs,) = t.attribute_sets(name)
            assert attrs["server.address"] == host and "kafka.message.key" not in attrs, name


def test_broker_message_too_large_on_a_fire_and_forget_send(broker):
    """MQ11, MQ-D11, MQ-D21: 2 KiB of random bytes, no compression, to a topic with max.message.bytes=1024: the
    broker answers code 10, mapped to MESSAGE_TOO_LARGE (librdkafka's own name is MSG_SIZE_TOO_LARGE)."""
    bootstrap, _, small = broker
    with Telemetry() as t:
        producer = kafka.kafka_producer({"bootstrap.servers": bootstrap, "compression.type": "none"}, **t.providers())
        producer.produce(small, os.urandom(2048))
        assert producer.flush(_TIMEOUT_S) == 0
        (span,) = t.spans()
        assert span.status.status_code is StatusCode.ERROR and span.status.description is None
        assert span.attributes["error.type"] == "MESSAGE_TOO_LARGE"
        assert t.attribute_sets(kafka.SENT_MESSAGES)[0]["error.type"] == "MESSAGE_TOO_LARGE"
        assert t.records() == []


def test_failed_handler_and_link_only_against_the_broker(broker):
    """MQ7 link-only, MQ11, MQ12: a root process span with a creation link, ERROR, one correlated record."""

    class HandlerError(Exception):
        __otel_error_type__ = "mx7.handler_error"

    bootstrap, topic, _ = broker
    with Telemetry() as t:
        producer = kafka.kafka_producer({"bootstrap.servers": bootstrap}, **t.providers())
        producer.produce(topic, b"payload")
        assert producer.flush(_TIMEOUT_S) == 0
        consumer = kafka.kafka_consumer({"bootstrap.servers": bootstrap, "group.id": f"mx7-{uuid.uuid4().hex[:8]}",
                                         "enable.auto.commit": False}, link_only=True, **t.providers())
        try:
            consumer.assign([confluent_kafka.TopicPartition(topic, 0, 0)])
            message = _poll_one(consumer)
            with pytest.raises(HandlerError):
                with consumer.process(message):
                    raise HandlerError("handler failed")
        finally:
            consumer.close()
        send, process = t.spans()
        assert process.parent is None and [lk.context.span_id for lk in process.links] == [send.context.span_id]
        assert process.status.status_code is StatusCode.ERROR
        assert process.attributes["error.type"] == "mx7.handler_error"
        (record,) = t.records()
        assert record.body == "handler failed" and record.span_id == process.context.span_id
        assert record.attributes["messaging.destination.name"] == topic
