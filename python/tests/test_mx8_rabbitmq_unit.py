"""specs/messaging-instrumentation MX8: the [rabbitmq] extra without a broker.

The span, metric, record, outbox, settlement and gauge rules on fakes of the client objects, and the patch
wrappers over fake originals; the real pika / aio-pika classes are only patched and restored (the broker tests,
tests/test_mx8_rabbitmq_server.py, and the amqp_message parity cases run them).
"""

from __future__ import annotations

import asyncio
import logging
import re
import sys
import threading
import time
import types
from pathlib import Path

import pytest
from opentelemetry import baggage, context, propagate, trace
from opentelemetry.propagate import set_global_textmap
from opentelemetry.propagators.composite import CompositePropagator
from opentelemetry.trace import INVALID_SPAN_CONTEXT, Link, SpanContext, SpanKind, StatusCode, TraceFlags

pika = pytest.importorskip("pika")

from rabbitmq_telemetry import RECORD_LOGGER, SCOPE, Telemetry, diag_lines  # noqa: E402
from staffops_otel_helper import _scope  # noqa: E402
from staffops_otel_helper.ext import rabbitmq as rmq  # noqa: E402

_PY = Path(__file__).resolve().parents[1]


class Obj:
    """A weakly referenceable stand-in for a client object."""

    def __init__(self, **kw) -> None:
        self.__dict__.update(kw)


def _channel(host: str = "broker.example.com", port: int = 5672) -> Obj:
    return Obj(connection=Obj(params=Obj(host=host, port=port, virtual_host="secret-vhost")))


def _headers(tracer, name: str = "producer", bag: str | None = "parity=1") -> tuple[dict, object]:
    ctx = context.get_current()
    if bag:
        key, value = bag.split("=")
        ctx = baggage.set_baggage(key, value, ctx)
    span = tracer.start_span(name, context=ctx)
    carrier: dict = {}
    propagate.inject(carrier, context=trace.set_span_in_context(span, ctx))
    span.end()
    return carrier, span


class HandlerError(Exception):
    __otel_error_type__ = "parity.handler_error"


@pytest.fixture
def tel():
    with Telemetry() as t:
        assert rmq.instrument_rabbitmq(tracer_provider=t.tracer_provider, meter_provider=t.meter_provider)
        yield t
    rmq._uninstrument()


def _delivery(channel: Obj, *, exchange="orders", routing_key="orders.created", tag=7, consumer_tag="ctag",
              headers=None, message_id="m-1", correlation_id="c-1"):
    method = Obj(exchange=exchange, routing_key=routing_key, delivery_tag=tag, consumer_tag=consumer_tag)
    props = Obj(headers=headers, message_id=message_id, correlation_id=correlation_id)
    return channel, method, props


# ── constants and pure helpers ────────────────────────────────────────────

def test_semconv_keys_and_names_are_pinned():
    """MQ3, MQ10, MQ14, MQ16, design MQ-D4: v1.45 keys as local constants, the scope and the schema URL."""
    assert (rmq.K_SYSTEM, rmq.K_OPERATION_NAME, rmq.K_OPERATION_TYPE) == (
        "messaging.system.name", "messaging.operation.name", "messaging.operation.type")
    assert (rmq.K_DESTINATION_NAME, rmq.K_DESTINATION_TEMPLATE, rmq.K_DESTINATION_ANONYMOUS,
            rmq.K_DESTINATION_TEMPORARY) == ("messaging.destination.name", "messaging.destination.template",
                                             "messaging.destination.anonymous", "messaging.destination.temporary")
    assert (rmq.K_MESSAGE_ID, rmq.K_CONVERSATION_ID, rmq.K_ROUTING_KEY, rmq.K_DELIVERY_TAG) == (
        "messaging.message.id", "messaging.message.conversation_id", "rabbitmq.destination.routing_key",
        "rabbitmq.message.delivery_tag")
    assert (rmq.M_OPERATION_DURATION, rmq.M_SENT, rmq.M_CONSUMED, rmq.M_PROCESS_DURATION, rmq.M_QUEUE_MESSAGES) == (
        "messaging.client.operation.duration", "messaging.client.sent.messages",
        "messaging.client.consumed.messages", "messaging.process.duration", "otelhelper.rabbitmq.queue.messages")
    assert (rmq.K_SETTLEMENT, rmq.K_REQUEUE, rmq.K_GAUGE_QUEUE, rmq.K_GAUGE_VHOST) == (
        "otelhelper.messaging.settlement", "otelhelper.messaging.requeue", "otelhelper.rabbitmq.queue.name",
        "otelhelper.rabbitmq.vhost.name")
    assert SCOPE == rmq.SCOPE == _scope.RABBITMQ
    assert _scope.RECORD_LOGGERS[RECORD_LOGGER] == SCOPE
    assert _scope.SCHEMA_URL == "https://opentelemetry.io/schemas/1.45.0"
    assert rmq.BUCKETS == (0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1.0, 2.5, 5.0, 7.5, 10.0)


def test_extra_range_matches_supported_and_ci_floors():
    """MQ1, design MQ-D3: [rabbitmq] holds pika only (not in "all"); the range is SUPPORTED_PIKA; CI floors."""
    text = (_PY / "pyproject.toml").read_text(encoding="utf-8")
    extra = re.search(r'^rabbitmq = \["pika>=(\d+)\.(\d+),<(\d+)\.(\d+)"\]$', text, re.M)
    assert extra, "pyproject.toml has the rabbitmq extra"
    low, cap = (int(extra[1]), int(extra[2])), (int(extra[3]), int(extra[4]))
    assert rmq.SUPPORTED_PIKA == (low, (cap[0], cap[1] - 1))
    assert "rabbitmq" not in re.search(r'^all = (.*)$', text, re.M)[1]
    lower = (_PY / "ci" / "lower.txt").read_text(encoding="utf-8").splitlines()
    assert f"pika=={low[0]}.{low[1]}.0" in lower
    aio_low, aio_high = rmq.SUPPORTED_AIO_PIKA
    assert f"aio-pika=={aio_low[0]}.{aio_low[1]}.0" in lower
    drivers = (_PY / "ci" / "test-drivers.txt").read_text(encoding="utf-8").splitlines()
    assert f"aio-pika>={aio_low[0]}.{aio_low[1]},<{aio_high[0]}.{aio_high[1] + 1}" in drivers


@pytest.mark.parametrize(("exchange", "key", "expected"), [
    ("orders", "created", "orders:created"), ("orders", "", "orders"), ("", "q", "q"), ("", "", "amq.default")])
def test_send_destination(exchange, key, expected):
    """MQ5: {exchange}:{routing key}, else the one set, else amq.default."""
    assert rmq.send_destination(exchange, key) == expected


@pytest.mark.parametrize(("args", "expected"), [
    (("ex", "rk", "q", "q"), "ex:rk:q"), (("ex", "q", "q", "q"), "ex:q"), (("", "q", "q", "q"), "q"),
    (("ex", "rk", "amq.gen-1", ""), "ex:rk"), (("", "", "", ""), ""),
    (("", "amq.gen-1", "amq.gen-1", ""), "amq.gen-1"), (("", "reply", "reply", ""), "reply"),
    (("ex", "amq.gen-1", "amq.gen-1", ""), "ex:amq.gen-1")])
def test_process_destination(args, expected):
    """MQ5, MX14 H1: empty parts left out; the routing key left out only when it equals the queue part emitted,
    so a reply to an anonymous or temporary queue on the default exchange keeps a destination name."""
    assert rmq.process_destination(*args) == expected


@pytest.mark.parametrize(("exchange", "key", "expected"), [
    ("orders", "orders.created", "orders"), ("orders", "", "orders"), ("", "jobs", "jobs"),
    ("", "", "amq.default"), ("", "amq.gen-JzTY20BRgKO", "amq.default"),
    ("", "amq.rabbitmq.reply-to", "amq.default"), ("", "amq.rabbitmq.reply-to.g1h2AA.v1", "amq.default"),
    ("", "amq.genuine", "amq.genuine")])
def test_default_send_template_owner_ruling(exchange, key, expected):
    """MQ5, owner ruling 2026-12-14: the default exchange uses the routing key (the target queue) as template,
    except an empty, server-named or direct reply-to key; another exchange is its own template."""
    assert rmq.default_send_template(exchange, key) == expected


def test_metric_destination_never_the_routing_key():
    """MQ10, design MQ-D14 (corrected 2026-12-12 MX6): the template, else the exchange, else amq.default."""
    assert rmq.metric_destination("orders.billing", "orders") == "orders.billing"
    assert rmq.metric_destination(None, "orders") == "orders"
    assert rmq.metric_destination(None, "") == "amq.default"


def _exc(name: str, module: str, base=Exception, **attrs):
    cls = type(name, (base,), {"__module__": module})
    exc = cls(*attrs.pop("args", ()))
    for k, v in attrs.items():
        setattr(exc, k, v)
    return exc


def test_send_error_type_maps_a_basic_return_to_no_route():
    """MQ11, design MQ-D11: a mandatory message returned by the broker (Basic.Return 312) is no-route, read from
    pika UnroutableError.messages[0].method.reply_code and aiormq PublishError.message.delivery.reply_code."""
    unroutable = _exc("UnroutableError", "pika.exceptions")
    unroutable.messages = [Obj(method=Obj(reply_code=312))]
    assert rmq.send_error_type(unroutable) == "no-route"
    delivery = type("DeliveryError", (Exception,), {"__module__": "aiormq.exceptions"})
    publish_error = type("PublishError", (delivery,), {"__module__": "aiormq.exceptions"})("NO_ROUTE", "rk")
    publish_error.message = Obj(delivery=Obj(reply_code=312))
    publish_error.frame = types.new_class("Return")()
    assert rmq.send_error_type(publish_error) == "no-route"
    empty = _exc("UnroutableError", "pika.exceptions")
    empty.messages = []
    assert rmq.send_error_type(empty) == "pika.exceptions.UnroutableError"
    odd = _exc("UnroutableError", "pika.exceptions")
    odd.messages = [Obj(method=Obj(reply_code=True))]
    assert rmq.send_error_type(odd) == "pika.exceptions.UnroutableError"
    hostile = _exc("UnroutableError", "pika.exceptions")
    type(hostile).messages = property(lambda self: (_ for _ in ()).throw(RuntimeError()))
    assert rmq.send_error_type(hostile) == "pika.exceptions.UnroutableError"


def test_send_error_type_mapping():
    """MQ11, design MQ-D11: broker-nack for a confirm nack, the AMQP reply name, else the D15 type."""
    assert rmq.send_error_type(_exc("NackError", "pika.exceptions")) == "broker-nack"
    nack = types.new_class("Nack")
    delivery = type("DeliveryError", (Exception,), {"__module__": "aiormq.exceptions"})
    err = delivery()
    err.frame = nack()
    assert rmq.send_error_type(err) == "broker-nack"
    returned = delivery()
    returned.frame = types.new_class("Return")()
    assert rmq.send_error_type(returned) == "aiormq.exceptions.DeliveryError"
    assert rmq.send_error_type(_exc("ChannelClosedByBroker", "pika.exceptions", args=(404, "x"))) == "not-found"
    assert rmq.send_error_type(_exc("ConnectionClosedByBroker", "pika.exceptions", args=(320, "x"))) == \
        "connection-forced"
    assert rmq.send_error_type(_exc("ChannelNotFoundEntity", "aiormq.exceptions", args=("text",))) == "not-found"
    assert rmq.send_error_type(_exc("ChannelClosed", "aiormq.exceptions", args=(406, "t"))) == "precondition-failed"
    assert rmq.send_error_type(_exc("ChannelClosed", "pika.exceptions", args=(999, "t"))) == \
        "pika.exceptions.ChannelClosed"
    assert rmq.send_error_type(ValueError("boom")) == "ValueError"
    outer = RuntimeError("wrapped")
    outer.__cause__ = _exc("ChannelClosedByBroker", "pika.exceptions", args=(403, "x"))
    assert rmq.send_error_type(outer) == "access-refused"
    other = _exc("Foreign", "foreign.module", args=(404,))
    assert rmq.send_error_type(other) == "foreign.module.Foreign"
    hostile = _exc("Hostile", "pika.exceptions")
    type(hostile).reply_code = property(lambda self: (_ for _ in ()).throw(RuntimeError()))
    assert rmq.send_error_type(hostile) == "pika.exceptions.Hostile"


def test_send_error_type_closed_channel_is_channel_error():
    """MQ11, MX14 M1: a publish on a channel the client closed or in a wrong state is channel-error (pika
    ChannelClosedByClient carries 200, a normal close, not a failure code), subclasses and chains included."""
    by_client = _exc("ChannelClosedByClient", "pika.exceptions", args=(200, "Normal shutdown"))
    assert rmq.send_error_type(by_client) == "channel-error"
    assert rmq.send_error_type(_exc("ChannelWrongStateError", "pika.exceptions", args=("Channel is closed.",))) \
        == "channel-error"
    invalid = _exc("ChannelInvalidStateError", "aiormq.exceptions", args=("writer is None",))
    assert rmq.send_error_type(invalid) == "channel-error"
    sub = type("Sub", (type(invalid),), {"__module__": "aio_pika.exceptions"})("closed")
    assert rmq.send_error_type(sub) == "channel-error"
    outer = RuntimeError("wrapped")
    outer.__context__ = by_client
    assert rmq.send_error_type(outer) == "channel-error"
    foreign = _exc("ChannelWrongStateError", "foreign.module")
    assert rmq.send_error_type(foreign) == "foreign.module.ChannelWrongStateError"
    assert rmq.send_error_type(_exc("ChannelClosedByBroker", "pika.exceptions", args=(406, "x"))) == \
        "precondition-failed"


def test_publish_on_a_closed_channel_ends_channel_error(tel):
    """MQ11, MX14 M1: the send span of a publish on a closed pika channel is ERROR channel-error."""
    def original(self, *args, **kwargs):
        raise _exc("ChannelWrongStateError", "pika.exceptions", args=("Channel is closed.",))

    with pytest.raises(Exception, match="Channel is closed"):
        rmq._wrap_blocking_publish(original)(_channel(), "", "jobs", b"x")
    (span,) = tel.spans()
    assert span.status.status_code == StatusCode.ERROR and span.attributes["error.type"] == "channel-error"
    assert _send_points(tel)[rmq.M_SENT] == [{
        "messaging.system.name": "rabbitmq", "messaging.operation.name": "publish",
        "messaging.destination.template": "jobs", "error.type": "channel-error",
        "server.address": "broker.example.com", "server.port": 5672}]


def test_default_exchange_template_on_spans_and_metrics(tel):
    """MQ5, MQ10, owner ruling 2026-12-14: the routing key names the span and the metric template on the default
    exchange; amq.gen-* and reply-to keep amq.default; the application's template wins."""
    publish = rmq._wrap_blocking_publish(lambda self, *a, **k: None)
    publish(_channel(), "", "jobs", b"x")
    publish(_channel(), "", "amq.rabbitmq.reply-to", b"x")
    with rmq.send_template("jobs.{tenant}"):
        publish(_channel(), "", "jobs", b"x")
    assert [s.name for s in tel.spans()] == ["publish jobs", "publish amq.default", "publish jobs.{tenant}"]
    assert sorted(p["messaging.destination.template"] for p in _send_points(tel)[rmq.M_SENT]) == [
        "amq.default", "jobs", "jobs.{tenant}"]


def test_instrument_descriptions_are_the_semconv_briefs(tel):
    """MQ10, MX14 L1: the four instruments carry the semconv v1.45 briefs."""
    with rmq.process(*_delivery(_channel()), queue="q"):
        pass
    rmq._wrap_blocking_publish(lambda self, *a, **k: None)(_channel(), "ex", "rk", b"x")
    metrics = tel.metrics()
    assert {name: metrics[name][1].description for name in metrics} == {
        rmq.M_OPERATION_DURATION: "Duration of messaging operation initiated by a producer or consumer client.",
        rmq.M_SENT: "Number of messages producer attempted to send to the broker.",
        rmq.M_CONSUMED: "Number of messages that were delivered to the application.",
        rmq.M_PROCESS_DURATION: "Duration of processing operation."}


def test_module_documents_the_exported_message_ids():
    """MQ5, Q10, MX14 M2: the module and instrument_rabbitmq() warn that message_id / correlation_id are exported."""
    for doc in (rmq.__doc__, rmq.instrument_rabbitmq.__doc__):
        assert "message_id" in doc and "correlation_id" in doc and "business identifiers" in doc


def test_rate_limited_first_line_at_once_then_one_per_interval():
    """MQ8 (owner ruling 2026-12-12): the first occurrence at once, then one per interval with the count."""
    now = [0.0]
    limiter = rmq._RateLimited(300.0, clock=lambda: now[0])
    assert limiter.occur() == (1, True, True)
    assert limiter.occur() == (0, False, False)
    now[0] = 100.0
    assert limiter.occur() == (0, False, False)
    now[0] = 301.0
    assert limiter.occur() == (3, True, False)


def test_header_getter_accepts_str_and_bytes():
    """MQ6: str or bytes values; anything else is no value."""
    getter = rmq._HeaderGetter()
    carrier = {"a": "x", "b": b"y", "c": 3}
    assert getter.get(carrier, "a") == ["x"] and getter.get(carrier, "b") == ["y"]
    assert getter.get(carrier, "c") is None and getter.get(None, "a") is None
    assert sorted(getter.keys(carrier)) == ["a", "b", "c"] and getter.keys(None) == []


def test_inject_headers_replaces_propagation_keys_in_a_copy(tel):
    """MQ6: stale traceparent replaced, other headers kept, the caller's map untouched; none stays none."""
    tracer = tel.tracer_provider.get_tracer("t")
    span = tracer.start_span("s")
    original = {"traceparent": "00-11111111111111111111111111111111-2222222222222222-01", "x-app": "1"}
    out = rmq.inject_headers(trace.set_span_in_context(span), original)
    assert out["x-app"] == "1" and out["traceparent"].split("-")[2] == format(span.get_span_context().span_id, "016x")
    assert original["traceparent"].startswith("00-1111")
    set_global_textmap(CompositePropagator([]))
    assert rmq.inject_headers(context.get_current(), None) is None
    assert rmq.inject_headers(context.get_current(), {"traceparent": "x"}) == {"traceparent": "x"}


# ── outbox, send links, template ──────────────────────────────────────────

def test_store_context_and_outbox_valid(tel):
    """MQ8, design MQ-D9: the stored map; send child of it, relay link, stored baggage injected."""
    tracer = tel.tracer_provider.get_tracer("app")
    with tracer.start_as_current_span("business"):
        ctx = baggage.set_baggage("tenant", "t1")
        token = context.attach(ctx)
        stored = rmq.store_context()
        context.detach(token)
    assert set(stored) == {"traceparent", "baggage"}
    with tracer.start_as_current_span("relay") as relay:
        with rmq.outbox(stored) as scope:
            assert scope.stored is not None and scope.baggage == {"tenant": "t1"}
            assert scope.relay == relay.get_span_context()
    with pytest.raises(TypeError):
        rmq.outbox([("traceparent", "x")])


@pytest.mark.parametrize(("stored", "reason"), [
    ({"baggage": "parity=stored"}, "missing traceparent"),
    ({"traceparent": "00-parity-not-a-traceparent-01", "baggage": "parity=stored"}, "malformed traceparent")])
def test_outbox_invalid_map_one_line_per_reason(monkeypatch, caplog, stored, reason):
    """MQ8: one line at once, then one per 5 minutes with the count; never the map's values."""
    monkeypatch.setattr(rmq, "_outbox_reasons", {r: rmq._RateLimited(300.0) for r in rmq._outbox_reasons})
    with caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
        for _ in range(3):
            with rmq.outbox(stored) as scope:
                assert scope.stored is None and scope.baggage == {"parity": "stored"}
    lines = diag_lines(caplog)
    assert len(lines) == 1 and reason in lines[0] and "(first occurrence)" in lines[0]
    assert "since the last line" not in lines[0]
    assert "parity=stored" not in lines[0] and "not-a-traceparent" not in lines[0]


def test_outbox_later_lines_carry_the_count(monkeypatch, caplog):
    """MQ8 (owner ruling 2026-12-12): after the first line, one per interval with the count since the last line."""
    now = [0.0]
    monkeypatch.setattr(rmq, "_outbox_reasons", {r: rmq._RateLimited(300.0, clock=lambda: now[0])
                                                 for r in rmq._outbox_reasons})
    with caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
        for when in (0.0, 10.0, 20.0, 400.0):
            now[0] = when
            with rmq.outbox({"baggage": "parity=stored"}):
                pass
    lines = diag_lines(caplog)
    assert len(lines) == 2
    assert "(first occurrence)" in lines[0] and "(3 since the last line)" in lines[1]


def test_outbox_without_traceparent_propagator_writes_no_line(monkeypatch, caplog):
    """MQ8, design MQ-D9: OTEL_PROPAGATORS=none reads no traceparent, so no line."""
    monkeypatch.setattr(rmq, "_outbox_reasons", {r: rmq._RateLimited(300.0) for r in rmq._outbox_reasons})
    set_global_textmap(CompositePropagator([]))
    with caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
        with rmq.outbox({}):
            pass
    assert diag_lines(caplog) == []


def test_send_links_and_template_scopes():
    """MQ9, MQ3: links accumulate, invalid ones dropped; the template is validated (R8)."""
    valid = SpanContext(1, 2, is_remote=True, trace_flags=TraceFlags(TraceFlags.SAMPLED))
    other = SpanContext(3, 4, is_remote=True)
    with rmq.send_links(valid, INVALID_SPAN_CONTEXT, "junk"):
        with rmq.send_links(Link(other)) as links:
            assert [link.context for link in links] == [valid, other]
    assert rmq._SEND_LINKS.get() == ()
    with rmq.send_template("orders.{region}") as template:
        assert template == "orders.{region}"
    with pytest.raises(TypeError):
        rmq.send_template(3)
    with pytest.raises(ValueError):
        rmq.send_template("")


def test_var_scope_async_and_foreign_exit():
    scope = rmq._VarScope(rmq._SEND_TEMPLATE, "t")

    async def run() -> None:
        async with scope as value:
            assert value == "t" and rmq._SEND_TEMPLATE.get() == "t"

    asyncio.run(run())
    other = rmq._VarScope(rmq._SEND_TEMPLATE, "u")
    other.__enter__()
    assert rmq._SEND_TEMPLATE.get() == "u"
    other.__exit__(None, None, None)
    other.__exit__(None, None, None)  # twice: no error


# ── send spans through the pika wrappers ──────────────────────────────────

def _send_points(tel) -> dict:
    metrics = tel.metrics()
    return {name: [dict(p.attributes) for p in metrics[name][2]] for name in (rmq.M_OPERATION_DURATION, rmq.M_SENT)
            if name in metrics}


def test_blocking_publish_span_headers_and_metrics(tel):
    """MQ2, MQ3, MQ5, MQ6, MQ10, MQ16: one PRODUCER span, injected copy, ids, configured address, metrics."""
    calls = []

    def original(self, exchange, routing_key, body, properties=None, mandatory=False):
        calls.append((exchange, routing_key, properties))

    publish = rmq._wrap_blocking_publish(original)
    channel = Obj(_impl=None, connection=_channel().connection)
    headers = {"x-app": "1", "traceparent": "00-11111111111111111111111111111111-2222222222222222-01"}
    props = pika.BasicProperties(headers=headers, message_id="m-1", correlation_id="c-1")
    app = tel.tracer_provider.get_tracer("app")
    with app.start_as_current_span("parent") as parent:
        token = context.attach(baggage.set_baggage("parity", "1"))
        publish(channel, "orders", "orders.created", b"body", props)
        context.detach(token)
    (span,) = tel.spans()
    assert span.name == "publish orders" and span.kind == SpanKind.PRODUCER
    assert span.parent.span_id == parent.get_span_context().span_id
    assert span.instrumentation_scope.schema_url == "https://opentelemetry.io/schemas/1.45.0"
    attrs = dict(span.attributes)
    assert attrs == {"messaging.system.name": "rabbitmq", "messaging.operation.name": "publish",
                     "messaging.operation.type": "send", "messaging.destination.name": "orders:orders.created",
                     "messaging.destination.template": "orders", "rabbitmq.destination.routing_key": "orders.created",
                     "messaging.message.id": "m-1", "messaging.message.conversation_id": "c-1",
                     "server.address": "broker.example.com", "server.port": 5672}
    sent = calls[0][2]
    assert sent is not props and props.headers is headers and headers["traceparent"].startswith("00-1111")
    assert sent.headers["x-app"] == "1" and sent.headers["baggage"] == "parity=1"
    assert format(span.context.span_id, "016x") in sent.headers["traceparent"]
    points = _send_points(tel)
    assert points[rmq.M_OPERATION_DURATION] == [{
        "messaging.system.name": "rabbitmq", "messaging.operation.name": "publish",
        "messaging.operation.type": "send", "messaging.destination.template": "orders",
        "server.address": "broker.example.com", "server.port": 5672}]
    assert "messaging.operation.type" not in points[rmq.M_SENT][0]
    assert all("messaging.destination.name" not in p and "rabbitmq.destination.routing_key" not in p
               for ps in points.values() for p in ps)


def test_publish_without_properties_and_the_guarded_impl(tel):
    """MQ6, MQ17: no properties -> new BasicProperties; the impl publish inside the blocking one is not a span."""
    seen = []

    def impl_original(self, exchange, routing_key, body, properties=None, mandatory=False):
        seen.append(properties)

    impl_publish = rmq._wrap_impl_publish(impl_original)
    impl = _channel()

    def blocking_original(self, exchange, routing_key, body, properties=None, mandatory=False):
        impl_publish(impl, exchange, routing_key, body, properties=properties)

    rmq._wrap_blocking_publish(blocking_original)(Obj(connection=impl.connection), "", "jobs", b"x")
    (span,) = tel.spans()
    assert span.name == "publish jobs"  # owner ruling 2026-12-14: the default exchange's routing key
    assert dict(span.attributes)["messaging.destination.name"] == "jobs"
    assert dict(span.attributes)["messaging.destination.template"] == "jobs"
    assert isinstance(seen[0], pika.BasicProperties) and "traceparent" in seen[0].headers
    impl_publish(impl, "ex", "", b"x")  # a select-connection publish: a span of its own
    impl_publish(impl, "", "amq.gen-abc", b"x")  # a server-named queue keeps amq.default
    assert [s.name for s in tel.spans()] == ["publish jobs", "publish ex", "publish amq.default"]


@pytest.mark.parametrize(("error", "error_type"), [
    (type("NackError", (Exception,), {"__module__": "pika.exceptions"})(), "broker-nack"),
    (type("ChannelClosedByBroker", (Exception,), {"__module__": "pika.exceptions"})(404, "x"), "not-found")])
def test_publish_failure_marks_the_span_only(tel, error, error_type):
    """MQ11, MQ12, design MQ-D11: ERROR without description, error.type, no record; re-raised."""
    def original(self, *args, **kwargs):
        raise error

    with pytest.raises(type(error)):
        rmq._wrap_blocking_publish(original)(_channel(), "", "q", b"x")
    (span,) = tel.spans()
    assert span.status.status_code == StatusCode.ERROR and not span.status.description
    assert span.attributes["error.type"] == error_type and list(span.events) == []
    assert tel.records() == []
    assert _send_points(tel)[rmq.M_SENT][0]["error.type"] == error_type


def test_publish_cancellation_is_not_an_error(tel):
    """MQ11, D15: the caller's cancellation leaves the send span Unset."""
    def original(self, *args, **kwargs):
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        rmq._wrap_blocking_publish(original)(_channel(), "ex", "rk", b"x")
    (span,) = tel.spans()
    assert span.status.status_code == StatusCode.UNSET and "error.type" not in span.attributes


def test_publish_outbox_send_links_and_template(tel):
    """MQ8, MQ9, MQ3: under the stored context, relay link, then the send links; the template names it."""
    carrier: dict = {}
    stored_ctx = SpanContext(0x0AF7651916CD43DD8448EB211C80319C, 0xB7AD6B7169203331, is_remote=True,
                             trace_flags=TraceFlags(TraceFlags.SAMPLED))
    propagate.inject(carrier, context=baggage.set_baggage(
        "parity", "stored", trace.set_span_in_context(trace.NonRecordingSpan(stored_ctx))))
    extra = SpanContext(5, 6, is_remote=True)
    sent = []
    publish = rmq._wrap_blocking_publish(lambda self, *a, **k: sent.append(k.get("properties", a[3] if len(a) > 3
                                                                                   else None)))
    app = tel.tracer_provider.get_tracer("app")
    with app.start_as_current_span("relay") as relay:
        with rmq.send_links(extra), rmq.send_template("orders.{id}"), rmq.outbox(carrier):
            publish(_channel(), "orders", "o.1", b"x")
    (span,) = tel.spans()
    assert span.parent.span_id == stored_ctx.span_id and span.name == "publish orders.{id}"
    assert [link.context.span_id for link in span.links] == [relay.get_span_context().span_id, extra.span_id]
    assert sent[0].headers["baggage"] == "parity=stored"


def test_publish_passes_through_when_not_instrumented_or_contrib_active(tel, monkeypatch, caplog):
    """MQ1, MQ17: no span without the entry point; contrib active -> no span, one line."""
    calls = []
    publish = rmq._wrap_blocking_publish(lambda self, *a, **k: calls.append(a))
    instrumentor = type("PikaInstrumentor", (), {})
    instrumentor._instance = Obj(_is_instrumented_by_opentelemetry=True)
    monkeypatch.setitem(sys.modules, "opentelemetry.instrumentation.pika",
                        types.SimpleNamespace(PikaInstrumentor=instrumentor))
    with caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
        publish(_channel(), "ex", "rk", b"x")
        publish(_channel(), "ex", "rk", b"x")
    assert tel.spans() == [] and len(calls) == 2
    assert len([line for line in diag_lines(caplog) if "PikaInstrumentor" in line]) == 1
    monkeypatch.delitem(sys.modules, "opentelemetry.instrumentation.pika")
    rmq._settings[0] = None
    publish(_channel(), "ex", "rk", b"x")
    assert tel.spans() == []


def test_publish_contained_failure_publishes_anyway(tel, monkeypatch, caplog):
    """D16: a failure of the helper's own code never costs the publish."""
    monkeypatch.setattr(rmq, "_start_send", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("bug")))
    calls = []
    with caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
        rmq._wrap_blocking_publish(lambda self, *a, **k: calls.append(a))(_channel(), "ex", "rk", b"x")
    assert calls and any("send span was not started" in line for line in diag_lines(caplog))


def test_send_finish_is_idempotent_and_contained(tel, monkeypatch, caplog):
    settings = rmq._current_settings()
    send, _ = rmq._start_send(settings, "ex", "rk", None, None, None, None)
    send.finish(None)
    send.finish(ValueError())
    (span,) = tel.spans()
    assert span.status.status_code == StatusCode.UNSET and "server.address" not in span.attributes
    send2, _ = rmq._start_send(settings, "ex", "rk", None, None, None, ("h", None))
    monkeypatch.setattr(settings, "instruments", lambda: (_ for _ in ()).throw(RuntimeError()))
    with caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
        send2.finish(None)
    assert any("send span or point" in line for line in diag_lines(caplog))


# ── process spans ─────────────────────────────────────────────────────────

def test_process_child_link_baggage_and_metrics(tel):
    """MQ2, MQ5, MQ6, MQ7, MQ10: child of the creation context, a link to it and to the ambient span, baggage."""
    producer = tel.tracer_provider.get_tracer("producer")
    headers, created = _headers(producer)
    channel, method, props = _delivery(_channel(), headers=headers)
    rmq._remember(rmq._tags, channel, "ctag", ("orders.billing", False, False))
    seen = {}
    consumer = tel.tracer_provider.get_tracer("app").start_span("consumer")
    with trace.use_span(consumer, end_on_exit=True):
        with rmq.process(channel, method, props, b"body") as span:
            seen["baggage"] = baggage.get_baggage("parity")
            seen["current"] = trace.get_current_span() is span
    (span,) = tel.spans()
    assert span.name == "process orders.billing" and span.kind == SpanKind.CONSUMER
    assert span.parent.span_id == created.get_span_context().span_id
    assert [link.context.span_id for link in span.links] == [created.get_span_context().span_id,
                                                              consumer.get_span_context().span_id]
    assert seen == {"baggage": "1", "current": True}
    attrs = dict(span.attributes)
    assert attrs["messaging.destination.name"] == "orders:orders.created:orders.billing"
    assert attrs["messaging.destination.template"] == "orders.billing"
    assert attrs["rabbitmq.message.delivery_tag"] == 7 and attrs["messaging.message.id"] == "m-1"
    assert attrs["server.address"] == "broker.example.com" and attrs["server.port"] == 5672
    metrics = tel.metrics()
    consumed = [dict(p.attributes) for p in metrics[rmq.M_CONSUMED][2]]
    assert consumed == [{"messaging.system.name": "rabbitmq", "messaging.operation.name": "process",
                         "messaging.destination.template": "orders.billing",
                         "server.address": "broker.example.com", "server.port": 5672}]
    assert metrics[rmq.M_PROCESS_DURATION][2][0].count == 1


def test_process_link_only_and_no_creation_context(tel):
    """MQ7: link-only (parent = ambient or root, link to the creation context); without one, no link."""
    headers, created = _headers(tel.tracer_provider.get_tracer("p"), bag=None)
    channel, method, props = _delivery(_channel(), headers=headers)
    with rmq.process(channel, method, props, queue="q", link_only=True):
        pass
    with rmq.process(*_delivery(_channel(), headers={"traceparent": "garbage"}), queue="q"):
        pass
    first, second = tel.spans()
    assert first.parent is None and [link.context.span_id for link in first.links] == [
        created.get_span_context().span_id]
    assert second.parent is None and list(second.links) == []


def test_process_extra_links_and_instrumentation_link_only(tel):
    """MQ9, MQ7: extra links added at start, invalid dropped; the instrumentation's link_only default."""
    rmq._uninstrument()
    assert rmq.instrument_rabbitmq(link_only=True, tracer_provider=tel.tracer_provider,
                                   meter_provider=tel.meter_provider)
    headers, created = _headers(tel.tracer_provider.get_tracer("p"), bag=None)
    extra = SpanContext(7, 8, is_remote=True)
    with rmq.process(*_delivery(_channel(), headers=headers), queue="q", links=[extra, INVALID_SPAN_CONTEXT]):
        pass
    (span,) = tel.spans()
    assert span.parent is None
    assert [link.context.span_id for link in span.links] == [created.get_span_context().span_id, 8]


def test_process_failure_record_and_status(tel):
    """MQ11, MQ12: ERROR without description, D15 type, one record in the span's context, no event."""
    channel, method, props = _delivery(_channel(), headers={})
    with pytest.raises(HandlerError):
        with rmq.process(channel, method, props, queue="orders.billing"):
            raise HandlerError("parity handler failure")
    (span,) = tel.spans()
    assert span.status.status_code == StatusCode.ERROR and not span.status.description
    assert span.attributes["error.type"] == "parity.handler_error" and list(span.events) == []
    (record,) = tel.records()
    assert record.severity_text == "ERROR" and record.body == "parity handler failure"
    assert record.span_id == span.context.span_id
    attrs = dict(record.attributes)
    assert attrs["exception.message"] == "parity handler failure"
    assert attrs["messaging.system.name"] == "rabbitmq" and attrs["messaging.operation.name"] == "process"
    assert attrs["messaging.destination.name"] == "orders:orders.created:orders.billing"
    assert attrs["error.type"] == "parity.handler_error" and "exception.stacktrace" in attrs
    assert tel.record_scopes()[0][0] == SCOPE
    points = tel.metrics()[rmq.M_PROCESS_DURATION][2]
    assert dict(points[0].attributes)["error.type"] == "parity.handler_error"
    assert "error.type" not in dict(tel.metrics()[rmq.M_CONSUMED][2][0].attributes)


@pytest.mark.parametrize(("queue", "kwargs", "flag"), [
    ("amq.gen-JzTY20BRgKO", {}, "messaging.destination.anonymous"),
    ("rpc.reply.42", {"temporary": True}, "messaging.destination.temporary")])
def test_process_rpc_reply_keeps_the_destination_name(tel, queue, kwargs, flag):
    """MQ5, MQ12, MX14 H1: the RPC-reply pattern (default exchange, routing key == an anonymous or temporary
    queue): the queue part is dropped, the routing key stays, on the span and on the failure record; the span is
    plain ``process`` and the metric template ``amq.default``."""
    channel, method, props = _delivery(_channel(), exchange="", routing_key=queue)
    with pytest.raises(HandlerError):
        with rmq.process(channel, method, props, queue=queue, **kwargs):
            raise HandlerError("reply failed")
    (span,) = tel.spans()
    attrs = dict(span.attributes)
    assert span.name == "process" and attrs[flag] is True
    assert attrs["messaging.destination.name"] == queue and attrs["rabbitmq.destination.routing_key"] == queue
    assert "messaging.destination.template" not in attrs
    (record,) = tel.records()
    assert dict(record.attributes)["messaging.destination.name"] == queue
    (point,) = tel.metrics()[rmq.M_CONSUMED][2]
    assert dict(point.attributes)["messaging.destination.template"] == "amq.default"


def test_process_cancellation_is_not_an_error(tel):
    """MQ11, D15: asyncio.CancelledError leaves the span Unset, no record."""
    with pytest.raises(asyncio.CancelledError):
        with rmq.process(*_delivery(_channel()), queue="q"):
            raise asyncio.CancelledError()
    (span,) = tel.spans()
    assert span.status.status_code == StatusCode.UNSET and tel.records() == []


def test_process_unsampled_still_records_metrics_and_records():
    """MQ10, MQ12: metrics and the record sampled or not."""
    with Telemetry(sampled=False) as t:
        assert rmq.instrument_rabbitmq(tracer_provider=t.tracer_provider, meter_provider=t.meter_provider)
        try:
            with pytest.raises(ValueError):
                with rmq.process(*_delivery(_channel()), queue="q"):
                    raise ValueError("x")
            assert t.spans() == [] and len(t.records()) == 1
            assert t.metrics()[rmq.M_CONSUMED][2][0].value == 1
        finally:
            rmq._uninstrument()


@pytest.mark.parametrize(("kwargs", "registry", "name", "flags", "template"), [
    ({"queue": "amq.gen-abc"}, None, "process", {"messaging.destination.anonymous": True}, None),
    ({}, ("", False, False), "process", {"messaging.destination.anonymous": True}, None),
    ({"queue": "tmp"}, None, "process", {"messaging.destination.temporary": True}, "declared"),
    ({"queue": "q", "temporary": True}, None, "process", {"messaging.destination.temporary": True}, None),
    ({}, None, "process", {}, None),
    ({"queue": "q", "template": "q.{id}"}, None, "process q.{id}", {}, None)])
def test_process_queue_flags_and_templates(tel, kwargs, registry, name, flags, template):
    """MQ5, design MQ-D6: anonymous / temporary / unknown queue left out of name, destination and template."""
    channel, method, props = _delivery(_channel())
    if registry is not None:
        rmq._remember(rmq._tags, channel, "ctag", registry)
    if template == "declared":
        rmq._remember(rmq._declared, channel.connection, "tmp", (False, True))
    with rmq.process(channel, method, props, **kwargs):
        pass
    (span,) = tel.spans()
    attrs = dict(span.attributes)
    assert span.name == name
    for key in ("messaging.destination.anonymous", "messaging.destination.temporary"):
        assert attrs.get(key) == flags.get(key)
    if name == "process":
        assert "messaging.destination.template" not in attrs
        assert attrs["messaging.destination.name"] == "orders:orders.created"
        (point,) = tel.metrics()[rmq.M_CONSUMED][2]
        assert dict(point.attributes)["messaging.destination.template"] == "orders"


def test_process_nested_same_delivery_makes_no_second_span(tel):
    """MQ17: an inner process() of the same delivery reuses the active span."""
    delivery = _delivery(_channel())
    with rmq.process(*delivery, queue="q") as outer:
        with rmq.process(*delivery, queue="q") as inner:
            assert inner is outer
        decorated = rmq.processor(queue="q")(lambda ch, m, p, b: trace.get_current_span())
        assert decorated(*delivery, b"x") is outer
    assert len(tel.spans()) == 1


def test_process_options_are_validated():
    """R8: invalid options fail fast."""
    delivery = _delivery(_channel())
    with pytest.raises(TypeError):
        rmq.process(*delivery, link_only="yes")
    with pytest.raises(TypeError):
        rmq.process(*delivery, anonymous=1)
    with pytest.raises(ValueError):
        rmq.process(*delivery, template="")
    with pytest.raises(TypeError):
        rmq.process(*delivery, queue=3)
    with pytest.raises(TypeError):
        rmq.process("a", "b")


def test_process_without_instrumentation_uses_global_providers():
    """MQ1: process() is an explicit entry point and works before instrument_rabbitmq()."""
    rmq._uninstrument()
    with rmq.process(*_delivery(_channel()), queue="q") as span:
        assert span is not None
    assert rmq._default_settings[0] is not None


def test_process_start_failure_runs_the_handler(tel, monkeypatch, caplog):
    """D16: a failure starting the span never costs the handler."""
    monkeypatch.setattr(rmq._ProcessCall, "start", lambda self: (_ for _ in ()).throw(RuntimeError()))
    ran = []
    with caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
        with rmq.process(*_delivery(_channel()), queue="q") as span:
            ran.append(span)
        assert rmq._run_sync(rmq._ProcessCall(rmq._current_settings(), rmq._pika_delivery(*_delivery(_channel()))),
                             lambda: "ok") == "ok"
        assert asyncio.run(rmq._run_async(rmq._ProcessCall(rmq._current_settings(),
                                                           rmq._pika_delivery(*_delivery(_channel()))),
                                          lambda: "ok")) == "ok"
    assert ran == [trace.INVALID_SPAN] and tel.spans() == []
    assert any("process span was not started" in line for line in diag_lines(caplog))


def test_process_finish_failure_is_contained(tel, monkeypatch, caplog):
    call = rmq._ProcessCall(rmq._current_settings(), rmq._pika_delivery(*_delivery(_channel())), queue="q")
    call.start()
    monkeypatch.setattr(call.settings, "instruments", lambda: (_ for _ in ()).throw(RuntimeError()))
    with caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
        call.finish(None)
        call.finish(None)
    assert any("process span or point" in line for line in diag_lines(caplog))


# ── settlement (MQ13) ─────────────────────────────────────────────────────

def test_settlement_attributes_without_status_change(tel):
    """MQ13, design MQ-D12: nack / reject set the attributes on the active span, status unchanged."""
    calls = []
    nack = rmq._wrap_impl_settle(lambda self, *a, **k: calls.append(("nack", a, k)), "nack")
    reject = rmq._wrap_impl_settle(lambda self, *a, **k: calls.append(("reject", a, k)), "reject")
    channel, method, props = _delivery(_channel(), tag=3)
    with rmq.process(channel, method, props, queue="q"):
        nack(channel, 3, requeue=False)
    with rmq.process(*_delivery(channel, tag=4), queue="q"):
        reject(channel, 4, True)
    nack(channel, 4, False, False)  # after the span ended: nothing
    first, second = tel.spans()
    assert first.status.status_code == StatusCode.UNSET
    assert (first.attributes["otelhelper.messaging.settlement"], first.attributes["otelhelper.messaging.requeue"]) \
        == ("nack", False)
    assert (second.attributes["otelhelper.messaging.settlement"],
            second.attributes["otelhelper.messaging.requeue"]) == ("reject", True)
    assert len(calls) == 3


def test_settlement_multiple_marks_every_active_span_up_to_the_tag(tel):
    """MQ13, design MQ-D12: multiple=true marks every active span with tag <= the given one (0: all)."""
    channel = _channel()
    calls = []
    states = []
    for tag in (1, 2, 3):
        call = rmq._ProcessCall(rmq._current_settings(), rmq._pika_delivery(*_delivery(channel, tag=tag)), queue="q")
        call.start()
        states.append(call)
    rmq._wrap_impl_settle(lambda self, *a, **k: calls.append(a), "nack")(channel, 2, True, True)
    marked = [c.span.attributes.get("otelhelper.messaging.settlement") for c in states]
    assert marked == ["nack", "nack", None]
    rmq._settle(channel, 0, True, "reject", False)
    assert states[2].span.attributes.get("otelhelper.messaging.settlement") == "reject"
    rmq._settle(channel, "x", False, "nack", False)  # not a tag: ignored
    for call in states:
        call.finish(None)


def test_nack_and_reject_helpers(tel):
    """MQ13: the helpers record the settlement and call the client (pika channel or aio-pika message)."""
    calls = []
    channel = _channel()
    channel.basic_nack = lambda **k: calls.append(("nack", k))
    channel.basic_reject = lambda **k: calls.append(("reject", k))
    with rmq.process(*_delivery(channel, tag=9), queue="q"):
        rmq.nack(channel, 9, requeue=False)
    with rmq.process(*_delivery(channel, tag=10), queue="q"):
        rmq.reject(channel, 10)
    rmq._uninstrument()
    with rmq.process(*_delivery(channel, tag=11), queue="q"):
        rmq.nack(channel, 11)
    with rmq.process(*_delivery(channel, tag=12), queue="q"):
        rmq.reject(channel, 12, requeue=False)
    assert [c[0] for c in calls] == ["nack", "reject", "nack", "reject"]

    message = _aio_message(_aio_channel(), tag=5)
    with rmq.process(message, queue="q"):
        assert asyncio.run(rmq.nack(message, requeue=False)) == ("nack", False, False)
        assert asyncio.run(rmq.reject(message)) == ("reject", True)


# ── aio-pika fakes and wrappers ───────────────────────────────────────────

def _aio_channel(host: str = "broker.example.com", port: int | None = 5672) -> Obj:
    url = Obj(host=host, explicit_port=port, port=port, scheme="amqp")
    return Obj(connection=Obj(url=url))


class _AioMessage(Obj):
    async def nack(self, multiple=False, requeue=True):
        return ("nack", multiple, requeue)

    async def reject(self, requeue=False):
        return ("reject", requeue)


def _aio_message(channel: Obj, tag: int = 1, headers=None, consumer_tag="actag") -> _AioMessage:
    message = _AioMessage(exchange="orders", routing_key="orders.created", delivery_tag=tag, headers=headers or {},
                          message_id="m-1", correlation_id="c-1", consumer_tag=consumer_tag)
    setattr(message, "_IncomingMessage__channel", channel)
    return message


def test_aio_process_async_with_and_iterator_registry(tel):
    """MQ2, MQ5, MQ7: aio-pika message, the queue of a recorded iterator consume, async with."""
    headers, created = _headers(tel.tracer_provider.get_tracer("p"))
    channel = _aio_channel(port=None)
    rmq._remember(rmq._tags, channel, "actag", ("jobs", False, True))
    message = _aio_message(channel, headers=headers)

    async def run() -> str:
        async with rmq.process(message):
            return baggage.get_baggage("parity")

    assert asyncio.run(run()) == "1"
    (span,) = tel.spans()
    assert span.name == "process" and span.attributes["messaging.destination.temporary"] is True
    assert span.parent.span_id == created.get_span_context().span_id
    assert (span.attributes["server.address"], span.attributes["server.port"]) == ("broker.example.com", 5672)


def test_aio_wrappers_publish_consume_and_settle(tel):
    """MQ2, MQ6, MQ13, design MQ-D24: Exchange.publish over a copy; Queue.consume callback span; nack."""
    aio_pika = pytest.importorskip("aio_pika")

    published = []

    async def publish_original(self, message, routing_key, **kwargs):
        published.append(message)
        return "ack"

    publish = rmq._wrap_aio_publish(publish_original)
    exchange = Obj(name="orders", channel=Obj(_connection=Obj(url=Obj(host="h", explicit_port=None, port=None,
                                                                       scheme="amqps"))))
    original = aio_pika.Message(b"x", headers={"x-app": "1"}, message_id="m-1")
    assert asyncio.run(publish(exchange, original, routing_key="o.1")) == "ack"
    assert published[0] is not original and "traceparent" in published[0].headers
    assert original.headers == {"x-app": "1"}

    async def failing(self, message, routing_key, **kwargs):
        nack = type("Nack", (), {})()
        err = type("DeliveryError", (Exception,), {"__module__": "aiormq.exceptions"})()
        err.frame = nack
        raise err

    with pytest.raises(Exception):
        asyncio.run(rmq._wrap_aio_publish(failing)(exchange, original, "o.1"))
    send_ok, send_nack = tel.spans()
    assert (send_ok.attributes["server.address"], send_ok.attributes["server.port"]) == ("h", 5671)
    assert send_nack.attributes["error.type"] == "broker-nack"

    handled = []

    async def handler(message):
        handled.append(trace.get_current_span())

    registered = {}

    async def consume_original(self, callback, no_ack=False, **kwargs):
        registered["callback"] = callback
        return "ctag-1"

    underlay = _aio_channel()

    async def get_underlay_channel():
        return underlay

    queue = Obj(name="amq.gen-x", exclusive=True, auto_delete=False,
                channel=Obj(get_underlay_channel=get_underlay_channel))
    assert asyncio.run(rmq._wrap_aio_consume(consume_original)(queue, handler)) == "ctag-1"
    assert rmq._lookup(rmq._tags, underlay, "ctag-1") == ("amq.gen-x", True, True)
    message = _aio_message(underlay, tag=2)
    asyncio.run(registered["callback"](message))
    process_span = tel.spans()[-1]
    assert handled[0].get_span_context().span_id == process_span.context.span_id
    assert process_span.attributes["messaging.destination.anonymous"] is True

    nacked = rmq._wrap_aio_settle(_AioMessage.nack, "nack")
    rejected = rmq._wrap_aio_settle(_AioMessage.reject, "reject")

    async def settle() -> tuple:
        async with rmq.process(message, queue="q"):
            first = await nacked(message, False, False)
        async with rmq.process(_aio_message(underlay, tag=3), queue="q"):
            second = await rejected(_aio_message(underlay, tag=3), requeue=True)
        return first, second

    assert asyncio.run(settle()) == (("nack", False, False), ("reject", True))
    spans = tel.spans()
    assert spans[-2].attributes["otelhelper.messaging.settlement"] == "nack"
    assert spans[-1].attributes["otelhelper.messaging.settlement"] == "reject"


def test_aio_consume_from_an_iterator_is_not_wrapped(tel):
    """MQ17: a queue.iterator() consume only records the queue (the iterator's own callback gets no span)."""
    iterator_cls = type("QueueIterator", (), {"on_message": lambda self, m: None})
    rmq._clients["aio_pika_iterator"] = iterator_cls
    seen = {}

    async def consume_original(self, callback, **kwargs):
        seen["callback"] = callback
        return "it-1"

    async def underlay():
        raise RuntimeError("closed")

    bound = iterator_cls().on_message
    queue = Obj(name="jobs", exclusive=False, auto_delete=False, channel=Obj(get_underlay_channel=underlay))
    assert asyncio.run(rmq._wrap_aio_consume(consume_original)(queue, callback=bound)) == "it-1"
    assert seen["callback"] == bound
    rmq._settings[0] = None
    assert asyncio.run(rmq._wrap_aio_consume(consume_original)(queue, bound)) == "it-1"


def test_aio_callback_sync_handler_and_failures(tel, monkeypatch, caplog):
    """MQ11, MQ12: a sync callback, a failing one (record), the contrib guard, a contained start failure."""
    wrapped = rmq._aio_callback(lambda message: "sync", "q", False, False)
    assert asyncio.run(wrapped(_aio_message(_aio_channel()))) == "sync"

    async def failing(message):
        raise HandlerError("boom")

    with pytest.raises(HandlerError):
        asyncio.run(rmq._aio_callback(failing, "q", False, False)(_aio_message(_aio_channel())))
    assert len(tel.records()) == 1
    monkeypatch.setattr(rmq, "_ProcessCall", lambda *a, **k: (_ for _ in ()).throw(RuntimeError()))
    with caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
        assert asyncio.run(wrapped(_aio_message(_aio_channel()))) == "sync"
    rmq._settings[0] = None
    assert asyncio.run(wrapped(_aio_message(_aio_channel()))) == "sync"


def test_aio_publish_copy_failure_and_contained_start(tel, monkeypatch, caplog):
    """MQ6, D16: a message that cannot be copied is published as given; a start failure publishes anyway."""
    published = []

    async def original(self, message, routing_key, **kwargs):
        published.append(message)

    class Uncopyable:
        headers = {}

        def __copy__(self):
            return self

    exchange = Obj(name="", channel=None)
    message = Uncopyable()
    with caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
        asyncio.run(rmq._wrap_aio_publish(original)(exchange, message, "q"))
        monkeypatch.setattr(rmq, "_start_send", lambda *a, **k: (_ for _ in ()).throw(RuntimeError()))
        asyncio.run(rmq._wrap_aio_publish(original)(exchange, message, "q"))
    assert published == [message, message]
    lines = diag_lines(caplog)
    assert any("could not be copied" in line for line in lines) and any("send span" in line for line in lines)


# ── pika consume and declare wrappers ─────────────────────────────────────

def test_pika_consume_wrappers_record_tags_and_wrap_callbacks(tel):
    """MQ2, MQ5, design MQ-D3: basic_consume callbacks get an automatic span; consumer tags are recorded."""
    channel = _channel()
    registered = {}

    def impl_consume(self, queue, on_message_callback, auto_ack=False, exclusive=False, consumer_tag=None,
                     arguments=None, callback=None):
        registered["callback"] = on_message_callback
        return "ctag"

    tag = rmq._wrap_impl_consume(impl_consume)(channel, "orders.billing", lambda *a: trace.get_current_span())
    assert tag == "ctag" and rmq._lookup(rmq._tags, channel, "ctag") == ("orders.billing", False, False)
    _, method, props = _delivery(channel)
    current = registered["callback"](channel, method, props, b"x")
    (span,) = tel.spans()
    assert current.get_span_context().span_id == span.context.span_id and span.name == "process orders.billing"

    blocking_cls = rmq._clients["pika_blocking_channel"]
    internal = object.__new__(blocking_cls)
    internal_callback = types.MethodType(lambda self, *a: None, internal)
    rmq._wrap_impl_consume(impl_consume)(channel, "q2", on_message_callback=internal_callback)
    assert registered["callback"] is internal_callback

    def blocking_consume(self, queue, on_message_callback, *rest, **kw):
        registered["blocking"] = on_message_callback
        return "btag"

    assert rmq._wrap_blocking_consume(blocking_consume)(channel, "q3", lambda *a: "handled") == "btag"
    assert getattr(registered["blocking"], "_staffops_rabbitmq", False)
    assert registered["blocking"](channel, method, props, b"x") == "handled"
    rmq._settings[0] = None
    assert rmq._wrap_blocking_consume(blocking_consume)(channel, "q3", print) == "btag"
    assert registered["blocking"] is print


def test_pika_callback_failure_contrib_and_contained(tel, monkeypatch, caplog):
    callback = rmq._pika_callback(lambda ch, m, p, b: (_ for _ in ()).throw(HandlerError("x")), "q")
    with pytest.raises(HandlerError):
        callback(*_delivery(_channel()), b"x")
    assert len(tel.records()) == 1
    plain = rmq._pika_callback(lambda ch, m, p, b: "ok", "q")
    monkeypatch.setattr(rmq, "_ProcessCall", lambda *a, **k: (_ for _ in ()).throw(RuntimeError()))
    with caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
        assert plain(*_delivery(_channel()), b"x") == "ok"
    rmq._settings[0] = None
    assert plain(*_delivery(_channel()), b"x") == "ok"


def test_pika_declare_wrapper_records_server_named_and_temporary_queues(tel):
    """MQ5, design MQ-D6: a declare seen by the patch marks anonymous / temporary queues per connection."""
    channel = _channel()
    calls = []

    def declare(self, queue, passive=False, durable=False, exclusive=False, auto_delete=False, arguments=None,
                callback=None):
        calls.append(queue)
        if callback is not None:
            callback(Obj(method=Obj(queue=queue or "amq.gen-1")))

    wrapped = rmq._wrap_impl_declare(declare)
    wrapped(channel, "", exclusive=True, callback=lambda frame: None)
    wrapped(channel, "tmp", auto_delete=True)
    wrapped(channel, "durable", durable=True, callback=lambda frame: None)
    wrapped(channel, "x", passive=True)
    assert rmq._lookup(rmq._declared, channel.connection, "amq.gen-1") == (True, True)
    assert rmq._lookup(rmq._declared, channel.connection, "tmp") == (False, True)
    assert rmq._lookup(rmq._declared, channel.connection, "durable") is None
    assert calls == ["", "tmp", "durable", "x"]


def test_registries_are_bounded_and_tolerate_unhashable_owners():
    owner = Obj()
    for i in range(rmq._REGISTRY_MAX + 5):
        rmq._remember(rmq._tags, owner, f"t{i}", i)
    assert rmq._lookup(rmq._tags, owner, "t0") is None and rmq._lookup(rmq._tags, owner, "t1028") == 1028
    rmq._remember(rmq._tags, types.SimpleNamespace(), "t", 1)  # not weakly referenceable: ignored
    assert rmq._lookup(rmq._tags, types.SimpleNamespace(), "t") is None
    assert rmq._lookup(rmq._tags, None, "t") is None
    rmq._register_active(rmq._ProcessState(None, types.SimpleNamespace(), 1))
    rmq._unregister_active(rmq._ProcessState(None, types.SimpleNamespace(), 1))
    rmq._unregister_active(rmq._ProcessState(None, None, None))


def test_addresses():
    """MQ18, design MQ-D6: host and port only, never a URL; default ports per scheme."""
    assert rmq._pika_address(_channel("h", 5671)) == ("h", 5671)
    assert rmq._pika_address(Obj(connection=Obj(params=Obj(host="", port=1)))) is None
    assert rmq._pika_address(Obj(connection=Obj(params=Obj(host="h", port=True)))) == ("h", None)
    assert rmq._url_address(Obj(host="h", explicit_port=None, port=None, scheme="amqps")) == ("h", 5671)
    assert rmq._url_address(None) is None
    assert rmq._server_attributes(("h", None)) == {"server.address": "h"}
    assert rmq._server_attributes(None) == {}


# ── processor decorator ───────────────────────────────────────────────────

def test_processor_decorator_sync_async_and_non_delivery(tel, caplog):
    """MQ2: the decorator form, for pika and aio-pika handlers; other arguments run without a span."""
    @rmq.processor(queue="jobs")
    def pika_handler(channel, method, properties, body):
        return trace.get_current_span()

    @rmq.processor(queue="jobs")
    async def aio_handler(message):
        return trace.get_current_span()

    @rmq.processor(queue="jobs")
    def other(a, b):
        return trace.get_current_span()

    @rmq.processor(queue="jobs")
    async def aother(a, b):
        return trace.get_current_span()

    assert pika_handler(*_delivery(_channel()), b"x") is not trace.INVALID_SPAN  # the span ends when the handler returns
    assert asyncio.run(aio_handler(_aio_message(_aio_channel()))) is not trace.INVALID_SPAN  # the span ends when the handler returns
    with caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
        assert other(1, 2) is trace.INVALID_SPAN
        assert asyncio.run(aother(1, 2)) is trace.INVALID_SPAN
    assert len(tel.spans()) == 2
    assert len([line for line in diag_lines(caplog) if "without a span" in line]) == 1


def test_processor_on_methods_skips_self(tel):
    """MQ2: a handler method (self, message) or (self, channel, method, properties, body) gets the span."""
    class Consumer:
        @rmq.processor(queue="jobs")
        def on_pika(self, channel, method, properties, body):
            return trace.get_current_span()

        @rmq.processor(queue="jobs")
        async def on_aio(self, message):
            return trace.get_current_span()

    consumer = Consumer()
    assert consumer.on_pika(*_delivery(_channel()), b"x") is not trace.INVALID_SPAN  # the span ends when the handler returns
    assert asyncio.run(consumer.on_aio(_aio_message(_aio_channel()))) is not trace.INVALID_SPAN  # the span ends when the handler returns
    assert [s.name for s in tel.spans()] == ["process jobs", "process jobs"]
    with pytest.raises(TypeError):
        rmq.processor(link_only=1)


# ── instrument_rabbitmq ───────────────────────────────────────────────────

def test_instrument_patches_the_real_classes_once_and_restores():
    """MQ1, design MQ-D3: the real pika / aio-pika targets pass the signature checks; nothing patched twice."""
    from pika import channel as pika_channel
    from pika.adapters import blocking_connection

    original = blocking_connection.BlockingChannel.basic_publish
    assert rmq.instrument_rabbitmq()
    assert rmq.instrument_rabbitmq(link_only=True)
    patched = blocking_connection.BlockingChannel.basic_publish
    assert patched is not original and patched._staffops_original is original
    assert pika_channel.Channel.basic_nack._staffops_original is not None
    assert rmq._settings[0].link_only is True
    try:
        import aio_pika  # noqa: F401
        from aio_pika import exchange

        assert exchange.Exchange.publish._staffops_original is not None
    except ImportError:
        pass
    rmq._uninstrument()
    assert blocking_connection.BlockingChannel.basic_publish is original
    with pytest.raises(TypeError):
        rmq.instrument_rabbitmq(link_only="yes")


def test_instrument_version_gate_and_missing_target(monkeypatch, caplog):
    """MQ1: a client outside the tested minors, or lacking a target, is left alone with one line."""
    monkeypatch.setattr(rmq, "_distribution_version", lambda name, module: "0.9.0")
    with caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
        assert rmq.instrument_rabbitmq() is False
    assert rmq._settings[0] is None and rmq._patched == {}
    assert any("outside the tested versions" in line for line in diag_lines(caplog))
    monkeypatch.undo()
    monkeypatch.setattr(rmq, "_SIGNATURES", {**rmq._SIGNATURES, "basic_publish": ["self", "renamed"],
                                             "publish": ["self", "renamed"]})
    with caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
        assert rmq.instrument_rabbitmq() is False
    assert any("lacks" in line and "signature" in line for line in diag_lines(caplog))
    assert rmq._minor("1.5.0rc1") == (1, 5) and rmq._minor(None) is None


def test_instrument_without_any_client_raises_the_extra_hint(monkeypatch):
    """MQ1: neither client installed -> ImportError naming the [rabbitmq] extra."""
    monkeypatch.setitem(sys.modules, "pika", None)
    monkeypatch.setitem(sys.modules, "aio_pika", None)
    with pytest.raises(ImportError, match=r"\[rabbitmq\]"):
        rmq.instrument_rabbitmq()


def test_instrument_skips_a_client_that_fails_on_import(monkeypatch, caplog):
    import builtins

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name in ("pika", "aio_pika"):
            raise RuntimeError("broken")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
        assert rmq.instrument_rabbitmq() is False
    assert any("could not be imported" in line for line in diag_lines(caplog))


def test_contrib_guard_errors_are_not_active(monkeypatch):
    class Hostile:
        @property
        def _instance(self):
            raise RuntimeError

    monkeypatch.setitem(sys.modules, "opentelemetry.instrumentation.aio_pika",
                        types.SimpleNamespace(AioPikaInstrumentor=Hostile()))
    assert rmq._contrib_active("aio_pika") is False


# ── queue-depth gauge (MQ14) ──────────────────────────────────────────────

class _Closed(Exception):
    def __init__(self, code: int) -> None:
        super().__init__(code, "text")
        self.reply_code = code


class _ConnError(Exception):
    pass


def _fake_pika(behaviour: dict, opened: list):
    exceptions = types.SimpleNamespace(ChannelClosedByBroker=_Closed, AMQPConnectionError=_ConnError,
                                       ConnectionClosed=_ConnError)

    class Channel:
        is_open = True

        def queue_declare(self, queue, passive=False):
            assert passive is True
            action = behaviour.get(queue, 0)
            if callable(action):
                return action()
            if isinstance(action, BaseException):
                if isinstance(action, _Closed):
                    self.is_open = False
                raise action
            return Obj(method=Obj(message_count=action))

    class Connection:
        def __init__(self, params) -> None:
            if behaviour.get("_connect"):
                raise behaviour["_connect"]
            opened.append(self)
            self.is_open = True

        def channel(self):
            return Channel()

        def close(self):
            self.is_open = False

    return types.SimpleNamespace(BlockingConnection=Connection, exceptions=exceptions)


def _gauge(behaviour: dict, queues: list, timeout: float = 1.0):
    opened: list = []
    gauge = rmq.QueueDepth(_fake_pika(behaviour, opened), object(), "/", queues, timeout, object())
    return gauge, opened


def test_gauge_reads_ready_counts_and_names_missing_queues_once(caplog):
    """MQ14, design MQ-D13: one point per readable queue; one line per queue and kind change; read again line."""
    behaviour = {"dlq": 3, "missing": _Closed(404), "refused": _Closed(403), "odd": Obj(method=None)}
    gauge, opened = _gauge(behaviour, ["missing", "dlq", "refused", "odd"])
    try:
        with caplog.at_level(logging.INFO, logger="staffops_otel_helper"):
            first = gauge.observe()
            second = gauge.observe()
            behaviour["missing"] = 1
            third = gauge.observe()
        assert [(o.value, dict(o.attributes)) for o in first] == [
            (3, {"otelhelper.rabbitmq.queue.name": "dlq", "otelhelper.rabbitmq.vhost.name": "/"})]
        assert [o.value for o in second] == [3]
        assert sorted(o.value for o in third) == [1, 3]
        lines = diag_lines(caplog)
        assert len([line for line in lines if "queue missing (missing queue)" in line]) == 1
        assert len([line for line in lines if "queue refused (access refused)" in line]) == 1
        assert len([line for line in lines if "queue odd" in line]) == 1
        assert len([line for line in lines if "read again for queue missing" in line]) == 1
        assert all("secret" not in line for line in lines)
        assert len(opened) == 1  # the channel was reopened, the connection kept
    finally:
        gauge.unregister()
        gauge.unregister()
    assert gauge.observe() == []


def test_gauge_timeout_abandons_and_reconnects(caplog):
    """MQ14, design MQ-D13 (corrected 2026-12-12 MX8): a read past the deadline has no point; while it runs,
    collections have none; afterwards the thread closes its connection and opens a new one."""
    release = threading.Event()

    def slow():
        release.wait(5)
        return Obj(method=Obj(message_count=1))

    behaviour = {"slow": slow}
    gauge, opened = _gauge(behaviour, ["slow"], timeout=0.2)
    try:
        with caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
            assert gauge.observe() == []
            assert gauge.observe() == []  # still busy: no new request
            release.set()
            deadline = time.monotonic() + 5
            while gauge._busy.is_set() and time.monotonic() < deadline:
                time.sleep(0.01)
            behaviour["slow"] = 2
            time.sleep(0.05)
            assert [o.value for o in gauge.observe()] == [2]
        assert len([line for line in diag_lines(caplog) if "(timeout)" in line]) == 1
        assert len(opened) == 2
    finally:
        gauge.unregister()


def test_gauge_connection_loss_and_refused_login(caplog):
    """MQ14: a lost connection fails every remaining queue; a refused login is 'access refused'."""
    behaviour = {"a": _ConnError("lost"), "b": 1}
    gauge, _ = _gauge(behaviour, ["a", "b"])
    refused = type("ProbableAuthenticationError", (_ConnError,), {})
    gauge2, _ = _gauge({"_connect": refused()}, ["c"])
    broken, _ = _gauge({"x": RuntimeError("odd")}, ["x"])
    try:
        with caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
            assert gauge.observe() == []
            assert gauge2.observe() == []
            assert broken.observe() == []
        lines = diag_lines(caplog)
        assert any("queue a (connection lost)" in line for line in lines)
        assert any("queue b (connection lost)" in line for line in lines)
        assert any("queue c (access refused)" in line for line in lines)
        assert any("queue x (read failed)" in line for line in lines)
    finally:
        for g in (gauge, gauge2, broken):
            g.unregister()


def test_register_queue_depth_validation_and_unreachable_broker(caplog):
    """MQ14, R8: invalid queues / timeout / parameters fail fast; an unreachable broker gives no point."""
    for queues in ("q", [], [""], [3]):
        with pytest.raises((TypeError, ValueError)):
            rmq.register_queue_depth("amqp://127.0.0.1:1/", queues)
    for timeout in (0, -1, True, "2"):
        with pytest.raises(ValueError):
            rmq.register_queue_depth("amqp://127.0.0.1:1/", ["q"], timeout=timeout)
    with pytest.raises(TypeError):
        rmq.register_queue_depth(object(), ["q"])
    with Telemetry() as t:
        gauge = rmq.register_queue_depth("amqp://user:pw-secret@127.0.0.1:1/vh?connection_attempts=1",
                                         ["dlq"], timeout=3.0, meter_provider=t.meter_provider)
        try:
            with caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
                assert rmq.M_QUEUE_MESSAGES not in t.metrics()
            assert any("queue dlq (connection lost)" in line for line in diag_lines(caplog))
            assert all("pw-secret" not in line and "vh" not in line.split("queue dlq")[0] for line in
                       diag_lines(caplog))
        finally:
            gauge.unregister()
        assert t.meter_provider not in rmq._gauges and t.meter_provider in rmq._gauge_instruments
        assert rmq._observe_all(t.meter_provider)(None) == []
    assert any(isinstance(f, rmq._GaugeThreadFilter) for f in logging.getLogger("pika.channel").filters)
    record = logging.LogRecord("pika.channel", logging.WARNING, __file__, 1, "x", None, None)
    record.threadName = "otelhelper-rabbitmq-queue-depth-9"
    assert rmq._GaugeThreadFilter().filter(record) is False


def test_gauge_callback_contains_a_failing_gauge(caplog):
    provider = object()
    bad = Obj(observe=lambda: (_ for _ in ()).throw(RuntimeError()))
    rmq._gauges[provider] = [bad]
    try:
        with caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
            assert rmq._observe_all(provider)(None) == []
        assert rmq._observe_all(object())(None) == []
    finally:
        del rmq._gauges[provider]
