"""specs/scope-filter task SFT5 (design SF-D6.b, SF-D9, SF-D11, SF-D12): disabled tracers in Python.

``TelemetryOptions.disabled_tracers`` makes the helper's TracerProvider hand a
disabled tracer to the matching names: its spans record nothing and carry the
parent's span context. The shared fixture (``parity/cases.json``, kind
``scope_filter``) covers the matching grammar and the parent links; these
tests cover what it cannot: every Python context API, wrappers, the A37
records, the explicit failure API, httpx, logs and exemplars, the opt-in
re-scoping order, validation and diagnostics.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
import textwrap
import threading
from concurrent import futures
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.propagate import inject
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import NonRecordingSpan, SpanContext, SpanKind, StatusCode, TraceFlags

from staffops_otel_helper import TelemetryOptions, record_failure, setup_telemetry, shutdown_telemetry, traced
from staffops_otel_helper import _diag, _scope_filter
from staffops_otel_helper._exception_detail import HelperTracerProvider, _ExceptionDetailTracer
from staffops_otel_helper._scope_filter import (
    DISABLED_TRACER,
    DisabledTracer,
    TracerMatcher,
    build_matcher,
    glob_intersect,
    glob_match,
    normalize_patterns,
)
from staffops_otel_helper._spans import parent_context_span

FAILURE_LOGGER = "staffops_otel_helper.failure"
REMOTE = SpanContext(0x4BF92F3577B34DA6A3CE929D0E0E4736, 0x00F067AA0BA902B7, is_remote=True,
                     trace_flags=TraceFlags(TraceFlags.SAMPLED))
LIB = "kiota.like"


# ── fixtures ──────────────────────────────────────────────────────────────────

class _Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.NOTSET)
        self.records: list[tuple[logging.LogRecord, SpanContext]] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append((record, trace.get_current_span().get_span_context()))


@pytest.fixture
def records():
    capture = _Capture()
    lg = logging.getLogger(FAILURE_LOGGER)
    lg.addHandler(capture)
    yield capture
    lg.removeHandler(capture)


def _setup(patterns, **kwargs):
    """setup_telemetry with ``disabled_tracers``; returns the in-memory exporter on the installed provider."""
    kwargs.setdefault("metric_exporters", ["none"])
    setup_telemetry(TelemetryOptions(service_name="s", disabled_tracers=patterns, **kwargs))
    exporter = InMemorySpanExporter()
    trace.get_tracer_provider().add_span_processor(SimpleSpanProcessor(exporter))
    return exporter


def _provider(patterns):
    exporter = InMemorySpanExporter()
    provider = HelperTracerProvider(disabled_tracers=build_matcher(patterns))
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    return provider, exporter


def _helper_lines(caplog, level=logging.INFO):
    return [r.getMessage() for r in caplog.records
            if r.name.startswith("staffops_otel_helper") and r.levelno >= level]


# ── matching (SF2, SF5, design SF-D4) ────────────────────────────────────────

@pytest.mark.parametrize("pattern, name, want", [
    ("parity.lib", "parity.lib", True),
    ("parity.li", "parity.lib", False),        # anchored at the end
    ("arity.lib", "parity.lib", False),        # anchored at the start
    ("Parity.Lib", "parity.lib", False),       # case-sensitive
    ("a*c", "a/b.c", True),                    # * crosses / and .
    ("github.com/microsoft/*", "github.com/microsoft/kiota-http-go", True),
    ("parity.li?", "parity.lib", True),
    ("parity.li?", "parity.li", False),        # ? is exactly one character
    ("parity.li?", "parity.libs", False),
    ("x?", "xé", True),                        # one code point, not one byte
    ("x??", "xé", False),
    ("[ab]", "a", False),                      # not fnmatch: brackets are literal
    ("[ab]", "[ab]", True),
    ("*", "", True),
    ("", "", True),
    ("a*b*c", "aXbYbZc", True),
    ("a*b*c", "aXbYbZ", False),
    ("*.lib", "parity.lib", True),
    ("**", "anything", True),
])
def test_glob_match(pattern, name, want):
    """SF2: the contract glob, anchored, case-sensitive, ``*`` crosses ``/``, ``?`` one character."""
    assert glob_match(pattern, name) is want


@pytest.mark.parametrize("a, b, want", [
    ("*", "StaffOps.OtelHelper.*", True),
    ("StaffOps.*", "StaffOps.OtelHelper.*", True),
    ("StaffOps.OtelHelper.Sql", "StaffOps.OtelHelper.*", True),
    ("Staff?ps.*", "StaffOps.OtelHelper.*", True),
    ("staffops.*", "StaffOps.OtelHelper.*", False),  # case-sensitive
    ("parity.lib", "StaffOps.OtelHelper.*", False),
    ("*.Sql", "StaffOps.OtelHelper.*", True),
    ("StaffOps.OtelHelper.", "StaffOps.OtelHelper.*", True),  # empty suffix
    ("StaffOps.OtelHelper", "StaffOps.OtelHelper.*", False),
    ("a?c", "a*", True),
    ("ab", "a?c", False),
])
def test_glob_intersect(a, b, want):
    """SF7, SF10: some name matches both patterns (setup-time protected-prefix warning)."""
    assert glob_intersect(a, b) is want
    assert glob_intersect(b, a) is want


def test_patterns_trimmed_blank_ignored_duplicates_collapsed():
    """SF5: the contract list-item rules."""
    assert normalize_patterns(["", "  ", " parity.lib\t", "parity.lib", "x"]) == ("parity.lib", "x")
    assert build_matcher(["", " \n "]) is None
    assert build_matcher(None) is None
    assert build_matcher([]) is None


def test_name_only_version_schema_and_attributes_ignored():
    """SF2: a matching name is disabled whatever the version, schema URL and attributes."""
    provider, _ = _provider([LIB])
    assert provider.get_tracer(LIB, "1.0", "https://example.com/schema", {"a": 1}) is DISABLED_TRACER
    assert provider.get_tracer(instrumenting_module_name=LIB, instrumenting_library_version="2") is DISABLED_TRACER
    assert provider.get_tracer("other") is not DISABLED_TRACER


def test_protected_prefix_never_disabled():
    """SF10: StaffOps.OtelHelper.* stays enabled even under ``*``."""
    provider, exporter = _provider(["*"])
    assert provider.get_tracer("anything") is DISABLED_TRACER
    tracer = provider.get_tracer("StaffOps.OtelHelper.Sql")
    assert not isinstance(tracer, DisabledTracer)
    tracer.start_span("db").end()
    assert [s.name for s in exporter.get_finished_spans()] == ["db"]


def test_non_string_name_is_not_disabled():
    """SF2: only a str name can match (the SDK accepts and warns about others)."""
    matcher = TracerMatcher(("*",))
    assert matcher.disabled(None) is False
    assert matcher.disabled(b"x") is False


def test_matcher_is_not_fnmatch():
    """SF2, design SF-D4: the matcher reads ``[...]`` literally and never folds case (no ``fnmatch``)."""
    matcher = TracerMatcher(("[ab].lib", "Kiota.*"))
    assert matcher.disabled("[ab].lib") and not matcher.disabled("a.lib")
    assert matcher.disabled("Kiota.x") and not matcher.disabled("kiota.x")


def test_matcher_keeps_no_state_per_name():
    """No unbounded cache: the matcher holds its patterns only, whatever the names asked."""
    matcher = build_matcher(["lib.*"])
    assert not hasattr(matcher, "__dict__")
    for i in range(1000):
        matcher.disabled(f"lib.{i}")
    assert matcher.patterns == ("lib.*",)


# ── validation (SF1, SF5) ──────────────────────────────────────────────────

@pytest.mark.parametrize("value", ["parity.lib", {"parity.lib": 1}, ["ok", 3], [None], 7])
def test_invalid_value_fails_setup_naming_the_option(value):
    """SF5: a value that is not a list of strings fails setup (contract R8)."""
    with pytest.raises(ValueError, match="disabled_tracers"):
        setup_telemetry(TelemetryOptions(service_name="s", disabled_tracers=value))


def test_tuple_accepted():
    """SF1: a tuple of strings is a list of strings."""
    exporter = _setup(("parity.lib",))
    trace.get_tracer("parity.lib").start_span("x").end()
    assert exporter.get_finished_spans() == ()


@pytest.mark.parametrize("value", [None, [], ["", "  "]])
def test_no_usable_item_changes_nothing(value, caplog):
    """SF1: the same provider object as the global, the plain SDK tracers, no new diagnostic line."""
    caplog.set_level(logging.DEBUG, logger="staffops_otel_helper")
    exporter = _setup(value)
    provider = trace.get_tracer_provider()
    assert isinstance(provider, HelperTracerProvider) and provider.disabled_tracers is None
    tracer = trace.get_tracer("parity.lib")
    assert not isinstance(getattr(tracer, "_tracer", tracer), DisabledTracer)
    trace.get_tracer("parity.lib").start_span("x").end()
    assert [s.name for s in exporter.get_finished_spans()] == ["x"]
    assert not [line for line in _helper_lines(caplog) if "tracer" in line and "disabled" in line]


# ── the disabled span (SF3, design SF-D6.b) ──────────────────────────────────

def test_each_start_is_a_new_non_recording_span():
    """SF3: never the parent object, never a shared span (wrappers patch what they receive)."""
    parent = NonRecordingSpan(REMOTE)
    ctx = trace.set_span_in_context(parent, Context())
    first = DISABLED_TRACER.start_span("a", context=ctx)
    second = DISABLED_TRACER.start_span("b", context=ctx)
    assert first is not parent and second is not parent and first is not second
    assert type(first) is NonRecordingSpan and not first.is_recording()
    assert first.get_span_context() == REMOTE == second.get_span_context()
    assert DISABLED_TRACER.start_span("c", context=Context()) is not DISABLED_TRACER.start_span("c", context=Context())


def test_no_parent_gives_an_invalid_context():
    """SF3: without a valid parent the span context is invalid."""
    assert not DISABLED_TRACER.start_span("x", context=Context()).get_span_context().is_valid
    root = trace.set_span_in_context(trace.INVALID_SPAN, Context())
    assert not DISABLED_TRACER.start_span("x", context=root).get_span_context().is_valid


def test_context_holding_a_foreign_span_context_gives_an_invalid_one():
    """SF3: a span whose context is not a SpanContext yields an invalid span context, no exception."""
    class Odd(NonRecordingSpan):
        def get_span_context(self):
            return "not a span context"

    span = parent_context_span(trace.set_span_in_context(Odd(REMOTE), Context()))
    assert span.get_span_context() == trace.INVALID_SPAN_CONTEXT


def test_explicit_context_wins_over_the_current_one():
    """SF3: the explicit context passed in, else the current one."""
    token = otel_context.attach(trace.set_span_in_context(NonRecordingSpan(REMOTE), Context()))
    try:
        assert DISABLED_TRACER.start_span("x").get_span_context() == REMOTE
        assert not DISABLED_TRACER.start_span("x", context=Context()).get_span_context().is_valid
    finally:
        otel_context.detach(token)


def test_calls_on_the_disabled_span_change_nothing():
    """SF3: end, attributes, events, status and exceptions on the disabled span leave the parent alone."""
    provider, exporter = _provider([LIB])
    parent = provider.get_tracer("app").start_span("parent")
    span = provider.get_tracer(LIB).start_span("lib", context=trace.set_span_in_context(parent))
    span.set_attribute("k", "v")
    span.set_attributes({"k2": "v"})
    span.add_event("e")
    span.set_status(StatusCode.ERROR)
    span.record_exception(ValueError("boom"))
    span.update_name("renamed")
    span.end()
    parent.end()
    (done,) = exporter.get_finished_spans()
    assert done.name == "parent" and done.status.status_code is StatusCode.UNSET
    assert dict(done.attributes) == {} and list(done.events) == []


def _parent_ids(exporter, child_name):
    spans = {s.name: s for s in exporter.get_finished_spans()}
    return spans[child_name].parent


@pytest.mark.parametrize("api", ["start_as_current_span", "use_span", "set_span_in_context", "explicit"])
@pytest.mark.parametrize("parent_kind", ["local", "remote"])
def test_children_keep_the_original_parent(api, parent_kind):
    """SF3: every Python context API; a child from an enabled tracer, and the injected traceparent."""
    provider, exporter = _provider([LIB])
    app, lib = provider.get_tracer("app"), provider.get_tracer(LIB)
    if parent_kind == "local":
        parent = app.start_span("parent", context=Context())
        base = trace.set_span_in_context(parent, Context())
    else:
        parent = NonRecordingSpan(REMOTE)
        base = trace.set_span_in_context(parent, Context())
    carrier: dict = {}
    token = otel_context.attach(base)
    try:
        if api == "start_as_current_span":
            with lib.start_as_current_span("lib"):
                inject(carrier)
                app.start_span("child").end()
        elif api == "use_span":
            with trace.use_span(lib.start_span("lib"), end_on_exit=True):
                inject(carrier)
                app.start_span("child").end()
        elif api == "set_span_in_context":
            inner = otel_context.attach(trace.set_span_in_context(lib.start_span("lib")))
            try:
                inject(carrier)
                app.start_span("child").end()
            finally:
                otel_context.detach(inner)
        else:
            span = lib.start_span("lib", context=base)
            child_ctx = trace.set_span_in_context(span, Context())
            inject(carrier, context=child_ctx)
            app.start_span("child", context=child_ctx).end()
    finally:
        otel_context.detach(token)
    if parent_kind == "local":
        parent.end()
    want = parent.get_span_context()
    got = _parent_ids(exporter, "child")
    assert (got.trace_id, got.span_id) == (want.trace_id, want.span_id)
    assert got.is_remote is (parent_kind == "remote")
    assert "lib" not in {s.name for s in exporter.get_finished_spans()}
    _, trace_id, span_id, flags = carrier["traceparent"].split("-")
    assert int(span_id, 16) == want.span_id and int(trace_id, 16) == want.trace_id
    assert int(flags, 16) == int(want.trace_flags)


def test_proxy_tracer_obtained_before_setup_with_positional_arguments():
    """SF3: a module-level ProxyTracer from before setup resolves to the disabled tracer (positional args)."""
    early = trace.get_tracer(LIB, "1.18.0")
    assert isinstance(early, trace.ProxyTracer)
    exporter = _setup([LIB])
    app = trace.get_tracer("app")
    with app.start_as_current_span("parent") as parent:
        span = early.start_span("lib", None, SpanKind.CLIENT, {"a": 1}, None, None, False, False)
        assert not span.is_recording() and span.get_span_context() == parent.get_span_context()
        with early.start_as_current_span("lib2", None, SpanKind.INTERNAL, None, None, None, True, True, True):
            app.start_span("child").end()
    assert _parent_ids(exporter, "child").span_id == parent.get_span_context().span_id
    assert {s.name for s in exporter.get_finished_spans()} == {"parent", "child"}


def test_start_as_current_span_decorates_an_async_function():
    """SF3: as a decorator of an ``async def`` the disabled span is current while the coroutine runs.

    The parent reaches the coroutine only through the decorator's explicit context (the current context
    is empty), so a decorator that leaves the span before the coroutine runs gives the child no parent.
    """
    provider, exporter = _provider([LIB])
    lib, app = provider.get_tracer(LIB), provider.get_tracer("app")
    parent = app.start_span("parent", context=Context())

    @lib.start_as_current_span("lib", context=trace.set_span_in_context(parent, Context()))
    async def work():
        await asyncio.sleep(0)
        app.start_span("child").end()

    assert not trace.get_current_span().get_span_context().is_valid
    asyncio.run(work())
    parent.end()
    child = _parent_ids(exporter, "child")
    assert child is not None and child.span_id == parent.get_span_context().span_id


@pytest.mark.parametrize("name", [None, ""])
def test_falsy_tracer_name_is_matched_as_the_empty_name(name):
    """SF2: a None or empty name is exported under scope "" by the SDK, so ``*`` (or ``""``) disables it."""
    for patterns in (["*"], [""], ["?*"]):
        provider, exporter = _provider(patterns)
        tracer = provider.get_tracer(name)
        if patterns == ["?*"]:  # one character at least: "" does not match
            assert not isinstance(tracer, DisabledTracer)
        elif patterns == [""]:  # a blank item is ignored: no matcher at all
            assert provider.disabled_tracers is None and not isinstance(tracer, DisabledTracer)
        else:
            assert tracer is DISABLED_TRACER
            tracer.start_span("x").end()
            assert exporter.get_finished_spans() == ()


def test_log_records_and_exemplars_carry_the_parent_ids(monkeypatch):
    """SF3: a log record and a metric exemplar written under the disabled span carry the parent's ids."""
    from opentelemetry.instrumentation.logging.handler import LoggingHandler
    from opentelemetry.sdk.metrics.export import InMemoryMetricReader

    from staffops_otel_helper import metrics as helper_metrics
    from staffops_otel_helper._otel_logs import import_logs_module

    sdk_logs = import_logs_module("opentelemetry.sdk.logs")
    log_export = import_logs_module("opentelemetry.sdk.logs.export")
    memory = (getattr(log_export, "InMemoryLogRecordExporter", None) or log_export.InMemoryLogExporter)()
    logger_provider = sdk_logs.LoggerProvider()
    logger_provider.add_log_record_processor(log_export.SimpleLogRecordProcessor(memory))
    handler = LoggingHandler(logger_provider=logger_provider)
    app_logger = logging.getLogger("sft5.app")
    app_logger.addHandler(handler)
    app_logger.setLevel(logging.INFO)

    reader = InMemoryMetricReader()
    real = helper_metrics.MeterProvider

    def spy(**kw):
        kw["metric_readers"] = list(kw.get("metric_readers", [])) + [reader]
        return real(**kw)

    monkeypatch.setattr(helper_metrics, "MeterProvider", spy)
    _setup([LIB], metric_exporters=["prometheus"], prometheus_metrics_port=0)
    from opentelemetry import metrics

    counter = metrics.get_meter("sft5").create_counter("sft5.calls")
    try:
        with trace.get_tracer("app").start_as_current_span("parent") as parent:
            with trace.get_tracer(LIB).start_as_current_span("lib"):
                app_logger.info("inside the library call")
                counter.add(1)
    finally:
        app_logger.removeHandler(handler)
    want = parent.get_span_context()
    (log,) = memory.get_finished_logs()
    log = getattr(log, "log_record", log)
    assert (log.trace_id, log.span_id) == (want.trace_id, want.span_id)
    data = reader.get_metrics_data()
    points = [p for rm in data.resource_metrics for sm in rm.scope_metrics for m in sm.metrics
              if m.name == "sft5.calls" for p in m.data.data_points]
    (exemplar,) = points[0].exemplars
    assert (exemplar.trace_id, exemplar.span_id) == (want.trace_id, want.span_id)


# ── wrappers and the A37 order (SF4, SF-D6.b, SF-D12) ─────────────────────

def test_disabled_before_the_a37_wrap():
    """SF4: a disabled covered client scope gets the disabled tracer, never the A37 detail tracer."""
    provider, _ = _provider(["opentelemetry.instrumentation.httpx"])
    assert provider.get_tracer("opentelemetry.instrumentation.httpx") is DISABLED_TRACER
    assert isinstance(provider.get_tracer("opentelemetry.instrumentation.requests"), _ExceptionDetailTracer)


def test_wrappers_do_not_patch_a_non_recording_parent():
    """SF3, SF-D6.b: the gRPC and DB wrappers patch the disabled span they receive, not the remote parent."""
    from staffops_otel_helper._db_status import _ErrorDescriptionDroppingTracer
    from staffops_otel_helper._grpc_status import _GrpcErrorTypeTracer

    parent = NonRecordingSpan(REMOTE)
    before = dict(vars(parent))
    ctx = trace.set_span_in_context(parent, Context())
    for wrapped in (_GrpcErrorTypeTracer(DISABLED_TRACER), _ErrorDescriptionDroppingTracer(DISABLED_TRACER),
                    _ErrorDescriptionDroppingTracer(DISABLED_TRACER, redis=True)):
        for kind in (SpanKind.CLIENT, SpanKind.SERVER):
            span = wrapped.start_span("op", context=ctx, kind=kind,
                                      attributes={"rpc.system": "grpc", "db.system": "postgresql"})
            assert span is not parent and span.get_span_context() == REMOTE
            span.set_status(StatusCode.ERROR)
            span.end()
        with wrapped.start_as_current_span("op", context=ctx) as span:
            assert span is not parent
    assert dict(vars(parent)) == before, "the parent span object was patched"


def test_global_stays_the_helper_provider_and_its_methods_work():
    """SF-D6.b: the global is the helper's SDK provider (identity), add_span_processor / force_flush / shutdown."""
    exporter = _setup([LIB])
    provider = trace.get_tracer_provider()
    assert type(provider) is HelperTracerProvider and provider.disabled_tracers.patterns == (LIB,)
    trace.get_tracer("app").start_span("x").end()
    assert provider.force_flush() is True
    assert [s.name for s in exporter.get_finished_spans()] == ["x"]
    shutdown_telemetry()
    assert exporter.get_finished_spans()  # still readable after the provider's shutdown


def test_concurrent_get_tracer_is_stable():
    """Thread safety: the matcher is immutable, set before the provider is installed."""
    provider, _ = _provider(["lib.*"])
    results: list[bool] = []

    def ask():
        for i in range(200):
            results.append(provider.get_tracer(f"lib.{i}") is DISABLED_TRACER)
            results.append(provider.get_tracer(f"app.{i}") is not DISABLED_TRACER)

    threads = [threading.Thread(target=ask) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(results) == 3200 and all(results)


# ── httpx client span parent (SF3, lab test 3) ───────────────────────────────

class _Echo(BaseHTTPRequestHandler):
    seen: list = []

    def do_GET(self):  # noqa: N802
        _Echo.seen.append(self.headers.get("traceparent"))
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *args):  # silence the stdlib server
        pass


def test_httpx_client_span_parent_is_the_callers_span():
    """SF3, SF4: the helper's httpx client span (enabled) has the caller's span as parent under a disabled span,
    and the server sees that client span in traceparent."""
    httpx = pytest.importorskip("httpx")
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Echo)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    _Echo.seen = []
    try:
        exporter = _setup([LIB])
        with trace.get_tracer("app").start_as_current_span("caller") as caller:
            with trace.get_tracer(LIB).start_as_current_span("kiota send"):
                assert httpx.get(f"http://127.0.0.1:{server.server_port}/x", timeout=5).status_code == 200
    finally:
        server.shutdown()
        server.server_close()
    (client,) = [s for s in exporter.get_finished_spans() if s.kind is SpanKind.CLIENT]
    assert client.parent.span_id == caller.get_span_context().span_id
    assert int(_Echo.seen[0].split("-")[2], 16) == client.context.span_id


# ── A37 records under a disabled scope (SF4, SF-D12 and its owner exception) ──

def test_httpx_scope_listed_writes_no_record_and_no_span(records):
    """SF4: a listed client scope: no span and no record (the client rule writes none either way)."""
    httpx = pytest.importorskip("httpx")
    exporter = _setup(["opentelemetry.instrumentation.httpx"])
    with trace.get_tracer("app").start_as_current_span("caller"):
        with pytest.raises(httpx.HTTPError):
            httpx.get("http://127.0.0.1:1/p", timeout=5)
    assert [s.name for s in exporter.get_finished_spans()] == ["caller"]
    assert records.records == []


def _fastapi_app():
    import fastapi

    app = fastapi.FastAPI()

    @app.get("/boom")
    async def boom():
        raise ValueError("handler boom")

    return app


@pytest.mark.parametrize("listed", [False, True])
@pytest.mark.parametrize("inbound", [False, True])
def test_disabled_server_scope_keeps_its_failure_record(records, listed, inbound):
    """SF4, SF-D12 owner exception of 2026-12-10 (SF-D6.a departure 4): with the ASGI / FastAPI scopes
    listed, a handler failure still writes its one record, in the disabled span's context (the inbound
    parent's ids, invalid without one); its off twin writes one in the server span's context."""
    pytest.importorskip("fastapi")
    from starlette.testclient import TestClient

    patterns = ["opentelemetry.instrumentation.asgi", "opentelemetry.instrumentation.fastapi"] if listed else []
    exporter = _setup(patterns)
    headers = {"traceparent": f"00-{REMOTE.trace_id:032x}-{REMOTE.span_id:016x}-01"} if inbound else {}
    with TestClient(_fastapi_app(), raise_server_exceptions=False) as client:
        assert client.get("/boom", headers=headers).status_code == 500
    servers = [s for s in exporter.get_finished_spans() if s.kind is SpanKind.SERVER]
    assert len(records.records) == 1, [r.getMessage() for r, _ in records.records]
    record, ctx = records.records[0]
    assert record.getMessage() == "handler boom"
    assert getattr(record, "error.type") == "500"
    if listed:
        assert servers == []
        if inbound:
            assert (ctx.trace_id, ctx.span_id) == (REMOTE.trace_id, REMOTE.span_id)
        else:
            assert not ctx.is_valid
    else:
        (server,) = servers
        assert ctx.span_id == server.context.span_id


@pytest.mark.parametrize("listed", [False, True])
def test_disabled_grpc_scope_keeps_one_server_record(records, listed):
    """SF4, SF-D12 owner exception: the gRPC scope listed: no spans, the server failure record written once."""
    grpc = pytest.importorskip("grpc")
    exporter = _setup(["opentelemetry.instrumentation.grpc*"] if listed else [])

    def unary(request, context):
        raise ValueError("grpc handler boom")

    server = grpc.server(futures.ThreadPoolExecutor(max_workers=2))
    server.add_generic_rpc_handlers((grpc.method_handlers_generic_handler("sft5.v1.S", {
        "Unary": grpc.unary_unary_rpc_method_handler(unary)}),))
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    try:
        with grpc.insecure_channel(f"127.0.0.1:{port}") as channel:
            with pytest.raises(grpc.RpcError):
                channel.unary_unary("/sft5.v1.S/Unary")(b"x", timeout=5)
    finally:
        server.stop(0.5)
    import time

    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not records.records:
        time.sleep(0.02)
    time.sleep(0.1)
    bodies = [r.getMessage() for r, _ in records.records]
    assert bodies == ["grpc handler boom"], bodies
    grpc_spans = [s for s in exporter.get_finished_spans() if s.kind in (SpanKind.SERVER, SpanKind.CLIENT)]
    assert (grpc_spans == []) is listed


# ── the explicit failure API (SF4, ADR-016) ───────────────────────────────

def test_traced_with_a_disabled_tracer_writes_a_record_with_the_parent_ids(records):
    """SF4: ``traced(tracer=<disabled>)`` still writes its record, correlated to the parent; the parent is unmarked."""
    exporter = _setup([LIB])
    with trace.get_tracer("app").start_as_current_span("parent") as parent:
        with pytest.raises(ValueError):
            with traced("lib.op", tracer=trace.get_tracer(LIB)):
                raise ValueError("explicit failure")
    (record, ctx), = records.records
    assert record.getMessage() == "explicit failure"
    assert (ctx.trace_id, ctx.span_id) == (parent.get_span_context().trace_id, parent.get_span_context().span_id)
    (done,) = exporter.get_finished_spans()
    assert done.name == "parent" and done.status.status_code is StatusCode.UNSET
    assert "error.type" not in done.attributes


def test_record_failure_on_a_disabled_span_writes_a_record_with_the_parent_ids(records):
    """SF4: ``record_failure`` with the disabled span current: one record, parent ids, parent unmarked."""
    exporter = _setup([LIB])
    with trace.get_tracer("app").start_as_current_span("parent") as parent:
        with trace.get_tracer(LIB).start_as_current_span("lib"):
            record_failure(KeyError("handled"))
    (record, ctx), = records.records
    assert ctx.span_id == parent.get_span_context().span_id
    (done,) = exporter.get_finished_spans()
    assert done.status.status_code is StatusCode.UNSET and "error.type" not in done.attributes


# ── opt-in re-scoping then filter (SF10, SV-D11) ───────────────────────────

_SQL_SCRIPT = textwrap.dedent("""
    import json, logging, sys
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    from opentelemetry import trace
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from staffops_otel_helper import setup_telemetry, TelemetryOptions
    from staffops_otel_helper._exception_detail import HelperTracerProvider
    asked = []
    original = HelperTracerProvider.get_tracer
    def spy(self, *args, **kwargs):
        asked.append(args[0] if args else kwargs.get("instrumenting_module_name"))
        return original(self, *args, **kwargs)
    HelperTracerProvider.get_tracer = spy
    setup_telemetry(TelemetryOptions(service_name="svc", metric_exporters=["none"],
                                     disabled_tracers=json.loads(sys.argv[1])))
    ex = InMemorySpanExporter()
    trace.get_tracer_provider().add_span_processor(SimpleSpanProcessor(ex))
    from staffops_otel_helper.ext.sql import instrument_sql
    import sqlalchemy
    assert instrument_sql()
    with sqlalchemy.create_engine("sqlite://").connect() as c:
        c.execute(sqlalchemy.text("select 1"))
    print(json.dumps({"scopes": sorted({s.instrumentation_scope.name for s in ex.get_finished_spans()}),
                      "asked": sorted({a for a in asked if a and "sql" in a.lower()})}))
""")


@pytest.mark.parametrize("patterns", [["opentelemetry.instrumentation.sqlalchemy"],
                                      ["StaffOps.OtelHelper.*", "opentelemetry.instrumentation.*"]])
def test_former_upstream_sql_scope_and_protected_prefix_do_not_disable_sql_spans(patterns):
    """SF10 (SV-D11 then filter): the SQL wrapper asks the global provider for StaffOps.OtelHelper.Sql, never the
    upstream name, so a pattern on the former upstream scope, or on the protected prefix, keeps the SQL spans."""
    pytest.importorskip("sqlalchemy")
    pytest.importorskip("opentelemetry.instrumentation.sqlalchemy")
    env = {k: v for k, v in os.environ.items() if not k.startswith("OTEL_")}
    out = subprocess.run([sys.executable, "-c", _SQL_SCRIPT, json.dumps(patterns)], env=env,
                         capture_output=True, text=True, check=True)
    result = json.loads(out.stdout.strip().splitlines()[-1])
    assert result["scopes"] == ["StaffOps.OtelHelper.Sql"], (result, out.stderr)
    assert result["asked"] == ["StaffOps.OtelHelper.Sql"], result
    if "StaffOps.OtelHelper.*" in patterns:
        assert "helper scope stays enabled" in out.stderr


@pytest.mark.parametrize("package, upstream, patterns", [
    ("redis", "opentelemetry.instrumentation.redis", ["opentelemetry.instrumentation.redis"]),
    ("aws", "opentelemetry.instrumentation.botocore.sqs", ["opentelemetry.instrumentation.botocore*"]),
    ("redis", "opentelemetry.instrumentation.redis", ["StaffOps.OtelHelper.*"]),
    ("aws", "opentelemetry.instrumentation.botocore.sqs", ["StaffOps.OtelHelper.*"]),
])
def test_former_upstream_redis_and_aws_scopes_do_not_disable_the_opt_in_spans(monkeypatch, package, upstream,
                                                                                patterns):
    """SF10 (SV-D11 then filter): the Redis and AWS tracer-provider wrappers the opt-ins hand contrib ask the
    global provider for StaffOps.OtelHelper.Redis / .AWS, so a pattern on the former upstream name (or on the
    protected prefix) keeps their spans. The wrappers are driven directly with contrib's request (name,
    version, schema URL); no Redis server or AWS endpoint is involved."""
    from staffops_otel_helper import _scope
    from staffops_otel_helper._aws_status import _AwsTracerProvider
    from staffops_otel_helper._db_status import _ErrorDescriptionDroppingTracerProvider

    exporter = _setup(patterns)
    asked: list = []
    original = HelperTracerProvider.get_tracer

    def spy(self, *args, **kwargs):
        asked.append(args[0] if args else kwargs.get("instrumenting_module_name"))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(HelperTracerProvider, "get_tracer", spy)
    global_provider = trace.get_tracer_provider()
    wrapper = (_ErrorDescriptionDroppingTracerProvider(global_provider, redis=True) if package == "redis"
               else _AwsTracerProvider(global_provider))
    tracer = wrapper.get_tracer(upstream, "0.63b0", "https://opentelemetry.io/schemas/1.11.0")
    tracer.start_span("op", kind=SpanKind.CLIENT).end()
    want = _scope.REDIS if package == "redis" else _scope.AWS
    assert asked == [want]
    assert [s.instrumentation_scope.name for s in exporter.get_finished_spans()] == [want]


# ── diagnostics (SF6, SF7, SF4 traces-off) ─────────────────────────────────

def test_info_line_and_warnings_once_per_setup(caplog):
    """SF7: one INFO line listing the patterns; the *-only and protected-prefix warnings, at every setup."""
    caplog.set_level(logging.INFO, logger="staffops_otel_helper")
    for _ in range(2):
        _setup(["*", "parity.lib", "StaffOps.*"])
        lines = _helper_lines(caplog)
        assert [line for line in lines if "disabled tracers:" in line] == [
            '[OtelHelper] disabled tracers: "*", "parity.lib", "StaffOps.*"']
        assert len([line for line in lines if "disables every tracer" in line]) == 1
        protected = [line for line in lines if "helper scope stays enabled" in line]
        assert len(protected) == 2 and all('"parity.lib"' not in line for line in protected)
        caplog.clear()
        from staffops_otel_helper.setup import reset_telemetry
        from conftest import _reset_otel_globals

        reset_telemetry()
        _reset_otel_globals()


@pytest.mark.parametrize("env", [{"OTEL_HELPER_DISABLED_SIGNALS": "traces"}, {"OTEL_SDK_DISABLED": "true"}])
def test_traces_or_sdk_disabled_accepts_validates_and_stays_silent(monkeypatch, caplog, env):
    """SF4: with traces or the SDK disabled the option is validated, writes no INFO line and no SF7 warning."""
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("OTEL_PYTHON_TRACER_CONFIGURATOR", "x")
    monkeypatch.setattr(_diag, "_emitted", set())
    caplog.set_level(logging.DEBUG, logger="staffops_otel_helper")
    with pytest.raises(ValueError, match="disabled_tracers"):
        setup_telemetry(TelemetryOptions(service_name="s", disabled_tracers=[1]))
    setup_telemetry(TelemetryOptions(service_name="s", metric_exporters=["none"], disabled_tracers=["*"]))
    lines = " ".join(_helper_lines(caplog, logging.DEBUG))
    for text in ("disabled tracers:", "disables every tracer", "helper scope stays enabled",
                 "OTEL_PYTHON_TRACER_CONFIGURATOR"):
        assert text not in lines


def test_tracer_configurator_warned_once_per_process(monkeypatch, caplog):
    """SF6: OTEL_PYTHON_TRACER_CONFIGURATOR is named, not honored, once per process; the value is not printed."""
    monkeypatch.setenv("OTEL_PYTHON_TRACER_CONFIGURATOR", "secret_module:configure")
    monkeypatch.setattr(_diag, "_emitted", set())
    caplog.set_level(logging.WARNING, logger="staffops_otel_helper")
    _setup(None)
    shutdown_telemetry()
    setup_telemetry(TelemetryOptions(service_name="s", metric_exporters=["none"]))
    lines = [line for line in _helper_lines(caplog, logging.WARNING)
             if "OTEL_PYTHON_TRACER_CONFIGURATOR is not honored" in line]
    assert len(lines) == 1 and "secret_module" not in lines[0]


def test_foreign_global_warning_names_the_option(caplog):
    """SF7: another TracerProvider is the global: the existing warning names the option; no INFO line."""
    trace.set_tracer_provider(TracerProvider())
    caplog.set_level(logging.INFO, logger="staffops_otel_helper")
    _setup([LIB])
    lines = _helper_lines(caplog)
    assert any("traces pipeline is not active and disabled_tracers has no effect" in line for line in lines), lines
    assert not any("disabled tracers:" in line for line in lines)


def test_foreign_global_warning_unchanged_without_the_option(caplog):
    """SF1: without a pattern the foreign-global warning is the existing text."""
    trace.set_tracer_provider(TracerProvider())
    caplog.set_level(logging.WARNING, logger="staffops_otel_helper")
    _setup(None)
    assert any(line.endswith("the helper's traces pipeline is not active.") for line in _helper_lines(caplog))


def test_only_the_first_setup_list_applies_after_a_re_setup(caplog):
    """Known limitation (design SF-D6.b): after shutdown a new setup leaves traces off; the first list stays."""
    _setup(["first.*"])
    shutdown_telemetry()
    caplog.set_level(logging.INFO, logger="staffops_otel_helper")
    caplog.clear()
    setup_telemetry(TelemetryOptions(service_name="s", metric_exporters=["none"], disabled_tracers=["second.*"]))
    provider = trace.get_tracer_provider()
    assert provider.disabled_tracers.patterns == ("first.*",)
    assert trace.get_tracer("first.x") is DISABLED_TRACER
    assert not any("disabled tracers:" in line for line in _helper_lines(caplog))


@pytest.mark.parametrize("patterns, named", [(["second.*"], True), (["", "  "], False), (None, False)])
def test_re_setup_warning_names_the_option_when_a_pattern_is_ignored(caplog, patterns, named):
    """SF7: after shutdown the "traces and metrics stay off" warning (design D13) names the option only when a
    usable pattern is lost."""
    _setup(["first.*"])
    shutdown_telemetry()
    caplog.set_level(logging.WARNING, logger="staffops_otel_helper")
    caplog.clear()
    setup_telemetry(TelemetryOptions(service_name="s", metric_exporters=["none"], disabled_tracers=patterns))
    (line,) = [line for line in _helper_lines(caplog, logging.WARNING) if "after shutdown_telemetry()" in line]
    assert ("stay off and disabled_tracers has no effect" in line) is named
    assert "stay off" in line


def test_tracer_configurator_silent_after_a_re_setup(monkeypatch, caplog):
    """SF6, SF4: a setup that builds no TracerProvider (after a shutdown) does not write the warning."""
    _setup(None)
    shutdown_telemetry()
    monkeypatch.setenv("OTEL_PYTHON_TRACER_CONFIGURATOR", "x")
    monkeypatch.setattr(_diag, "_emitted", set())
    caplog.set_level(logging.WARNING, logger="staffops_otel_helper")
    setup_telemetry(TelemetryOptions(service_name="s", metric_exporters=["none"]))
    assert not [line for line in _helper_lines(caplog, logging.WARNING) if "OTEL_PYTHON_TRACER_CONFIGURATOR" in line]


def test_report_without_a_matcher_writes_nothing(caplog):
    """SF1: no matcher, no line."""
    caplog.set_level(logging.DEBUG, logger="staffops_otel_helper")
    _scope_filter.report(None)
    assert _helper_lines(caplog, logging.DEBUG) == []
