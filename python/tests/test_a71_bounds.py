"""A71: bounded failure texts and URL paths (design D15 and D1, amendments 2026-12-09)."""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import textwrap
import time

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind, Status, StatusCode

from staffops_otel_helper import _failure, record_failure
from staffops_otel_helper._record_text import safe_aws_text, safe_redis_text
from staffops_otel_helper._text_bound import (CUT_MARKER, MAX_SCAN, MAX_STACK_BYTES, MAX_TEXT, WINDOW_ELIDED, cut_middle,
                                              cut_text, scan_window)
from staffops_otel_helper._url_redaction import (MAX_PATH, UrlQueryRedactionProcessor, _redact_url, bound_path,
                                                 bounded_stack, bounded_text, redact_attribute)

X = "x"


@pytest.mark.parametrize("text, want", [
    ("boom", "boom"),
    ("", ""),
    (X * MAX_TEXT, X * MAX_TEXT),
    (X * (MAX_TEXT + 1), X * MAX_TEXT + CUT_MARKER),
    (X * 1_000_000, X * MAX_TEXT + CUT_MARKER),
    (X * (MAX_TEXT - 1) + "é" + X * 9, X * (MAX_TEXT - 1) + "é" + CUT_MARKER),  # characters, not bytes
    (X * (MAX_TEXT - 1) + "%41" + X, X * (MAX_TEXT - 1) + CUT_MARKER),
    (X * (MAX_TEXT - 2) + "%41" + X, X * (MAX_TEXT - 2) + CUT_MARKER),
    (X * (MAX_TEXT - 3) + "%41" + X, X * (MAX_TEXT - 3) + "%41" + CUT_MARKER),
    (X * MAX_TEXT + CUT_MARKER, X * MAX_TEXT + CUT_MARKER),
    (X * (MAX_TEXT - 2) + CUT_MARKER, X * (MAX_TEXT - 2) + CUT_MARKER),
    (X * (MAX_TEXT + 1) + CUT_MARKER, X * MAX_TEXT + CUT_MARKER),
    (X * (MAX_TEXT - 2) + "%%" + X, X * (MAX_TEXT - 2) + CUT_MARKER),  # review L5: no % is kept
    (X * (MAX_TEXT - 4) + "%4%%" + X, X * (MAX_TEXT - 4) + CUT_MARKER),
    (X * (MAX_TEXT - 4) + "%41%4" + X, X * (MAX_TEXT - 4) + "%41" + CUT_MARKER),
])
def test_cut_text(text, want):
    assert cut_text(text) == want
    assert cut_text(want) == want, "a second pass changes nothing"


def test_cut_text_marks_a_scan_cut_and_reads_no_more():
    assert cut_text("short", cut=True) == "short" + CUT_MARKER
    assert cut_text("short" + CUT_MARKER, cut=True) == "short" + CUT_MARKER
    huge = "%" * 50_000_000
    started = time.perf_counter()
    for _ in range(100):
        cut_text(huge)
    assert time.perf_counter() - started < 0.5


def test_the_a52_texts_never_cut_inside_an_escape():
    for clean in (safe_aws_text, safe_redis_text):
        got = clean(X * (MAX_TEXT - 1) + "%41" + X * 10)
        assert got == X * (MAX_TEXT - 1) + CUT_MARKER, clean.__name__
        assert cut_text(got) == got, "the record channel keeps an A52 text"


def test_bounded_text_redacts_then_cuts():
    text = "GET https://h/p?X-Amz-Signature=s3cr3t&a=1 failed " + "y" * 1_000_000 + "&sig=late"
    started = time.perf_counter()
    got = bounded_text(text)
    assert time.perf_counter() - started < 0.5
    assert got.startswith("GET https://h/p?X-Amz-Signature=REDACTED&a=1 failed ") and got.endswith(CUT_MARKER)
    assert len(got) == MAX_TEXT + len(CUT_MARKER) and "s3cr3t" not in got
    # A listed value that crosses the cut is redacted before the cut.
    crossing = X * (MAX_TEXT - 10) + "&sig=" + "s" * 100
    assert "s" * 6 not in bounded_text(crossing) and bounded_text(crossing).endswith(CUT_MARKER)
    # Masking makes a text shorter: the scan window's end is still marked.
    shrunk = "?sig=" + "s" * (MAX_SCAN + 10) + "&a=1"
    assert bounded_text(shrunk) == "?sig=REDACTED" + CUT_MARKER
    assert bounded_text("plain") == "plain" and bounded_text(None) is None


def test_bounded_stack_masks_the_tail_and_drops_the_join():
    head = "Traceback (most recent call last):\n" + "  File \"a.py\", line 1, in f\n" * 400
    middle = "y" * 100_000
    tail = "\n".join(f'  File "b.py", line {i}, in g' for i in range(300)) + "\nError: GET /p?access_token=s3cr3t"
    stack = head + middle + "\n" + tail
    started = time.perf_counter()
    got = bounded_stack(stack)
    assert time.perf_counter() - started < 0.5
    assert len(got.encode()) <= MAX_STACK_BYTES
    assert "access_token=REDACTED" in got and "s3cr3t" not in got
    assert "y" * 10 not in got, "the joining line is removed"
    assert "lines elided by otel-helper" in got
    assert bounded_stack("short") == "short"
    assert scan_window("short") == "short"
    assert scan_window(X * 100_000) == WINDOW_ELIDED, "one line cut by both windows: nothing of it is read"


_CAUSE_TAIL = "\nThe above exception was the direct cause of the following exception:\n\nRuntimeError: fetch failed"


def _tail_starting_with(before: str, piece: str, then: str) -> str:
    """A stack whose last MAX_SCAN characters start with ``piece``: a cause line of 40000 characters before it."""
    filler = "T" * (MAX_SCAN - len(piece) - len(then) - len(_CAUSE_TAIL))
    return "ValueError: GET https://bucket.example/o?a=" + "Q" * 40_000 + before + piece + then + filler + _CAUSE_TAIL


@pytest.mark.parametrize("before, piece", [
    # The tail window starts inside a parameter name: "nature=" of "X-Amz-Signature=".
    ("&X-Amz-Sig", "nature=" + "f" * 64),
    # ... and inside a value.
    ("&X-Amz-Signature=" + "f" * 8, "f" * 56),
])
def test_bounded_stack_never_keeps_a_piece_the_tail_window_cut(before, piece):
    # A long value after it is masked to REDACTED: the tail shrinks, so its first line would survive the middle cut.
    secret = "f" * 40
    stack = _tail_starting_with(before, piece, "&X-Amz-Credential=")
    assert stack[-MAX_SCAN:].startswith(piece)
    got = bounded_stack(stack)
    assert secret not in got and len(got.encode()) <= MAX_STACK_BYTES
    assert got.endswith("RuntimeError: fetch failed")


def test_bounded_stack_drops_the_head_windows_last_piece():
    stack = "Traceback:\n" + "  frame\n" * 10 + "Error: ?a=" + "Q" * (MAX_SCAN - 100) + "&sig" + "=" + "s" * 60_000 + "\nend"
    got = bounded_stack(stack)
    assert "s" * 20 not in got and "Q" * 20 not in got and got.endswith("end")
    assert WINDOW_ELIDED in scan_window(stack)


def test_cut_middle_is_bytes_and_stable():
    text = "\n".join(["é" * 50] * 1000)
    got = cut_middle(text)
    assert len(got.encode()) <= MAX_STACK_BYTES and cut_middle(got) == got


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.NOTSET)
        self.records = []

    def emit(self, record):
        self.records.append(record)


@pytest.fixture
def records():
    capture = _Capture()
    lg = logging.getLogger("staffops_otel_helper.failure")
    level = lg.level
    lg.addHandler(capture)
    yield capture.records
    lg.removeHandler(capture)
    lg.setLevel(level)


@pytest.fixture
def tracer():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(UrlQueryRedactionProcessor())
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    yield provider.get_tracer("a71"), exporter
    provider.shutdown()


def test_failure_records_are_bounded(tracer, records):
    tr, _ = tracer
    with tr.start_as_current_span("op"):
        record_failure(ValueError("s" * 1_000_000))
    (record,) = records
    want = "s" * MAX_TEXT + CUT_MARKER
    assert record.getMessage() == want and getattr(record, "exception.message") == want
    assert len(getattr(record, "exception.stacktrace").encode()) <= MAX_STACK_BYTES
    assert "ValueError" in getattr(record, "exception.stacktrace")


def test_every_record_path_passes_the_bound(tracer, records):
    tr, _ = tracer
    with tr.start_as_current_span("db") as span:
        _failure.emit_exception_record(span, "m" * 100_000, {"exception.type": "E", "exception.message": "m" * 100_000,
                                                            "exception.stacktrace": "line\n" * 100_000})
    (record,) = records
    assert len(record.getMessage()) == MAX_TEXT + len(CUT_MARKER)
    assert len(getattr(record, "exception.message")) == MAX_TEXT + len(CUT_MARKER)
    assert len(getattr(record, "exception.stacktrace").encode()) <= MAX_STACK_BYTES


def test_status_descriptions_and_exception_events_are_bounded(tracer):
    tr, exporter = tracer
    huge = "GET https://h/p?sig=s3cr3t " + "z" * 1_000_000
    with tr.start_as_current_span("client", kind=SpanKind.CLIENT) as span:
        span.set_status(Status(StatusCode.ERROR, huge))
        span.record_exception(RuntimeError(huge))
        span.add_event("exception", {"exception.message": huge, "exception.stacktrace": huge, "other": "keep"})
    (s,) = exporter.get_finished_spans()
    assert s.status.description == bounded_text(huge) and len(s.status.description) == MAX_TEXT + len(CUT_MARKER)
    assert "s3cr3t" not in s.status.description
    assert "RuntimeError: GET https://h/p?sig=REDACTED" in s.events[0].attributes["exception.stacktrace"]
    for event in s.events:
        assert len(event.attributes["exception.message"]) == MAX_TEXT + len(CUT_MARKER)
        assert len(event.attributes["exception.stacktrace"].encode()) <= MAX_STACK_BYTES
        assert "s3cr3t" not in json.dumps(dict(event.attributes))
    assert s.events[-1].attributes["other"] == "keep"


SEG = "/abcdefghi"


@pytest.mark.parametrize("path, want", [
    ("/orders/1", "/orders/1"),
    ("", ""),
    ("/" + "a" * (MAX_PATH - 1), "/" + "a" * (MAX_PATH - 1)),
    ("/" + "a" * MAX_PATH, "/REDACTED"),
    ("/orders" + SEG * 400, "/orders" + SEG * 203 + "/REDACTED"),
    ("a" * 3000, "REDACTED"),
    ("/a" * 1019 + "/" + "b" * 20, "/a" * 1019 + "/REDACTED"),
    ("/" + "a" * 2039 + "/" + "b" * 10, "/REDACTED"),
    ("/" + "a" * 2038 + "/" + "b" * 10, "/" + "a" * 2038 + "/REDACTED"),
    ("/x" + "/éé" * 600, "/x" + "/éé" * 407 + "/REDACTED"),
    ("/%E2%82%AC" * 300, "/%E2%82%AC" * 203 + "/REDACTED"),
])
def test_bound_path(path, want):
    got = bound_path(path)
    assert got == want
    assert len(got.encode()) <= MAX_PATH and bound_path(got) == got


def test_bound_path_time():
    started = time.perf_counter()
    bound_path("/" * 1_000_000)
    bound_path("é" * 1_000_000)
    assert time.perf_counter() - started < 0.5


def test_urls_keep_query_and_fragment_next_to_a_cut_path():
    path = "/orders" + SEG * 400
    cut = "/orders" + SEG * 203 + "/REDACTED"
    assert _redact_url("https://h.example:8443/a/b?sig=x&a=1#f") == "https://h.example:8443/a/b?sig=REDACTED&a=1#f"
    assert _redact_url(f"https://u@h{path}?sig=s3cr3t&a=1#frag") == f"https://u@h{cut}?sig=REDACTED&a=1#frag"
    assert _redact_url(f"http://h{path}#frag") == f"http://h{cut}#frag"
    assert _redact_url("http://" + "h" * 3000) == "http://" + "h" * 3000, "no path: the authority is not cut"
    assert redact_attribute("url.path", path) == cut
    assert redact_attribute("http.target", f"{path}?sig=s") == f"{cut}?sig=REDACTED"
    assert redact_attribute("http.url", f"http://h{path}?a=1") == f"http://h{cut}?a=1"
    for key, value in (("url.path", "/a/b"), ("url.full", "http://h/a?b=1"), ("http.target", "/a?b=1")):
        assert redact_attribute(key, value) == value, "an ordinary URL is unchanged"


def test_a_scheme_only_at_the_start_and_never_in_http_target():
    """Review M1: "x://" inside a path is no scheme; http.target is never a URL."""
    target = "/" + "a/" * 3000 + "x://h/y?q=1"
    want = "/a" * 1019 + "/REDACTED?q=1"
    assert redact_attribute("http.target", target) == want
    assert redact_attribute("http.url", target) == want
    assert redact_attribute("url.full", target) == want
    absolute = "http://h" + "/a" * 1500
    assert redact_attribute("http.target", absolute + "?q=1") == bound_path(absolute) + "?q=1", "a path as a whole"


def test_fail_closed_values_have_bounded_paths():
    """Review L1: a failed redaction writes no path above 2048 bytes."""
    from staffops_otel_helper._url_redaction import _closed_attribute
    path = "/orders" + SEG * 400
    assert _closed_attribute("url.full", f"https://u@h{path}?sig=s") == "https://h/REDACTED?REDACTED"
    assert _closed_attribute("http.url", f"http://h{path}") == "http://h/REDACTED"
    assert _closed_attribute("http.target", f"{path}?a=1") == "/REDACTED?REDACTED"
    assert _closed_attribute("url.path", path) == "/REDACTED"
    assert _closed_attribute("url.path", "/a/b") == "/a/b"
    assert _closed_attribute("url.full", "http://h/a?b=1") == "http://h/a?REDACTED"


_SCRIPT = textwrap.dedent("""
    import asyncio, json, threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from opentelemetry import trace
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from staffops_otel_helper import TelemetryOptions, setup_telemetry
    setup_telemetry(TelemetryOptions(service_name="svc"))
    ex = InMemorySpanExporter()
    trace.get_tracer_provider().add_span_processor(SimpleSpanProcessor(ex))
    from fastapi import FastAPI
    import requests
    app = FastAPI()

    @app.get("/files/{rest:path}")
    def files(rest: str):
        return {"n": len(rest)}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def do_GET(self):
            self.send_response(200); self.send_header("Content-Length", "0"); self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    path = "/files" + "/abcdefghi" * 400
    sent = []
    async def receive(): return {"type": "http.request", "body": b"", "more_body": False}
    async def send(message): sent.append(message)
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "scheme": "http",
             "path": path, "raw_path": path.encode(), "query_string": b"a=1", "root_path": "",
             "headers": [(b"host", b"h")], "client": ("127.0.0.1", 1), "server": ("127.0.0.1", 80)}
    asyncio.run(app(scope, receive, send))
    requests.get(f"http://127.0.0.1:{server.server_address[1]}{path}?sig=s3cr3t", timeout=20)
    server.shutdown()
    print(json.dumps({"status": sent[0]["status"],
                      "spans": [[s.kind.name, s.name, dict(s.attributes)] for s in ex.get_finished_spans()]}))
""")


@pytest.mark.parametrize("opt_in", [None, "http/dup"])
def test_real_requests_bound_the_path_and_keep_the_route(opt_in):
    for module in ("fastapi", "requests"):
        pytest.importorskip(module)
    env = {k: v for k, v in os.environ.items() if not k.startswith("OTEL_")}
    env["OTEL_HELPER_METRICS_PORT"] = "0"
    if opt_in:
        env["OTEL_SEMCONV_STABILITY_OPT_IN"] = opt_in
    proc = subprocess.run([sys.executable, "-c", _SCRIPT], env=env, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr[-2000:]
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    assert result["status"] == 200
    cut = "/files" + "/abcdefghi" * 203 + "/REDACTED"
    server = [s for s in result["spans"] if s[0] == "SERVER"]
    client = [s for s in result["spans"] if s[0] == "CLIENT"]
    assert len(server) == 1 and len(client) == 1
    _, name, attrs = server[0]
    assert name == "GET /files/{rest:path}" and attrs["http.route"] == "/files/{rest:path}"
    assert attrs["url.path"] == cut
    if opt_in:
        assert attrs["http.target"] in (cut, f"{cut}?a=1")  # with or without the query, by contrib release
    _, _, attrs = client[0]
    assert attrs["url.full"].endswith(f"{cut}?sig=REDACTED")
    if opt_in:
        assert attrs["http.url"].endswith(f"{cut}?sig=REDACTED")
