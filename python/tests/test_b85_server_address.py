"""B85 (specs/semconv-v1.45, SM10 follow-up, owner ruling 2026-12-10): ``server.address`` of a SERVER span.

contrib ASGI (0.63b0 to 0.67b1) writes ``server.address`` = ``server[0]:port`` on
FastAPI / Starlette SERVER spans when the port is not 80 (seen on k8s01 as
``10.244.73.169:8080``). The helper's span processor splits it at span start:
the host in ``server.address``, the port (int) in ``server.port`` when absent.
contrib then writes the same attributes again on the live span (one
``set_attribute`` per key in 0.63b0, ``set_attributes`` in 0.67b1), so the
processor also patches the live SERVER span's attribute writes (correction of
2026-12-10, CI run 48620734977).
"""

import json
import os
import subprocess
import sys
import textwrap

import pytest


@pytest.mark.parametrize("value,want", [
    ("10.244.73.169:8080", ("10.244.73.169", 8080)),
    ("api.example.com:8443", ("api.example.com", 8443)),
    ("[::1]:8080", ("::1", 8080)),
    ("[2001:db8::1]:443", ("2001:db8::1", 443)),
    ("[::1]", ("::1", None)),
    ("host:65535", ("host", 65535)),
    # Left as they are: no port, a bare IPv6 address, an empty host, not a port.
    ("api.example.com", None),
    ("::1", None),
    ("10.0.0.1", None),
    (":8080", None),
    ("host:", None),
    ("host:http", None),
    ("host:0", None),
    ("host:65536", None),
    ("host:123456", None),
    ("[::1]8080", None),
    ("[]:80", None),
    ("", None),
    (None, None),
    (8080, None),
])
def test_split_server_address(value, want):
    from staffops_otel_helper.processors import split_server_address

    assert split_server_address(value) == want


def _spans(attributes_by_kind):
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from staffops_otel_helper.processors import ServerAddressProcessor

    ex = InMemorySpanExporter()
    tp = TracerProvider()
    tp.add_span_processor(ServerAddressProcessor())
    tp.add_span_processor(SimpleSpanProcessor(ex))
    tracer = tp.get_tracer("t")
    for name, kind, attributes in attributes_by_kind:
        tracer.start_span(name, kind=kind, attributes=attributes).end()
    return {s.name: dict(s.attributes) for s in ex.get_finished_spans()}


def test_processor_splits_server_spans_only():
    from opentelemetry.trace import SpanKind

    spans = _spans([
        ("asgi", SpanKind.SERVER, {"server.address": "10.244.73.169:8080", "server.port": 8080}),
        ("no-port-attr", SpanKind.SERVER, {"server.address": "api.example.com:8443"}),
        ("other-port", SpanKind.SERVER, {"server.address": "api.example.com:8443", "server.port": 9000}),
        ("ipv6", SpanKind.SERVER, {"server.address": "[::1]:8080"}),
        ("bracketed", SpanKind.SERVER, {"server.address": "[::1]"}),
        ("host-only", SpanKind.SERVER, {"server.address": "api.example.com", "server.port": 80}),
        ("client", SpanKind.CLIENT, {"server.address": "db.example.com:5432"}),
        ("internal", SpanKind.INTERNAL, {"server.address": "x.example.com:1"}),
        ("none", SpanKind.SERVER, {"http.route": "/items"}),
    ])
    assert spans["asgi"] == {"server.address": "10.244.73.169", "server.port": 8080}
    assert spans["no-port-attr"] == {"server.address": "api.example.com", "server.port": 8443}
    assert spans["other-port"] == {"server.address": "api.example.com", "server.port": 9000}, "a server.port present wins"
    assert spans["ipv6"] == {"server.address": "::1", "server.port": 8080}
    assert spans["bracketed"] == {"server.address": "::1"}
    assert spans["host-only"] == {"server.address": "api.example.com", "server.port": 80}
    assert spans["client"] == {"server.address": "db.example.com:5432"}, "CLIENT spans are left alone"
    assert spans["internal"] == {"server.address": "x.example.com:1"}
    assert spans["none"] == {"http.route": "/items"}
    assert isinstance(spans["no-port-attr"]["server.port"], int)


def _live_span(kind, attributes):
    """A started span of a provider with the processor, and the exporter that receives it."""
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from staffops_otel_helper.processors import ServerAddressProcessor

    ex = InMemorySpanExporter()
    tp = TracerProvider()
    tp.add_span_processor(ServerAddressProcessor())
    tp.add_span_processor(SimpleSpanProcessor(ex))
    return tp.get_tracer("t").start_span("s", kind=kind, attributes=attributes), ex


def _ended(span, ex):
    span.end()
    (finished,) = ex.get_finished_spans()
    return dict(finished.attributes)


def test_contrib_063_rewrite_per_key_is_split():
    """0.63b0: the start attributes again, one set_attribute per key, after start."""
    from opentelemetry.trace import SpanKind

    start = {"server.address": "testserver:8080", "server.port": 8080, "url.scheme": "http"}
    span, ex = _live_span(SpanKind.SERVER, start)
    for key, value in start.items():
        assert span.set_attribute(key, value) is None
    assert _ended(span, ex) == {"server.address": "testserver", "server.port": 8080, "url.scheme": "http"}


def test_contrib_067_rewrite_as_a_batch_is_split():
    """0.67b1: the start attributes again in one set_attributes, after start; the caller's dict is not changed."""
    from opentelemetry.trace import SpanKind

    start = {"server.address": "testserver:8080", "server.port": 8080, "url.scheme": "http"}
    span, ex = _live_span(SpanKind.SERVER, dict(start))
    batch = dict(start)
    assert span.set_attributes(batch) is None
    assert batch == start
    assert _ended(span, ex) == {"server.address": "testserver", "server.port": 8080, "url.scheme": "http"}


@pytest.mark.parametrize("writes,want", [
    # Only set after start: the port is added when absent.
    ([("server.address", "10.0.0.1:8080")], {"server.address": "10.0.0.1", "server.port": 8080}),
    ([{"server.address": "[::1]:9000"}], {"server.address": "::1", "server.port": 9000}),
    # A server.port already on the span, or in the same batch, wins.
    ([("server.port", 9000), ("server.address", "h:8080")], {"server.address": "h", "server.port": 9000}),
    ([{"server.address": "h:8080", "server.port": 9000}], {"server.address": "h", "server.port": 9000}),
    # Not host:port: written as it is.
    ([("server.address", "api.example.com")], {"server.address": "api.example.com"}),
    ([{"server.address": "::1", "k": "v"}], {"server.address": "::1", "k": "v"}),
    ([("other", "h:1")], {"other": "h:1"}),
    ([{"other": "h:1"}], {"other": "h:1"}),
])
def test_later_writes_on_a_server_span(writes, want):
    from opentelemetry.trace import SpanKind

    span, ex = _live_span(SpanKind.SERVER, None)
    for write in writes:
        if isinstance(write, dict):
            span.set_attributes(write)
        else:
            span.set_attribute(*write)
    assert _ended(span, ex) == want


def test_later_writes_on_a_client_span_are_left_alone():
    from opentelemetry.trace import SpanKind

    span, ex = _live_span(SpanKind.CLIENT, None)
    span.set_attribute("server.address", "db.example.com:5432")
    span.set_attributes({"server.address": "db.example.com:5433"})
    assert _ended(span, ex) == {"server.address": "db.example.com:5433"}


class _FakeSpan:
    """A SERVER span outside the SDK: records writes; its attributes can be made unreadable."""

    def __init__(self, with_batch=True):
        from opentelemetry.trace import SpanKind

        self.kind = SpanKind.SERVER
        self.stored = {}
        self.unreadable = False
        if with_batch:
            self.set_attributes = self._set_attributes

    @property
    def attributes(self):
        if self.unreadable:
            raise RuntimeError("attributes")
        return dict(self.stored)

    def set_attribute(self, key, value):
        self.stored[key] = value

    def _set_attributes(self, attributes):
        self.stored.update(attributes)


def test_unreadable_attributes_after_start_split_the_address_but_add_no_port():
    from staffops_otel_helper.processors import ServerAddressProcessor

    span = _FakeSpan()
    ServerAddressProcessor().on_start(span)
    span.unreadable = True
    span.set_attribute("server.address", "h:8080")
    span.set_attributes({"server.address": "g:8080"})
    assert span.stored == {"server.address": "g"}


def test_a_span_without_set_attributes_gets_only_the_set_attribute_wrap():
    from staffops_otel_helper.processors import ServerAddressProcessor

    span = _FakeSpan(with_batch=False)
    ServerAddressProcessor().on_start(span)
    assert not hasattr(span, "set_attributes")
    span.set_attribute("server.address", "h:8080")
    assert span.stored == {"server.address": "h", "server.port": 8080}


def test_a_span_with_slots_keeps_the_start_split():
    from opentelemetry.trace import SpanKind

    from staffops_otel_helper.processors import ServerAddressProcessor

    class Slotted:
        __slots__ = ("stored",)
        kind = SpanKind.SERVER

        def __init__(self):
            self.stored = {"server.address": "h:8080"}

        @property
        def attributes(self):
            return dict(self.stored)

        def set_attribute(self, key, value):
            self.stored[key] = value

    span = Slotted()
    ServerAddressProcessor().on_start(span)  # the wrap is refused (AttributeError), never raised
    assert span.stored == {"server.address": "h", "server.port": 8080}


def test_processor_never_raises():
    from opentelemetry.trace import SpanKind

    from staffops_otel_helper.processors import ServerAddressProcessor

    ServerAddressProcessor().on_start(object())  # no kind: left alone

    class Broken:
        kind = SpanKind.SERVER

        @property
        def attributes(self):
            raise RuntimeError("attributes")

    ServerAddressProcessor().on_start(Broken())  # reported once, never raised
    assert ServerAddressProcessor().force_flush() is True


def test_setup_installs_the_server_address_processor():
    from opentelemetry.sdk.resources import Resource

    from staffops_otel_helper.config import TelemetryOptions
    from staffops_otel_helper.processors import ServerAddressProcessor
    from staffops_otel_helper.tracing import build_tracer_provider

    provider = build_tracer_provider(Resource.create({}), TelemetryOptions(service_name="svc"))
    try:
        processors = provider._active_span_processor._span_processors  # noqa: SLF001 - the SDK's processor list
        assert any(isinstance(p, ServerAddressProcessor) for p in processors)
    finally:
        provider.shutdown()


_SCRIPT = textwrap.dedent("""
    import json
    from opentelemetry import trace
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from staffops_otel_helper import TelemetryOptions, setup_telemetry
    setup_telemetry(TelemetryOptions(service_name="svc"))
    ex = InMemorySpanExporter()
    trace.get_tracer_provider().add_span_processor(SimpleSpanProcessor(ex))
    from fastapi import FastAPI
    from starlette.testclient import TestClient
    app = FastAPI()

    @app.get("/items")
    def items():
        return {"ok": True}

    # Starlette's TestClient puts the URL's host and port in scope["server"], as uvicorn puts the socket's.
    TestClient(app, base_url="http://testserver:8080").get("/items")
    from opentelemetry.instrumentation import _semconv
    metric_keys = sorted(set(_semconv._server_duration_attrs_new) | set(_semconv._server_active_requests_count_attrs_new))
    servers = [{k: v for k, v in s.attributes.items()} for s in ex.get_finished_spans()
               if s.kind == trace.SpanKind.SERVER]
    print(json.dumps({"servers": servers, "port_types": [type(s.get("server.port")).__name__ for s in servers],
                      "metric_keys": metric_keys}))
""")


@pytest.mark.parametrize("opt_in", [None, "http/dup"])
def test_fastapi_server_span_address_is_the_host(opt_in):
    """The real contrib ASGI path, on both CI legs (contrib 0.63b0 and the latest)."""
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")  # starlette's TestClient
    env = {k: v for k, v in os.environ.items() if not k.startswith("OTEL_")}
    env["OTEL_HELPER_METRICS_PORT"] = "0"
    if opt_in:
        env["OTEL_SEMCONV_STABILITY_OPT_IN"] = opt_in
    proc = subprocess.run([sys.executable, "-c", _SCRIPT], env=env, capture_output=True, text=True,
                          check=True, timeout=120)
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    assert len(result["servers"]) == 1, result
    server = result["servers"][0]
    assert server["server.address"] == "testserver", server
    assert server["server.port"] == 8080, server
    assert result["port_types"] == ["int"]
    if opt_in == "http/dup":
        # The old generation's http.host is a host header (host:port by its definition): not touched.
        assert server.get("http.host") in (None, "testserver:8080"), server
    # The contrib HTTP server metrics carry no server.address or server.port (stable generation):
    # if a contrib release adds them, they need the same split.
    assert "server.address" not in result["metric_keys"] and "server.port" not in result["metric_keys"]
