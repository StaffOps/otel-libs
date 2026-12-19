"""api: HTTP answers per scenario, quote cache, PRODUCER span and injected context."""

from __future__ import annotations

import asyncio
import threading

import grpc
import pytest
from fastapi.testclient import TestClient
from opentelemetry.trace import SpanKind, StatusCode

import api
import demobrokers as mb
import democommon as dc


class FakeRedis:
    def __init__(self):
        self.kv: dict[str, tuple[str, int]] = {}
        self.stream: list[dict] = []
        self.closed = False

    async def get(self, key):
        item = self.kv.get(key)
        return item[0].encode() if item else None

    async def set(self, key, value, ex=None):
        self.kv[key] = (value, ex)

    async def xadd(self, name, fields, maxlen=None, approximate=None):
        assert (name, maxlen, approximate) == (dc.STREAM, dc.STREAM_MAXLEN, True)
        self.stream.append(dict(fields))
        return f"1700000000000-{len(self.stream)}".encode()

    async def aclose(self):
        self.closed = True

    async def ping(self):
        from opentelemetry.instrumentation.utils import is_instrumentation_enabled

        assert not is_instrumentation_enabled()  # readiness probes make no spans (r3.6)
        self.pings = getattr(self, "pings", 0) + 1
        if getattr(self, "down", False):
            raise ConnectionError("redis down")
        return True


class FakeStub:
    def __init__(self, error=None):
        self.error = error
        self.requests = []

    async def PlaceOrder(self, request):
        self.requests.append(request)
        if self.error is not None:
            raise grpc.aio.AioRpcError(self.error, grpc.aio.Metadata(), grpc.aio.Metadata(),
                                       details="order rejected")
        import demo_pb2

        return demo_pb2.PlaceOrderResponse(order_id=request.order_id, status="processed")


class FakeHealth:
    def __init__(self, status=1, error=None):
        self.status, self.error, self.calls = status, error, 0

    async def Check(self, request):
        from types import SimpleNamespace

        from opentelemetry.instrumentation.utils import is_instrumentation_enabled

        assert not is_instrumentation_enabled() and request.service == ""
        self.calls += 1
        if self.error:
            raise self.error
        return SimpleNamespace(status=self.status)


class FakeKafka:
    """The api's view of demobrokers.KafkaSender."""

    def __init__(self, declared=True, error=None, hang=False):
        self.declared = threading.Event()
        if declared:
            self.declared.set()
        self.error, self.hang = error, hang
        self.sent, self.closed = [], False

    async def send(self, value):
        self.sent.append(mb.parse_body(value))
        if self.hang:
            await asyncio.Event().wait()
        if self.error is not None:
            raise self.error

    def close(self):
        self.closed = True


class FakeRabbit:
    """The api's view of demobrokers.RabbitLink."""

    def __init__(self, declared=True, error=None):
        self.declared, self.error = declared, error
        self.published, self.closed = [], False

    async def publish(self, body):
        self.published.append(mb.parse_body(body))
        if self.error is not None:
            raise self.error

    async def close(self):
        self.closed = True


def client_for(otel, stub=None, redis=None, health=None, kafka=None, rabbit=None, send_bound=None):
    import demo_pb2
    from grpc_health.v1 import health_pb2

    redis = redis or FakeRedis()
    stub = stub or FakeStub()

    async def factory():
        deps = api.Deps(redis=redis, stub=stub, request_cls=demo_pb2.PlaceOrderRequest,
                        tracer=otel.tracer, run="r1", redis_host="demo-redis", redis_port=6379,
                        health_stub=health, health_request=health_pb2.HealthCheckRequest,
                        kafka=kafka, rabbit=rabbit)
        if send_bound is not None:
            deps.send_bound = send_bound
        return deps

    return TestClient(api.create_app(factory), raise_server_exceptions=False), redis, stub


def body(scenario, order_id="ok-1"):
    return {"order_id": order_id, "customer": "cust-a", "amount": 12.0, "scenario": scenario}


def test_health(otel):
    client, _, _ = client_for(otel, health=FakeHealth())
    with client:
        assert client.get("/health").json() == {"status": "ok"}
    assert not otel.finished()


@pytest.mark.parametrize("redis_down, health", [
    (True, FakeHealth()),
    (False, FakeHealth(status=2)),  # NOT_SERVING
    (False, FakeHealth(error=ConnectionError("backend down"))),
])
def test_health_is_503_until_redis_and_backend_answer(otel, redis_down, health):
    redis = FakeRedis()
    redis.down = redis_down
    client, _, _ = client_for(otel, redis=redis, health=health)
    with client:
        r = client.get("/health")
    assert r.status_code == 503 and r.json() == {"status": "unavailable"}


def test_health_result_is_cached_for_about_a_second(otel, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(api.time, "monotonic", lambda: clock[0])
    health = FakeHealth()
    redis = FakeRedis()
    client, _, _ = client_for(otel, redis=redis, health=health)
    with client:
        assert client.get("/health").status_code == 200
        assert client.get("/health").status_code == 200  # same second: cached
        assert (redis.pings, health.calls) == (1, 1)
        clock[0] += 1.5
        redis.down = True
        assert client.get("/health").status_code == 503
        assert redis.pings == 2


def test_ok_caches_calls_backend_and_publishes_with_context(otel):
    client, redis, stub = client_for(otel)
    with client:
        first = client.post("/orders", json=body("ok"))
        second = client.post("/orders", json=body("ok", "ok-2"))
    assert redis.closed  # lifespan shutdown closes the client
    assert first.status_code == 201 and first.json()["order_id"] == "ok-1"
    assert second.json()["quote"] == first.json()["quote"]  # second call is a cache hit
    assert redis.kv["demo:python:quote:cust-a"][1] == dc.QUOTE_TTL_SECONDS
    assert [r.scenario for r in stub.requests] == ["ok", "ok"]

    producers = otel.finished(f"send {dc.STREAM}")
    accepts = otel.finished("demo.order.accept")
    assert len(producers) == 2 and len(accepts) == 2
    producer, accept = producers[0], accepts[0]
    assert producer.kind is SpanKind.PRODUCER
    assert producer.parent.span_id == accept.context.span_id
    assert dict(producer.attributes) == {
        "messaging.system.name": "redis", "messaging.system": "redis",
        "messaging.operation.name": "send",
        "messaging.operation.type": "send", "messaging.destination.name": "demo:python:orders",
        "server.address": "demo-redis", "server.port": 6379,
        "messaging.message.id": "1700000000000-1",
    }
    fields = redis.stream[0]
    assert fields["order_id"] == "ok-1" and fields["scenario"] == "ok"
    trace_hex, span_hex = f"{producer.context.trace_id:032x}", f"{producer.context.span_id:016x}"
    version, tp_trace, tp_span, flags = fields["traceparent"].split("-")
    assert (version, tp_trace, tp_span) == ("00", trace_hex, span_hex)
    assert int(flags, 16) & 1  # sampled (the SDK may also set the random-trace-id bit)


@pytest.mark.parametrize("code, status", [
    (grpc.StatusCode.FAILED_PRECONDITION, 422),
    (grpc.StatusCode.ALREADY_EXISTS, 409),
])
def test_backend_errors_map_to_4xx_without_event_or_log(otel, code, status):
    client, redis, _ = client_for(otel, stub=FakeStub(code))
    with client:
        r = client.post("/orders", json=body("business_error", "ord-2"))
    assert r.status_code == status
    (accept,) = otel.finished("demo.order.accept")
    assert accept.status.status_code is StatusCode.ERROR and accept.status.description is None
    assert accept.attributes["error.type"] == str(status)  # the answered status (DE-D8 note)
    assert not accept.events and not otel.records()
    assert not redis.stream and not otel.finished(f"send {dc.STREAM}")


@pytest.mark.parametrize("code", [grpc.StatusCode.UNAVAILABLE, grpc.StatusCode.INTERNAL,
                                  grpc.StatusCode.INVALID_ARGUMENT])
def test_other_grpc_failures_are_a_502_with_accept_error_only(otel, code):
    client, redis, _ = client_for(otel, stub=FakeStub(code))
    with client:
        r = client.post("/orders", json=body("ok"))
    assert r.status_code == 502 and r.json() == {"error": "backend failed"}
    (accept,) = otel.finished("demo.order.accept")
    assert accept.status.status_code is StatusCode.ERROR and accept.status.description is None
    assert accept.attributes["error.type"] == "502" and not accept.events and not otel.records()
    assert not redis.stream


@pytest.mark.parametrize("payload", [
    body("bogus"),
    {"order_id": "ok-1", "customer": "cust-a", "scenario": "ok"},  # amount missing
])
def test_invalid_bodies_are_a_400(otel, payload):
    client, _, stub = client_for(otel)
    with client:
        r = client.post("/orders", json=payload)
    assert r.status_code == 400 and not stub.requests and not otel.finished("demo.order.accept")


def test_cache_failure_is_one_warn_and_the_order_goes_on(otel):
    class NoCache(FakeRedis):
        async def get(self, key):
            raise ConnectionError("redis down")

    client, redis, stub = client_for(otel, redis=NoCache())
    with client:
        r = client.post("/orders", json=body("ok"))
    assert r.status_code == 201 and r.json()["quote"] == "" and len(stub.requests) == 1
    (rec,) = otel.records()
    assert rec.body == "quote cache unavailable" and rec.severity_number.value == 13
    assert rec.attributes["error.type"] == "ConnectionError"
    (accept,) = otel.finished("demo.order.accept")
    assert accept.status.status_code is StatusCode.UNSET and rec.span_id == accept.context.span_id


def test_publish_failure_is_one_warn_and_still_201(otel):
    class NoStream(FakeRedis):
        async def xadd(self, *a, **k):
            raise ConnectionError("redis down")

    client, _, _ = client_for(otel, redis=NoStream())
    with client:
        r = client.post("/orders", json=body("ok"))
    assert r.status_code == 201
    (producer,) = otel.finished(f"send {dc.STREAM}")
    assert producer.status.status_code is StatusCode.ERROR and producer.status.description is None
    assert producer.attributes["error.type"] == "ConnectionError" and not producer.events
    (rec,) = otel.records()
    assert rec.body == "order event not published" and rec.severity_number.value == 13
    (accept,) = otel.finished("demo.order.accept")
    assert accept.status.status_code is StatusCode.UNSET


def test_unhandled_is_recorded_in_accept_then_500(otel):
    client, redis, stub = client_for(otel)
    with client:
        r = client.post("/orders", json=body("unhandled", "ord-8"))
    assert r.status_code == 500
    assert not stub.requests and not redis.kv  # fails before the cache and the backend
    (accept,) = otel.finished("demo.order.accept")
    assert accept.status.status_code is StatusCode.ERROR and accept.status.description is None
    assert accept.attributes["error.type"] == "DemoUnhandledError"
    assert not accept.events  # A45: no exception event (DE-D8 note 2026-11-17)
    (rec,) = [r for r in otel.records() if r.attributes.get("exception.type") == "DemoUnhandledError"]
    assert rec.body == "boom unh-r1"
    assert rec.trace_id == accept.context.trace_id and rec.span_id == accept.context.span_id
    assert "DemoUnhandledError" in rec.attributes["exception.stacktrace"]


def test_quote_for_is_deterministic():
    assert api.quote_for("cust-a") == api.quote_for("cust-a")
    assert api.quote_for("cust-a").endswith(".00")


def test_deps_from_env_reads_the_password_file_and_creates_the_group(monkeypatch, tmp_path):
    pw = tmp_path / "redis-pw"
    pw.write_text("not-printed\n")
    rpw = tmp_path / "rabbit-pw"
    rpw.write_text("rabbit-secret\n")
    monkeypatch.setenv("DEMO_RABBITMQ_PASSWORD_FILE", str(rpw))
    monkeypatch.setenv("DEMO_RABBITMQ_HOST", "rmq.test")
    monkeypatch.setenv("DEMO_RABBITMQ_PORT", "tcp://10.0.0.9:5672")  # a service-link variable: never read
    monkeypatch.setattr(api, "kafka_from_env", lambda: None)
    connectors = []

    def fake_connector(settings):
        connectors.append(settings)

        async def connect():
            raise ConnectionError("no broker in unit tests")

        return connect

    monkeypatch.setattr(mb, "rabbit_connector", fake_connector)
    monkeypatch.setenv("DEMO_REDIS_ADDR", "redis.test:6390")
    monkeypatch.setenv("DEMO_REDIS_PASSWORD_FILE", str(pw))
    monkeypatch.setenv("DEMO_BACKEND_ADDR", "backend.test:50051")
    monkeypatch.setenv("OTEL_RESOURCE_ATTRIBUTES", "otel_libs.run=r9")
    groups = []

    async def fake_group(client):
        groups.append(client)

    monkeypatch.setattr(dc, "ensure_group", fake_group)

    async def go():
        deps = await api.deps_from_env()
        try:
            assert isinstance(deps.rabbit, mb.RabbitLink) and not deps.broker_task.done()
            return deps, deps.redis.connection_pool.connection_kwargs
        finally:
            await api.close_brokers(deps)
            await deps.channel.close()
            await deps.redis.aclose()

    deps, kwargs = asyncio.run(go())
    assert (deps.redis_host, deps.redis_port, deps.run) == ("redis.test", 6390, "r9")
    assert kwargs["password"] == "not-printed" and groups == [deps.redis]
    (settings,) = connectors
    assert (settings.host, settings.port, settings.password) == ("rmq.test", 5672, "rabbit-secret")
    assert deps.broker_task.done() and deps.kafka is None


# ── Kafka and RabbitMQ hops (specs/messaging-instrumentation MQ-D25 items 2, 4) ──

def test_ok_sends_to_both_brokers_and_lifespan_closes_them(otel):
    kafka, rabbit = FakeKafka(), FakeRabbit()
    client, _, _ = client_for(otel, kafka=kafka, rabbit=rabbit)
    with client:
        assert client.post("/orders", json=body("ok", "ok-4")).status_code == 201
        assert client.post("/orders", json=body("business_error", "ord-3")).status_code == 201
    want = [{"order_id": "ok-4", "scenario": "ok"}]
    assert kafka.sent == want and rabbit.published == want  # the ok path only (the fake stub accepts both)
    assert kafka.closed and rabbit.closed
    (relay,) = otel.finished(mb.OUTBOX_RELAY_SPAN)
    accept = otel.finished("demo.order.accept")[0]
    assert relay.parent.span_id == accept.context.span_id and relay.kind is SpanKind.INTERNAL
    assert not otel.records()


def test_rejected_orders_send_nothing(otel):
    kafka, rabbit = FakeKafka(), FakeRabbit()
    client, _, _ = client_for(otel, stub=FakeStub(grpc.StatusCode.FAILED_PRECONDITION), kafka=kafka, rabbit=rabbit)
    with client:
        assert client.post("/orders", json=body("business_error", "ord-3")).status_code == 422
    assert kafka.sent == [] and rabbit.published == [] and not otel.finished(mb.OUTBOX_RELAY_SPAN)


def test_send_bound_failure_and_timeout_are_one_warn_each_and_still_201(otel):
    kafka = FakeKafka(hang=True)
    rabbit = FakeRabbit(error=ConnectionError("returned"))
    client, _, _ = client_for(otel, kafka=kafka, rabbit=rabbit, send_bound=0.05)
    with client:
        r = client.post("/orders", json=body("ok"))
    assert r.status_code == 201
    (accept,) = otel.finished("demo.order.accept")
    assert accept.status.status_code is StatusCode.UNSET
    recs = [x for x in otel.records() if x.body == "order event not published"]
    got = sorted((x.attributes["messaging.system.name"], x.attributes["error.type"]) for x in recs)
    assert got == [("kafka", "TimeoutError"), ("rabbitmq", "ConnectionError")]
    assert all(x.severity_number.value == 13 and x.span_id == accept.context.span_id for x in recs)


def test_both_sends_share_one_bound(otel):
    import time as _time

    client, _, _ = client_for(otel, kafka=FakeKafka(hang=True), rabbit=FakeRabbit(), send_bound=0.2)
    with client:
        started = _time.monotonic()
        assert client.post("/orders", json=body("ok")).status_code == 201
        elapsed = _time.monotonic() - started
    assert 0.2 <= elapsed < 1.5
    recs = [x for x in otel.records() if x.body == "order event not published"]
    assert [x.attributes["messaging.system.name"] for x in recs] == ["kafka"]


def test_cancelled_request_cancels_its_sends(otel):
    started = asyncio.Event()

    class Hanging(FakeKafka):
        async def send(self, value):
            started.set()
            await asyncio.Event().wait()

    kafka = Hanging()
    deps = api.Deps(redis=None, stub=None, request_cls=None, tracer=otel.tracer, run="r1", redis_host="h",
                    redis_port=1, kafka=kafka)

    async def go():
        task = asyncio.create_task(api.send_to_brokers(deps, "ok-1", "ok"))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        others = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        return others

    assert asyncio.run(go()) == []  # the hop task was cancelled with the request


def test_default_bound_is_two_seconds():
    assert api.Deps.__dataclass_fields__["send_bound"].default == mb.SEND_BOUND_SECONDS == 2.0


def test_health_waits_for_both_declarations_then_stays_latched(otel):
    kafka, rabbit = FakeKafka(declared=False), FakeRabbit(declared=False)
    client, _, _ = client_for(otel, health=FakeHealth(), kafka=kafka, rabbit=rabbit)
    with client:
        assert client.get("/health").status_code == 503
        kafka.declared.set()
        assert client.get("/health").status_code == 503
        rabbit.declared = True
        assert client.get("/health").status_code == 200
        rabbit.exchange = None  # a later outage: the link keeps declared, the api stays ready
        assert client.get("/health").status_code == 200


def test_outbox_send_span_is_a_child_of_accept_and_links_to_the_relay(otel):
    """MQ-D25 item 4 / MQ-D9 with the helper's real aio-pika send wrapper."""
    pytest.importorskip("aio_pika")
    from opentelemetry import propagate

    from staffops_otel_helper.ext import rabbitmq

    assert rabbitmq.instrument_rabbitmq(tracer_provider=otel.tracer_provider, meter_provider=otel.meter_provider)
    try:
        published = []

        async def raw_publish(self, message, routing_key=None, **kwargs):
            published.append((message, routing_key, kwargs))

        class Exchange:
            name = mb.RABBIT_EXCHANGE
            channel = None
            publish = rabbitmq._wrap_aio_publish(raw_publish)  # what instrument_rabbitmq puts on aio-pika's class

        link = mb.RabbitLink(None)
        link.exchange, link.declared = Exchange(), True
        client, _, _ = client_for(otel, kafka=FakeKafka(), rabbit=link)
        with client:
            assert client.post("/orders", json=body("ok", "ok-5")).status_code == 201
    finally:
        rabbitmq._uninstrument()
    (accept,) = otel.finished("demo.order.accept")
    (relay,) = otel.finished(mb.OUTBOX_RELAY_SPAN)
    (send,) = otel.finished(f"publish {mb.RABBIT_EXCHANGE}")
    assert send.kind is SpanKind.PRODUCER
    assert send.parent.span_id == accept.context.span_id  # child of the stored context
    assert [lk.context.span_id for lk in send.links] == [relay.context.span_id]  # and a link to the relay
    assert relay.parent.span_id == accept.context.span_id
    ((message, routing_key, kwargs),) = published
    assert routing_key == "order" and kwargs == {"mandatory": True}
    assert mb.parse_body(message.body) == {"order_id": "ok-5", "scenario": "ok"}
    from opentelemetry import trace as _trace

    carried = _trace.get_current_span(propagate.extract(dict(message.headers))).get_span_context()
    assert carried.span_id == send.context.span_id
