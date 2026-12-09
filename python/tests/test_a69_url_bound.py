"""A69: a query on a span has at most 2048 bytes, cut between two parameters only (design D1, amendment 2026-12-09)."""

import json
import os
import subprocess
import sys
import textwrap
import time

import pytest

from staffops_otel_helper._url_redaction import MAX_QUERY, _redact_url, redact_attribute, redact_query


def _size(text):
    return len(text.encode())


@pytest.mark.parametrize("part", ["sig=", "sig=s3cr3t", "a", "a=1", "", "é=ü€", "%73ig=s3cr3t", "a=" + "%20" * 300])
def test_every_result_is_whole_parameters(part):
    want = redact_query(part)
    for repeat in (1, 2, 150, 157, 158, 200, 400, 1_000_000 // (_size(part) + 1)):
        started = time.perf_counter()
        got = redact_query(f"{part}&" * repeat)
        assert time.perf_counter() - started < 2, repeat
        assert _size(got) <= MAX_QUERY, repeat
        whole = f"{want}&" * repeat
        if _size(whole) <= MAX_QUERY:
            assert got == whole, "a result that fits is written as before"
        else:
            *kept, closing = got.split("&")
            assert closing == "REDACTED" and set(kept) == {want}, repeat
        assert redact_query(got) == got, "a second pass changes nothing"


def test_every_length_around_the_limit():
    for n in range(MAX_QUERY - 30, MAX_QUERY + 10):
        raw = "page=2&v=" + "x" * (n - len("page=2&v="))
        assert redact_query(raw) == (raw if n <= MAX_QUERY else "page=2&REDACTED"), n
        more = redact_query(raw + "&sig=s3cr3t")
        assert _size(more) <= MAX_QUERY and "s3cr3t" not in more, n
    assert redact_query("sig=" + "s" * 1_000_000 + "&a=1") == "sig=REDACTED&a=1", "a long redacted value costs nothing"
    assert redact_query("é" * 1025) == "REDACTED", "bytes, not characters"
    assert redact_query("é" * 1024) == "é" * 1024
    assert redact_query("%" * 5000 + "=1") == "REDACTED"


def test_urls_and_fragments():
    long = "sig=&" * 1000
    assert _redact_url(f"https://h/p?a=1#{long}") == "https://h/p?a=1#REDACTED"
    assert _redact_url(f"https://h/p#{long}") == "https://h/p#REDACTED"
    assert _redact_url(f"https://h/p#{long}?sig=s") == "https://h/p#REDACTED?sig=REDACTED"
    assert _redact_url("https://h/#/cb?access_token=t") == "https://h/#/cb?access_token=REDACTED"
    assert _redact_url(f"https://h/p?a=1#{long[:MAX_QUERY]}") == f"https://h/p?a=1#{long[:MAX_QUERY]}"
    assert _redact_url(f"https://h/{long}?a=1") == "https://h/REDACTED?a=1", "one path segment above 2048 bytes (A71)"
    for key in ("url.query", "url.full", "http.url", "http.target"):
        value = long if key == "url.query" else f"/p?{long}"
        assert _size(redact_attribute(key, value)) <= MAX_QUERY + len("/p?"), key


_SCRIPT = textwrap.dedent("""
    import asyncio, json, threading, time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from opentelemetry import trace
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from staffops_otel_helper import TelemetryOptions, setup_telemetry
    setup_telemetry(TelemetryOptions(service_name="svc"))
    ex = InMemorySpanExporter()
    trace.get_tracer_provider().add_span_processor(SimpleSpanProcessor(ex))
    from fastapi import FastAPI, Request
    import httpx, requests
    app = FastAPI()
    seen = []

    @app.get("/items")
    def items(request: Request):
        seen.append(len(request.url.query))
        return {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def do_GET(self):
            self.send_response(200); self.send_header("Content-Length", "0"); self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def serve(query):
        sent = []
        async def receive(): return {"type": "http.request", "body": b"", "more_body": False}
        async def send(message): sent.append(message)
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "scheme": "http",
                 "path": "/items", "raw_path": b"/items", "query_string": query.encode(), "root_path": "",
                 "headers": [(b"host", b"h")], "client": ("127.0.0.1", 1), "server": ("127.0.0.1", 80)}
        asyncio.run(app(scope, receive, send))
        return sent[0]["status"]

    out = []
    for unit in ("sig=&", "a&", "a=1&", "%C3%A9=1&", "?", "a;", "%"):
        query = unit * (1_000_000 // len(unit))
        started = time.process_time()
        status = serve(query)
        out.append(["server", unit, time.process_time() - started, status, seen[-1] == len(query)])
    for unit in ("sig=&", "a=1&"):
        query = unit * (40_000 // len(unit))
        requests.get(f"{base}/x?{query}", timeout=20)
        httpx.get(f"{base}/x?{query}", timeout=20)
        requests.get(f"{base}/x?a=1#{query}", timeout=20)
    server.shutdown()
    keys = ("url.full", "http.url", "url.query", "http.target")
    sizes = [[s.kind.name, k, len(v.encode())] for s in ex.get_finished_spans() for k, v in s.attributes.items() if k in keys]
    print(json.dumps({"out": out, "sizes": sizes, "total": sum(len(s.to_json()) for s in ex.get_finished_spans())}))
""")


@pytest.mark.parametrize("opt_in", [None, "http/dup"])
def test_real_instrumentations_stay_bounded(opt_in):
    """1 MB queries through FastAPI, 40 kB through requests and httpx, the older keys too."""
    for module in ("fastapi", "httpx", "requests"):
        pytest.importorskip(module)
    env = {k: v for k, v in os.environ.items() if not k.startswith("OTEL_")}
    env["OTEL_HELPER_METRICS_PORT"] = "0"
    if opt_in:
        env["OTEL_SEMCONV_STABILITY_OPT_IN"] = opt_in
    proc = subprocess.run([sys.executable, "-c", _SCRIPT], env=env, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr[-2000:]
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    for side, unit, seconds, status, whole in result["out"]:
        assert status == 200 and whole, (unit, "the application gets the whole query")
        assert seconds < 5, (unit, seconds)
    assert {key for _, key, _ in result["sizes"]} >= ({"url.full", "url.query"} if not opt_in else
                                                      {"url.full", "url.query", "http.url", "http.target"})
    for kind, key, size in result["sizes"]:
        assert size <= MAX_QUERY + 60, (kind, key, size)
    assert len([1 for kind, key, _ in result["sizes"] if key == "url.full"]) == 6
