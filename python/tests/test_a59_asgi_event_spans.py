"""A59 (2026-12-01): no ASGI ``http receive`` / ``http send`` INTERNAL spans by default.

Contract design D16, amendment of 2026-12-01 (task A59): the helper passes
``exclude_spans=["receive", "send"]`` to contrib FastAPI, through
``setup_telemetry()`` (the patched class) and ``instrument_fastapi(app)``;
``TelemetryOptions.asgi_event_spans=True`` (or ``instrument_fastapi(app,
asgi_event_spans=True)``) keeps them. The server span, its status and the
HTTP server duration are unchanged.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap

import pytest

from staffops_otel_helper import TelemetryOptions, instrument_fastapi
from staffops_otel_helper.instrumentation import _fastapi_kwargs

_PRELUDE = """
import os
if os.environ.get("PARITY_COVERAGE_DATA"):
    import coverage
    _cov = coverage.Coverage(data_file=os.environ["PARITY_COVERAGE_DATA"], data_suffix=True,
                             source=["staffops_otel_helper"], config_file=False)
    _cov.start()
    import atexit
    atexit.register(lambda: (_cov.stop(), _cov.save()))
import json, re
from opentelemetry import trace
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

def record():
    exp = InMemorySpanExporter()
    trace.get_tracer_provider().add_span_processor(SimpleSpanProcessor(exp))
    return exp

def routes(app):
    from fastapi.responses import StreamingResponse
    @app.post("/orders")
    async def orders(body: dict):
        return {"ok": True}
    @app.get("/fail", status_code=500)
    async def fail():
        return {"ok": False}
    @app.get("/stream")
    async def stream():
        async def chunks():
            for part in (b"a", b"b", b"c"):
                yield part
        return StreamingResponse(chunks())
    return app

def counted():
    from starlette.testclient import TestClient
    from staffops_otel_helper import metrics_app
    total = 0.0
    for line in TestClient(metrics_app()).get("/").text.splitlines():
        if re.match(r"^http_server_request_duration[a-z_]*_count[{ ]", line):
            total += float(line.split()[-1])
    return total

def call(app, exp):
    from fastapi.testclient import TestClient
    c = TestClient(app)
    statuses = [c.post("/orders", json={"id": 1}).status_code, c.get("/fail").status_code,
                c.get("/stream").status_code]
    spans = [{"name": s.name, "kind": s.kind.name, "status": s.attributes.get("http.response.status_code"),
              "error": s.attributes.get("error.type"), "ended": s.end_time is not None}
             for s in exp.get_finished_spans() if s.instrumentation_scope.name.startswith("opentelemetry.")]
    print("OUT " + json.dumps({"statuses": statuses, "spans": spans, "counted": counted()}), flush=True)
"""


def _run(body: str) -> dict:
    env = {k: v for k, v in os.environ.items() if not (k.startswith("OTEL_") or k in ("SERVICE_NAME", "ENVIRONMENT"))}
    env.update({"OTEL_SERVICE_NAME": "a59", "OTEL_HELPER_METRICS_PORT": "0"})
    proc = subprocess.run([sys.executable, "-c", _PRELUDE + textwrap.dedent(body)], env=env,
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(next(x for x in proc.stdout.splitlines() if x.startswith("OUT "))[4:])


def _internal(out: dict) -> list[str]:
    return sorted({s["name"] for s in out["spans"] if s["kind"] == "INTERNAL"})


def _servers(out: dict) -> list:
    return [(s["name"], s["status"], s["error"]) for s in out["spans"] if s["kind"] == "SERVER"]


_SERVERS = [("POST /orders", 200, None), ("GET /fail", 500, "500"), ("GET /stream", 200, None)]


def test_setup_telemetry_leaves_the_asgi_message_spans_out():
    pytest.importorskip("fastapi")
    out = _run("""
        from staffops_otel_helper import setup_telemetry
        setup_telemetry()
        exp = record()
        from fastapi import FastAPI
        call(routes(FastAPI()), exp)
    """)
    assert out["statuses"] == [200, 500, 200]
    assert _internal(out) == [], out
    assert _servers(out) == _SERVERS, "server spans, their status and error.type unchanged"
    assert all(s["ended"] for s in out["spans"])
    assert out["counted"] == 3.0, "the HTTP server duration still counts every request"


def test_option_keeps_the_asgi_message_spans():
    pytest.importorskip("fastapi")
    out = _run("""
        from staffops_otel_helper import TelemetryOptions, setup_telemetry
        setup_telemetry(TelemetryOptions(asgi_event_spans=True))
        exp = record()
        from fastapi import FastAPI
        call(routes(FastAPI()), exp)
    """)
    assert {"GET /fail http send", "GET /stream http send", "POST /orders http receive",
            "POST /orders http send"} <= set(_internal(out)), out
    assert _servers(out) == _SERVERS
    assert out["counted"] == 3.0


@pytest.mark.parametrize("setup_value, call_value, kept", [
    (False, None, False), (True, None, True), (True, False, False), (False, True, True)])
def test_instrument_fastapi_for_an_app_imported_before_setup(setup_value, call_value, kept):
    pytest.importorskip("fastapi")
    out = _run(f"""
        from fastapi import FastAPI  # imported BEFORE setup (P11)
        from staffops_otel_helper import TelemetryOptions, instrument_fastapi, setup_telemetry
        app = routes(FastAPI())
        setup_telemetry(TelemetryOptions(asgi_event_spans={setup_value!r}))
        exp = record()
        assert instrument_fastapi(app, {call_value!r}) is app
        call(app, exp)
    """)
    assert bool(_internal(out)) is kept, out
    assert _servers(out) == _SERVERS


def test_kwargs_and_type_checks():
    assert _fastapi_kwargs(False) == {"exclude_spans": ["receive", "send"]}
    assert _fastapi_kwargs(True) == {}
    with pytest.raises(ValueError, match="asgi_event_spans must be a bool"):
        TelemetryOptions(service_name="s", asgi_event_spans="yes").resolve_from_env()
    with pytest.raises(TypeError, match="asgi_event_spans must be a bool or None"):
        instrument_fastapi(object(), "yes")


def test_option_recorded_only_when_fastapi_was_instrumented_here():
    """Review LOW: FastAPI instrumented by other code first keeps instrument_fastapi()'s default."""
    pytest.importorskip("fastapi")
    out = _run("""
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
        FastAPIInstrumentor().instrument()  # other code, contrib defaults
        from staffops_otel_helper import TelemetryOptions, setup_telemetry
        from staffops_otel_helper import instrumentation
        setup_telemetry(TelemetryOptions(asgi_event_spans=True))
        print("OUT " + json.dumps({"kept": instrumentation._asgi_event_spans[0]}), flush=True)
    """)
    assert out == {"kept": False}
