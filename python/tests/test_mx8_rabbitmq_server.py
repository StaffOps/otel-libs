"""specs/messaging-instrumentation MX8: the [rabbitmq] extra against a real broker (PARITY_RABBITMQ_URI).

pika BlockingConnection (send span, automatic process span of a basic_consume callback, the consume()
generator with process(), the confirm nack on a reject-publish queue), pika SelectConnection (the patches of
pika.channel.Channel), aio-pika (Exchange.publish with publisher confirms, Queue.consume, queue.iterator(), the
DeliveryError nack, settlement), the queue-depth gauge on its own connection, and the MQ18 sentinels of the CI
broker (its password and virtual host carry the parity-secret prefix). Skips without the variable; fails with
PARITY_REQUIRE_RABBITMQ set (CI).
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from urllib.parse import urlsplit

import pytest
from opentelemetry import baggage, context, trace
from opentelemetry.trace import SpanKind, StatusCode

pika = pytest.importorskip("pika")

from rabbitmq_telemetry import Telemetry, diag_lines, rabbitmq_uri  # noqa: E402
from staffops_otel_helper.ext import rabbitmq as rmq  # noqa: E402

for _name in ("pika", "aio_pika", "aiormq"):  # their INFO lines quote the virtual host (the application's logs)
    logging.getLogger(_name).setLevel(logging.ERROR)


@pytest.fixture
def broker():
    uri = rabbitmq_uri()
    parts = urlsplit(uri)
    with Telemetry() as tel:
        assert rmq.instrument_rabbitmq(tracer_provider=tel.tracer_provider, meter_provider=tel.meter_provider)
        try:
            yield uri, (parts.hostname, parts.port or 5672), tel
        finally:
            rmq._uninstrument()


def _name(prefix: str) -> str:
    return f"mx8.{prefix}.{uuid.uuid4().hex[:8]}"


def _secrets(uri: str) -> list:
    parts = urlsplit(uri)
    return [s for s in (parts.password, parts.path.lstrip("/")) if s]


def _assert_no_secrets(uri: str, tel, caplog=None) -> None:
    """MQ18: no password, virtual host, secret header or payload in spans, records, metrics or diagnostics."""
    text = json.dumps([[s.name, dict(s.attributes), [dict(e.attributes) for e in s.events]] for s in tel.spans()]
                      + [[r.body, dict(r.attributes or {})] for r in tel.records()]
                      + [[dict(p.attributes) for p in points] for _, _, points in tel.metrics().values()],
                      default=str)
    if caplog is not None:
        text += "\n".join(diag_lines(caplog))
    for secret in _secrets(uri) + ["mx8-secret-header", "mx8-secret-payload"]:
        assert secret not in text


def test_blocking_publish_and_basic_consume_callback(broker, caplog):
    """MQ2, MQ3, MQ5, MQ6, MQ7, MQ10, MQ16, MQ18: send span, automatic process span child of it, metrics."""
    uri, address, tel = broker
    connection = pika.BlockingConnection(pika.URLParameters(uri))
    try:
        channel = connection.channel()
        queue = channel.queue_declare(_name("blocking"), exclusive=True).method.queue
        headers = {"x-mx8-secret": "mx8-secret-header", "traceparent": "00-" + "1" * 32 + "-" + "2" * 16 + "-01"}
        tracer = tel.tracer_provider.get_tracer("app")
        with tracer.start_as_current_span("parent") as parent:
            token = context.attach(baggage.set_baggage("tenant", "t1"))
            channel.basic_publish("", queue, b"mx8-secret-payload",
                                  pika.BasicProperties(headers=headers, message_id="m-1", correlation_id="c-1"))
            context.detach(token)
        seen = {}

        def on_message(ch, method, properties, body):
            seen["span"] = trace.get_current_span()
            seen["baggage"] = baggage.get_baggage("tenant")
            seen["headers"] = sorted(properties.headers)
            ch.basic_ack(method.delivery_tag)
            ch.stop_consuming()

        channel.basic_consume(queue, on_message)
        connection.call_later(10, channel.stop_consuming)
        with caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
            channel.start_consuming()
    finally:
        connection.close()
    send, process = tel.spans()
    assert send.name == f"publish {queue}" and send.kind == SpanKind.PRODUCER  # owner ruling 2026-12-14
    assert send.parent.span_id == parent.get_span_context().span_id
    assert (send.attributes["server.address"], send.attributes["server.port"]) == address
    assert send.attributes["messaging.destination.name"] == queue
    assert process.kind == SpanKind.CONSUMER and process.parent.span_id == send.context.span_id
    assert [link.context.span_id for link in process.links] == [send.context.span_id]
    assert seen["span"].get_span_context().span_id == process.context.span_id
    assert seen["baggage"] == "t1" and seen["headers"] == ["baggage", "traceparent", "x-mx8-secret"]
    # An exclusive queue is temporary (seen by the queue_declare patch): out of the span name. Through the default
    # exchange the routing key (= the queue) stays the destination name, as semconv requires (MX14 H1).
    assert process.name == "process" and process.attributes["messaging.destination.temporary"] is True
    assert process.attributes["messaging.destination.name"] == queue
    assert process.attributes["messaging.message.id"] == "m-1"
    assert process.attributes["messaging.message.conversation_id"] == "c-1"
    assert headers["traceparent"].startswith("00-111")  # the application's map is untouched
    metrics = tel.metrics()
    assert {rmq.M_OPERATION_DURATION, rmq.M_SENT, rmq.M_CONSUMED, rmq.M_PROCESS_DURATION} <= set(metrics)
    _assert_no_secrets(uri, tel, caplog)


def test_blocking_consume_generator_process_failure_and_nack(broker):
    """MQ11, MQ12, MQ13: process() over consume(); a nack then a failure: settlement attributes, ERROR, record."""
    uri, _, tel = broker
    connection = pika.BlockingConnection(pika.URLParameters(uri))
    try:
        channel = connection.channel()
        queue = channel.queue_declare(_name("generator"), durable=True).method.queue
        try:
            channel.basic_publish("", queue, b"x")
            method, properties, _ = next(channel.consume(queue, inactivity_timeout=10))
            assert method is not None
            with pytest.raises(ValueError):
                with rmq.process(channel, method, properties):
                    channel.basic_nack(method.delivery_tag, requeue=False)
                    raise ValueError("handler failure")
            channel.cancel()
        finally:
            channel.queue_delete(queue)
    finally:
        connection.close()
    _, process = tel.spans()
    assert process.name == f"process {queue}"
    assert process.status.status_code == StatusCode.ERROR and process.attributes["error.type"] == "ValueError"
    assert process.attributes["otelhelper.messaging.settlement"] == "nack"
    assert process.attributes["otelhelper.messaging.requeue"] is False
    (record,) = tel.records()
    assert record.body == "handler failure" and record.span_id == process.context.span_id


def test_blocking_confirm_nack_is_broker_nack(broker):
    """MQ11, design MQ-D24: a reject-publish queue nacks the confirm; the send span is ERROR broker-nack."""
    uri, _, tel = broker
    connection = pika.BlockingConnection(pika.URLParameters(uri))
    try:
        channel = connection.channel()
        queue = channel.queue_declare(_name("reject"), exclusive=True,
                                      arguments={"x-max-length": 0, "x-overflow": "reject-publish"}).method.queue
        channel.confirm_delivery()
        with pytest.raises(pika.exceptions.NackError):
            channel.basic_publish("", queue, b"x")
    finally:
        connection.close()
    (send,) = tel.spans()
    assert send.status.status_code == StatusCode.ERROR and not send.status.description
    assert send.attributes["error.type"] == "broker-nack" and tel.records() == []


def test_select_connection_publish_and_callback(broker):
    """MQ2, MQ5, design MQ-D3: SelectConnection goes through the pika.channel.Channel patches; a server-named
    exclusive queue is anonymous and temporary, out of the name."""
    uri, _, tel = broker
    seen: dict = {}

    def on_message(channel, method, properties, body):
        seen["span"] = trace.get_current_span()
        channel.basic_ack(method.delivery_tag)
        channel.connection.close()

    def on_declared(channel, frame):
        seen["queue"] = frame.method.queue
        channel.basic_consume(frame.method.queue, on_message)
        channel.basic_publish("", frame.method.queue, b"x", pika.BasicProperties(headers={"x-app": "1"}))

    def on_channel(channel):
        channel.queue_declare("", exclusive=True, callback=lambda frame: on_declared(channel, frame))

    connection = pika.SelectConnection(pika.URLParameters(uri),
                                       on_open_callback=lambda c: c.channel(on_open_callback=on_channel),
                                       on_open_error_callback=lambda c, e: c.ioloop.stop(),
                                       on_close_callback=lambda c, e: c.ioloop.stop())
    connection.ioloop.call_later(10, connection.ioloop.stop)
    connection.ioloop.start()
    send, process = tel.spans()
    assert send.name == "publish amq.default" and send.attributes["messaging.destination.name"] == seen["queue"]
    assert process.name == "process" and process.parent.span_id == send.context.span_id
    assert process.attributes["messaging.destination.anonymous"] is True
    assert process.attributes["messaging.destination.temporary"] is True
    assert seen["span"].get_span_context().span_id == process.context.span_id


def test_aio_pika_publish_consume_iterator_and_nack(broker):
    """MQ2, MQ6, MQ7, MQ11, MQ13, design MQ-D24: aio-pika send spans with confirms, the Queue.consume callback,
    queue.iterator() with process(), nack, and the DeliveryError nack."""
    aio_pika = pytest.importorskip("aio_pika")
    uri, address, tel = broker

    async def run() -> dict:
        seen: dict = {}
        connection = await aio_pika.connect(uri)
        try:
            channel = await connection.channel()
            queue = await channel.declare_queue(_name("aio"), exclusive=True)
            done = asyncio.Event()

            async def on_message(message):
                seen["span"] = trace.get_current_span()
                await message.nack(requeue=False)
                done.set()

            await queue.consume(on_message)
            await channel.default_exchange.publish(aio_pika.Message(b"x", message_id="m-1"), routing_key=queue.name)
            await asyncio.wait_for(done.wait(), 10)
            seen["queue"] = queue.name

            second = await channel.declare_queue(_name("iter"), durable=True)
            await channel.default_exchange.publish(aio_pika.Message(b"y"), routing_key=second.name)
            iterator = second.iterator()
            message = await asyncio.wait_for(iterator.__anext__(), 10)
            async with rmq.process(message) as span:
                seen["iter_span"] = span
                await message.ack()
            await iterator.close()
            await second.delete()

            reject = await channel.declare_queue(_name("reject"), exclusive=True,
                                                 arguments={"x-max-length": 0, "x-overflow": "reject-publish"})
            with pytest.raises(aio_pika.exceptions.DeliveryError):
                await channel.default_exchange.publish(aio_pika.Message(b"z"), routing_key=reject.name)
        finally:
            await connection.close()
        return seen

    seen = asyncio.run(run())
    spans = tel.spans()
    names = [s.name for s in spans]
    # owner ruling 2026-12-14: on the default exchange the routing key (the named queue) is the template
    assert sum(name.startswith("publish ") for name in names) == 3 and "publish amq.default" not in names
    assert f"publish {seen['queue']}" in names
    first_process = next(s for s in spans if s.kind == SpanKind.CONSUMER
                         and s.attributes.get("otelhelper.messaging.settlement"))
    assert first_process.name == "process" and first_process.attributes["messaging.destination.temporary"] is True
    assert first_process.attributes["otelhelper.messaging.settlement"] == "nack"
    assert first_process.status.status_code == StatusCode.UNSET
    assert seen["span"].get_span_context().span_id == first_process.context.span_id
    assert (first_process.attributes["server.address"], first_process.attributes["server.port"]) == address
    iter_span = next(s for s in spans if s.context.span_id == seen["iter_span"].get_span_context().span_id)
    assert iter_span.name.startswith("process mx8.iter.")
    nacked = [s for s in spans if s.attributes.get("error.type") == "broker-nack"]
    assert len(nacked) == 1 and nacked[0].kind == SpanKind.PRODUCER
    _assert_no_secrets(uri, tel)


def test_queue_depth_gauge_against_the_broker(broker, caplog):
    """MQ14, design MQ-D13: the ready count of a named queue; a missing queue has no point and one line."""
    uri, _, tel = broker
    queue = _name("depth")
    admin = pika.BlockingConnection(pika.URLParameters(uri))
    try:
        channel = admin.channel()
        channel.queue_declare(queue, durable=True)
        channel.confirm_delivery()
        for _ in range(2):
            channel.basic_publish("", queue, b"x")
        gauge = rmq.register_queue_depth(uri, [queue, "mx8.missing"], meter_provider=tel.meter_provider)
        try:
            with caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
                points = tel.metrics()[rmq.M_QUEUE_MESSAGES][2]
                tel.metrics()
            (point,) = points
            assert point.value == 2 and point.attributes["otelhelper.rabbitmq.queue.name"] == queue
            assert point.attributes["otelhelper.rabbitmq.vhost.name"] == (urlsplit(uri).path.lstrip("/") or "/")
            missing = [line for line in diag_lines(caplog) if "mx8.missing" in line]
            assert len(missing) == 1 and "missing queue" in missing[0]
            assert all(secret not in line for line in diag_lines(caplog) for secret in _secrets(uri))
        finally:
            gauge.unregister()
        channel.queue_delete(queue)
    finally:
        admin.close()
