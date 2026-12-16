"""Parity fixture driver: runs ONE parity case in a fresh interpreter.

Invoked by tests/test_parity.py as ``python parity_driver.py <case.json> <out.json>``.
OTel globals are set-once per process, so every case gets its own process
(ADR-008). The case's env is already applied by the parent and ``{receiver}``
placeholders are already expanded.

The driver reports a snapshot (JSON) built only from helper-owned state: the
options ``setup_telemetry()`` returns, the providers it installs (public SDK
API), the helper's ``metrics_app()`` and what the fake receiver recorded on the
wire. Matching against ``expect`` happens in the parent.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import threading
import time
import urllib.request
import warnings

# Subprocess coverage: the parent passes the data file of the pytest-cov run;
# parallel-suffixed data files are combined by pytest-cov at session end.
_COV = None
if os.environ.get("PARITY_COVERAGE_DATA"):
    import coverage

    _COV = coverage.Coverage(data_file=os.environ["PARITY_COVERAGE_DATA"], data_suffix=True,
                             source=["staffops_otel_helper"], config_file=False)
    _COV.start()

# ── diagnostics capture ───────────────────────────────────────────────────
# Record every WARNING+ log record and every warnings.warn() without adding a
# handler to the root logger: the helper's handler decisions depend on what
# root has at setup time (P10), so the capture must not change them.
# Helper diagnostics (helper_log) are records from the helper's own loggers
# (`staffops_otel_helper` and children) at any level; SDK/library output is excluded, and so are
# the application failure records of `staffops_otel_helper.failure` (design D15, D6 note 2026-11-17).
_captured: list[str] = []
_helper: list[str] = []
_orig_call_handlers = logging.Logger.callHandlers


def _call_handlers(self: logging.Logger, record: logging.LogRecord) -> None:
    try:
        msg = record.getMessage()
    except Exception:  # noqa: BLE001 - malformed record args
        msg = str(record.msg)
    line = f"{record.name} {record.levelname} {msg}"
    if (record.name == "staffops_otel_helper" or record.name.startswith("staffops_otel_helper.")) \
            and not (record.name == "staffops_otel_helper.failure" or record.name.startswith("staffops_otel_helper.failure.")):
        _helper.append(line)
    if record.levelno >= logging.WARNING:
        _captured.append(line)
    _orig_call_handlers(self, record)


logging.Logger.callHandlers = _call_handlers  # type: ignore[method-assign]


def _show_warning(message, category, filename, lineno, file=None, line=None):  # noqa: ANN001
    _captured.append(f"{category.__name__}: {message}")


warnings.showwarning = _show_warning
warnings.simplefilter("always")

_TRACE_ID = 0x0AF7651916CD43DD8448EB211C80319C
_SPAN_ID = 0xB7AD6B7169203331
_SHUTDOWN_DEADLINE_S = 15.0  # generous: CI legs run concurrently and exporters retry under load
# Export cases may set timeouts above the SDK's 30 s batch default (e.g. 60 000 ms) and
# must see that export finish; joins return as soon as the work is done.
_EXPORT_SHUTDOWN_DEADLINE_S = 75.0


class UnsupportedCodeKey(Exception):
    """A fixture `code` key this adapter cannot map to the helper's API."""


def _options(code: dict):
    from staffops_otel_helper import DeploymentEnvironment, TelemetryOptions

    direct = {"service_name", "otel_endpoint", "otlp_protocol", "metric_exporters",
              "sample_ratio", "export_interval_ms", "resource_attributes",
              "traces_endpoint", "metrics_endpoint", "logs_endpoint",
              "insecure", "compression", "export_timeout_ms", "health_paths",
              "disabled_signals", "prometheus_metrics_port", "http_opt_in_metrics"}
    kwargs = {}
    unsupported = []
    for key, value in sorted(code.items()):
        if key in direct:
            kwargs[key] = value
        elif key == "environment":
            known = {e.value for e in DeploymentEnvironment}
            kwargs["environment"] = DeploymentEnvironment(value) if value in known else value
        elif key == "debug":
            kwargs["debug_level"] = bool(value)
        elif key == "disabled_tracers":
            # specs/scope-filter SF-D8; the field exists since SFT5 (2026-12-10). A malformed value is an adapter error.
            if not (isinstance(value, list) and all(isinstance(x, str) for x in value)):
                unsupported.append(key)
            else:
                kwargs["disabled_tracers"] = list(value)
        else:
            unsupported.append(key)
    if unsupported:
        raise UnsupportedCodeKey(", ".join(unsupported))
    return TelemetryOptions(**kwargs)


def _setup(case: dict) -> tuple[object | None, dict]:
    from staffops_otel_helper import setup_telemetry

    snap: dict = {}
    options = _options(case.get("code") or {})
    try:
        return setup_telemetry(options), snap
    except Exception as exc:  # noqa: BLE001 - the error IS the observation
        snap["error"] = f"{type(exc).__name__}: {exc}"
        return None, snap


def _flush_and_shutdown(deadline_s: float = _SHUTDOWN_DEADLINE_S) -> None:
    """Flush logs, shut down providers; never block longer than the deadline.

    Exporters pointed at a wrong port/TLS mode retry until their timeout; the
    snapshot only needs what reached the receiver, so stragglers are abandoned
    (the process then exits with os._exit, skipping SDK atexit hooks).
    """
    from opentelemetry import metrics, trace

    def run(fn):
        try:
            fn()
        except Exception:  # noqa: BLE001
            pass

    jobs = [h.flush for h in logging.getLogger().handlers]
    for provider in (trace.get_tracer_provider(), metrics.get_meter_provider()):
        if hasattr(provider, "shutdown"):
            jobs.append(provider.shutdown)
    threads = [threading.Thread(target=run, args=(j,), daemon=True) for j in jobs]
    for t in threads:
        t.start()
    end = time.monotonic() + deadline_s  # one deadline for all joins, not one per thread
    for t in threads:
        t.join(max(0.0, end - time.monotonic()))


def _resource_snapshot() -> dict:
    from opentelemetry import trace

    resource = getattr(trace.get_tracer_provider(), "resource", None)
    if resource is None:
        return {}
    return {k: str(v) for k, v in resource.attributes.items()}


def _installed_exemplar_filter() -> str | None:
    """The exemplar filter of the installed SDK MeterProvider (its SDK configuration), or None."""
    from opentelemetry import metrics

    config = getattr(metrics.get_meter_provider(), "_sdk_config", None)
    exemplar_filter = getattr(config, "exemplar_filter", None)
    if exemplar_filter is None:
        return None
    return {
        "AlwaysOnExemplarFilter": "always_on",
        "AlwaysOffExemplarFilter": "always_off",
        "TraceBasedExemplarFilter": "trace_based",
    }.get(type(exemplar_filter).__name__, "unknown")


def kind_resolve(case: dict) -> dict:
    from staffops_otel_helper import get_default_log_level

    opts, snap = _setup(case)
    if opts is not None:
        snap["resource"] = _resource_snapshot()
        # The effective list (parity/README.md): [] when metrics or the SDK are disabled.
        enabled = not opts.sdk_disabled and opts.is_signal_enabled("metrics")
        snap["metric_exporters"] = list(opts.resolved_metric_exporters()) if enabled else []
        snap["metric_export_interval_ms"] = opts.resolved.export_interval_ms
        level = logging.getLevelName(get_default_log_level(opts.environment, opts.resolved.debug_level))
        snap["log_level"] = "WARN" if level == "WARNING" else level
        snap["prometheus_metrics_port"] = opts.resolved.prometheus_metrics_port
        snap["prometheus_metrics_host"] = opts.resolved.prometheus_metrics_host  # "" = every interface (A29)
        snap["http_opt_in_metrics"] = opts.resolved.http_opt_in_metrics  # A30
        exemplar_filter = _installed_exemplar_filter()
        if exemplar_filter is not None:
            snap["exemplar_filter"] = exemplar_filter  # .NET C9 fix round / A33
    _flush_and_shutdown()
    return snap


def _admin(method: str) -> bytes:
    admin = os.environ["FAKEOTLP_ADMIN"].rstrip("/")
    req = urllib.request.Request(f"{admin}/requests", method=method)
    with urllib.request.urlopen(req, timeout=5) as resp:  # noqa: S310 - test receiver
        return resp.read()


def _signal_of(proto: str, path: str) -> str:
    p = path.lower()
    if proto == "grpc":
        for token, sig in ((".trace.", "traces"), (".metrics.", "metrics"), (".logs.", "logs")):
            if token in p:
                return sig
        return "other"
    for token, sig in (("trace", "traces"), ("metric", "metrics"), ("log", "logs")):
        if token in p:
            return sig
    return "other"


def _grpc_timeout_ms(value: str) -> float | None:
    """grpc-timeout header ("<digits><H|M|S|m|u|n>") in milliseconds."""
    units = {"H": 3.6e6, "M": 6e4, "S": 1e3, "m": 1.0, "u": 1e-3, "n": 1e-6}
    if len(value) < 2 or value[-1] not in units or not value[:-1].isdigit():
        return None
    return int(value[:-1]) * units[value[-1]]


def kind_export(case: dict) -> dict:
    from opentelemetry import metrics, trace

    _admin("DELETE")
    opts, snap = _setup(case)
    if opts is not None:
        trace.get_tracer("parity").start_span("parity-span").end()
        metrics.get_meter("parity").create_counter("parity.requests").add(1)
        logging.getLogger("parity").warning("parity-log")
    _flush_and_shutdown(_EXPORT_SHUTDOWN_DEADLINE_S)
    # Only records sent to this case's receiver address count: unrelated tests
    # in the same network namespace may export to localhost:4317 meanwhile.
    dest = set(filter(None, os.environ.get("FAKEOTLP_DEST_IPS", "").split(",")))
    received: dict = {"traces": [], "metrics": [], "logs": [], "other": []}
    for rec in json.loads(_admin("GET")):
        if rec.get("addr") not in dest:
            continue
        received[_signal_of(rec["proto"], rec["path"])].append({
            "proto": rec["proto"], "tls": rec["tls"], "port": int(rec["port"]), "path": rec["path"],
            "raw_path": rec.get("raw_path", ""), "encoding": rec.get("encoding", ""), "headers": rec.get("headers") or {},
            **({"timeout_ms": ms} if (ms := _grpc_timeout_ms(rec.get("timeout", ""))) is not None else {}),
        })
    snap["received"] = received
    return snap


def _remote_parent(sampled: bool, debug_tracestate: bool = False):
    from opentelemetry import trace
    from opentelemetry.trace import NonRecordingSpan, SpanContext, TraceFlags, TraceState

    state = TraceState([("debug", "true")]) if debug_tracestate else TraceState()
    ctx = SpanContext(_TRACE_ID, _SPAN_ID, is_remote=True,
                      trace_flags=TraceFlags(TraceFlags.SAMPLED if sampled else TraceFlags.DEFAULT),
                      trace_state=state)
    return trace.set_span_in_context(NonRecordingSpan(ctx))


def kind_sampler(case: dict) -> dict:
    from opentelemetry import trace
    from opentelemetry.context import Context

    _, snap = _setup(case)
    tracer = trace.get_tracer("parity")
    scenario = (case.get("input") or {}).get("scenario")
    if scenario == "root":
        span = tracer.start_span("target", context=Context())
    elif scenario == "remote_sampled":
        span = tracer.start_span("target", context=_remote_parent(True))
    elif scenario == "remote_unsampled":
        span = tracer.start_span("target", context=_remote_parent(False))
    elif scenario == "remote_sampled_debug_tracestate":
        span = tracer.start_span("target", context=_remote_parent(True, True))
    elif scenario == "remote_sampled_debug_baggage":
        from opentelemetry import baggage

        span = tracer.start_span("target", context=baggage.set_baggage("debug", "true", _remote_parent(True)))
    elif scenario in ("local_child_of_remote_unsampled", "local_child_of_root"):
        parent_ctx = _remote_parent(False) if scenario == "local_child_of_remote_unsampled" else Context()
        parent = tracer.start_span("parent", context=parent_ctx)
        span = tracer.start_span("target", context=trace.set_span_in_context(parent))
    else:
        return {"adapter_error": f"unknown scenario {scenario!r}"}
    snap["sampled"] = bool(span.get_span_context().trace_flags.sampled)
    snap["attributes"] = {k: str(v) for k, v in (getattr(span, "attributes", None) or {}).items()}
    span.end()
    _flush_and_shutdown()
    return snap


def kind_propagation(case: dict) -> dict:
    # The helper is imported (by _setup) before opentelemetry.propagate, as an app
    # must for an unsupported OTEL_PROPAGATORS entry to be skipped instead of raising.
    _, snap = _setup(case)
    from opentelemetry import baggage, trace
    from opentelemetry import context as otel_context
    from opentelemetry.propagate import extract, inject

    # input.traceparent / input.tracestate: an inbound context, extracted with the
    # configured propagator before the span is started (A49).
    inp = case.get("input") or {}
    parent = extract({k: inp[k] for k in ("traceparent", "tracestate") if k in inp}, context=otel_context.get_current())
    token = otel_context.attach(baggage.set_baggage("parity", "1", context=parent))
    try:
        with trace.get_tracer("parity").start_as_current_span("parity-span"):
            carrier: dict = {}
            inject(carrier)
    finally:
        otel_context.detach(token)
    snap["headers"] = sorted(k.lower() for k in carrier)
    for key in ("traceparent", "tracestate"):
        if key in carrier:
            snap[key] = carrier[key]
    _flush_and_shutdown()
    return snap


def _record_spans():
    from opentelemetry import trace
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    trace.get_tracer_provider().add_span_processor(SimpleSpanProcessor(exporter))
    return exporter


def _server_spans(exporter) -> int:
    from opentelemetry.trace import SpanKind

    return sum(1 for s in exporter.get_finished_spans() if s.kind == SpanKind.SERVER)


def _server_continues_inbound(exporter, traceparent: str | None) -> bool:
    """A SERVER span exists and every SERVER span is in the inbound traceparent's trace (fixture field)."""
    from opentelemetry.trace import SpanKind

    parts = (traceparent or "").split("-")
    if len(parts) != 4:
        return False
    servers = [s for s in exporter.get_finished_spans() if s.kind == SpanKind.SERVER]
    return bool(servers) and all(format(s.context.trace_id, "032x") == parts[1] for s in servers)


def _server_span_status(exporter) -> str:
    """Status code of the first SERVER span ("UNSET", "ERROR", "OK"), or "none"."""
    from opentelemetry.trace import SpanKind

    for s in exporter.get_finished_spans():
        if s.kind == SpanKind.SERVER:
            return s.status.status_code.name
    return "none"


def _server_span_name(exporter) -> str:
    """Name of the first SERVER span, or "none" (fixture field server_span_name; A30)."""
    from opentelemetry.trace import SpanKind

    for s in exporter.get_finished_spans():
        if s.kind == SpanKind.SERVER:
            return s.name
    return "none"


def _error_type_value(value) -> str:
    """A string error.type as is; any other type is "<non-string:T>" (T: bool, int64, float64 or slice, the same
    vocabulary in the four drivers), so an int 500 never matches "500"."""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "<non-string:bool>"
    if isinstance(value, int):
        return "<non-string:int64>"
    if isinstance(value, float):
        return "<non-string:float64>"
    return "<non-string:slice>"


def _span_error_type(snap: dict, field: str, exporter, kind) -> None:
    """``error.type`` of the first span of ``kind`` into ``snap[field]``: "none" without such a span, the field
    left out when the span has none (fixture fields server_span_error_type / client_span_error_type; D16, R12)."""
    for s in exporter.get_finished_spans():
        if s.kind == kind:
            if "error.type" in (s.attributes or {}):
                snap[field] = _error_type_value(s.attributes["error.type"])
            return
    snap[field] = "none"


def _span_attrs(snap: dict, field: str, exporter, kind) -> None:
    """Attributes of the first span of ``kind`` into ``snap[field]``, each with its own JSON type (an int stays a
    number); left out without such a span (fixture fields server_span_attrs / client_span_attrs; SM1, 2026-12-07)."""
    for s in exporter.get_finished_spans():
        if s.kind == kind:
            snap[field] = dict(s.attributes or {})
            return


def _client_span_name(exporter) -> str:
    """Name of the first CLIENT span, or "none" (fixture field client_span_name; A30, 2026-11-08)."""
    from opentelemetry.trace import SpanKind

    for s in exporter.get_finished_spans():
        if s.kind == SpanKind.CLIENT:
            return s.name
    return "none"


def _scrape_response():
    from starlette.testclient import TestClient

    from staffops_otel_helper import metrics_app

    return TestClient(metrics_app()).get("/")


def _scrape() -> str:
    return _scrape_response().text


def _scrape_count(name_regex: str) -> float:
    import re

    pattern = re.compile(name_regex)
    total = 0.0
    for line in _scrape().splitlines():
        if line.startswith("#") or not pattern.match(line):
            continue
        try:
            total += float(line.split()[-1])
        except ValueError:
            pass
    return total


def kind_http_server(case: dict) -> dict:
    _, snap = _setup(case)
    if "error" in snap:
        return snap
    exporter = _record_spans()
    # Imported after setup on purpose: FastAPIInstrumentor patches the class.
    from fastapi import FastAPI, Response
    from fastapi.testclient import TestClient

    from opentelemetry import trace
    from opentelemetry.trace import SpanKind

    child_span = bool(case["input"].get("child_span"))
    response_status = case["input"].get("response_status")  # D16, 2026-11-18; unset: the handler as before
    headers = {"traceparent": case["input"]["traceparent"]} if case["input"].get("traceparent") else {}
    app = FastAPI()

    if response_status is None:

        @app.get("/{path:path}")
        def _any(path: str) -> str:
            if child_span:
                trace.get_tracer("parity").start_span("handler-child").end()
            return "ok"

    else:

        @app.get("/{path:path}")
        def _with_status(path: str) -> Response:
            if child_span:
                trace.get_tracer("parity").start_span("handler-child").end()
            return Response(content="ok", status_code=response_status, media_type="text/plain")

    # A request that fails inside the instrumentation is a 500 to the caller, as on a real server,
    # not a driver crash (strict xfail needs a snapshot; task A34, 2026-11-10).
    client = TestClient(app, raise_server_exceptions=False)
    statuses = [client.get(path, headers=headers).status_code for path in case["input"]["requests"]]
    snap["response_statuses"] = statuses
    snap["server_spans"] = _server_spans(exporter)
    snap["server_continues_inbound"] = _server_continues_inbound(exporter, case["input"].get("traceparent"))
    _span_error_type(snap, "server_span_error_type", exporter, SpanKind.SERVER)
    _span_attrs(snap, "server_span_attrs", exporter, SpanKind.SERVER)
    if schema_url := trace.get_tracer_provider().resource.schema_url:  # left out when the resource has none (SM1)
        snap["resource_schema_url"] = schema_url
    snap["handler_child_spans"] = sum(1 for s in exporter.get_finished_spans() if s.name == "handler-child")
    snap["scrape"] = _scrape()
    snap["requests_counted"] = _scrape_count(r"^http_server(_request)?_duration[a-z_]*_count[{ ]")
    _flush_and_shutdown()
    if any(code >= 500 for code in statuses) and not case["input"].get("allow_server_error"):
        # Without this, a failing request could satisfy server_spans: 0 or requests_counted.
        return {"adapter_error": "a request answered 5xx (an instrumentation or helper failure, not an expectation); set input.allow_server_error to accept it"}
    return snap


async def _grpc_call(method: str) -> None:
    import grpc

    serving = b"\x08\x01"  # HealthCheckResponse{status: SERVING}

    async def unary(request, context):  # noqa: ANN001
        return serving

    async def watch(request, context):  # noqa: ANN001
        yield serving

    async def not_found(request, context):  # noqa: ANN001
        await context.abort(grpc.StatusCode.NOT_FOUND, "not found")

    async def failed_precondition(request, context):  # D16, 2026-11-18
        await context.abort(grpc.StatusCode.FAILED_PRECONDITION, "failed precondition")

    async def internal(request, context):  # D16, 2026-11-18
        await context.abort(grpc.StatusCode.INTERNAL, "internal")

    server = grpc.aio.server()
    server.add_generic_rpc_handlers((
        grpc.method_handlers_generic_handler("grpc.health.v1.Health", {
            "Check": grpc.unary_unary_rpc_method_handler(unary),
            "Watch": grpc.unary_stream_rpc_method_handler(watch),
        }),
        grpc.method_handlers_generic_handler("parity.v1.Echo", {
            "Ping": grpc.unary_unary_rpc_method_handler(unary),
            "NotFound": grpc.unary_unary_rpc_method_handler(not_found),
            "FailedPrecondition": grpc.unary_unary_rpc_method_handler(failed_precondition),
            "Internal": grpc.unary_unary_rpc_method_handler(internal),
        }),
    ))
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    try:
        async with grpc.aio.insecure_channel(f"127.0.0.1:{port}") as channel:
            if method.endswith("/Watch"):
                call = channel.unary_stream(method)(b"")
                async for _ in call:
                    break
                call.cancel()
            else:
                await channel.unary_unary(method)(b"")
    finally:
        await server.stop(0.5)


def kind_grpc_server(case: dict) -> dict:
    _, snap = _setup(case)
    if "error" in snap:
        return snap
    exporter = _record_spans()
    try:
        asyncio.run(_grpc_call(case["input"]["method"]))
        snap["call_ok"] = True
    except Exception as exc:  # noqa: BLE001 - a failed call is the observation
        snap["call_ok"] = False
        _captured.append(f"grpc call failed: {exc!r}")
    snap["server_spans"] = _server_spans(exporter)
    snap["server_span_status"] = _server_span_status(exporter)
    snap["server_span_name"] = _server_span_name(exporter)
    snap["client_span_name"] = _client_span_name(exporter)
    from opentelemetry.trace import SpanKind

    _span_error_type(snap, "server_span_error_type", exporter, SpanKind.SERVER)
    _span_error_type(snap, "client_span_error_type", exporter, SpanKind.CLIENT)
    _span_attrs(snap, "server_span_attrs", exporter, SpanKind.SERVER)
    _span_attrs(snap, "client_span_attrs", exporter, SpanKind.CLIENT)
    snap["rpcs_counted"] = _scrape_count(r"^rpc_server(_call)?_duration[a-z_]*_count[{ ]")
    _flush_and_shutdown()
    return snap


def kind_logging(case: dict) -> dict:
    # "console" (stdout + stderr) is filled in by the parent from the process output.
    _, snap = _setup(case)
    # input.attributes: the record's extras (the stdlib refuses LogRecord attribute names such as msg).
    attributes = dict(sorted((case.get("input") or {}).get("attributes", {}).items()))
    if (case.get("input") or {}).get("in_span"):
        # input.in_span: the record is written inside a span (contract A23 amendment 2026-11-11).
        # A valid, non-recording span context with fixed ids, whatever tracer is installed.
        from opentelemetry import trace

        span = trace.NonRecordingSpan(trace.SpanContext(
            trace_id=int("4bf92f3577b34da6a3ce929d0e0e4736", 16), span_id=int("00f067aa0ba902b7", 16),
            is_remote=False, trace_flags=trace.TraceFlags(trace.TraceFlags.SAMPLED)))
        with trace.use_span(span):
            logging.getLogger("parity").warning("parity-console-record", extra=attributes)
    else:
        logging.getLogger("parity").warning("parity-console-record", extra=attributes)
    _flush_and_shutdown()
    return snap


def kind_metrics_scrape(case: dict) -> dict:
    from opentelemetry import metrics

    _, snap = _setup(case)
    if "error" in snap:
        return snap
    metrics.get_meter("parity").create_counter("parity.requests").add(1)
    # A counter with a unit: the scrape name carries the unit word.
    metrics.get_meter("parity").create_counter("parity.payload", unit="By").add(5)
    # Unit 1: a Gauge gets _ratio, an UpDownCounter does not (design D1 row "Unit 1", A21).
    metrics.get_meter("parity").create_gauge("parity.utilization", unit="1").set(0.5)
    metrics.get_meter("parity").create_up_down_counter("parity.inflight", unit="1").add(1)
    # B7/A21 fix round: colliding label names, suffix semantics, a mixed-case name.
    meter = metrics.get_meter("parity")
    meter.create_counter("parity.collide").add(1, {"a.b": "x", "a_b": "y"})
    meter.create_counter("parity.collide_order").add(1, {"a_b": "x", "a.b": "y"})
    meter.create_counter("probe.bytes-sent", unit="By").add(1)
    meter.create_counter("req.total.count").add(1)
    meter.create_gauge("ratio.load", unit="1").set(1)
    meter.create_counter("Parity.Mixed").add(1)
    response = _scrape_response()
    snap["scrape"], snap["scrape_status"] = response.text, response.status_code
    _flush_and_shutdown()
    return snap


def kind_metrics_listener(case: dict) -> dict:
    """The helper's own /metrics listener on a free port: the status of each "METHOD /path"."""
    import http.client
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    os.environ["OTEL_HELPER_METRICS_PORT"] = str(port)
    _, snap = _setup(case)
    if "error" in snap:
        return snap
    # input.connect_host: "127.0.0.1" (default) or "localhost" (every address the resolver returns).
    host = case["input"].get("connect_host", "127.0.0.1")
    statuses = []
    for request in case["input"]["requests"]:
        method, target = request.split(" ", 1)
        conn = http.client.HTTPConnection(host, port, timeout=10)
        try:
            conn.request(method, target)
            response = conn.getresponse()
            response.read()
            statuses.append(response.status)
        finally:
            conn.close()
    snap["listener_statuses"] = statuses
    _flush_and_shutdown()
    return snap


def kind_fork(case: dict) -> dict:
    """Pre-fork server model (gunicorn post_fork): fork twice, set up in each child."""
    import tempfile

    import staffops_otel_helper  # noqa: F401 - imported before fork, as in a preloaded app

    workers = []
    tmp = tempfile.mkdtemp()
    for i in range(2):
        out = os.path.join(tmp, f"worker-{i}.json")
        pid = os.fork()
        if pid == 0:  # child
            try:
                _, snap = _setup(case)
                snap["instance_id"] = _resource_snapshot().get("service.instance.id")
                snap["diag"] = list(_captured)
                snap["helper"] = list(_helper)
                with open(out, "w", encoding="utf-8") as fh:
                    json.dump(snap, fh, default=str)
            finally:
                os._exit(0)
        os.waitpid(pid, 0)
        workers.append(out)
    snap: dict = {}
    ids = []
    for out in workers:
        with open(out, encoding="utf-8") as fh:
            w = json.load(fh)
        ids.append(w.get("instance_id"))
        _captured.extend(w.get("diag", []))
        _helper.extend(w.get("helper", []))
        if "error" in w:
            snap["error"] = w["error"]
    snap["instance_ids"] = ids
    snap["instance_ids_distinct"] = None not in ids and len(set(ids)) == len(ids)
    return snap


# ── scope_filter (design SF-D8 of specs/scope-filter, task SFT3, 2026-12-10) ──
# Seams (parity/README.md): spans through an in-memory exporter added to the installed TracerProvider after
# setup (the sampler/http_server seam; SF-D6.b keeps the helper's SDK provider as the global); the library
# meter through an InMemoryMetricReader appended to the metric_readers of the SDK MeterProvider the helper
# builds (MeterProvider.__init__ wrapped in this process only, only for cases with library_meter).
_SF_REMOTE_TRACE_ID = 0x4BF92F3577B34DA6A3CE929D0E0E4736  # the logging kind's fixed ids
_SF_REMOTE_SPAN_ID = 0x00F067AA0BA902B7


def _add_metric_reader():
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import InMemoryMetricReader

    reader = InMemoryMetricReader()
    reader.parity_attached = False  # set when the helper's MeterProvider took it
    original = MeterProvider.__init__

    def init(self, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003
        MeterProvider.__init__ = original  # only the helper's provider, built once per setup
        reader.parity_attached = True
        if args:
            args = (tuple(args[0]) + (reader,),) + args[1:]
        else:
            kwargs["metric_readers"] = tuple(kwargs.get("metric_readers") or ()) + (reader,)
        original(self, *args, **kwargs)

    MeterProvider.__init__ = init
    return reader


def kind_scope_filter(case: dict) -> dict:
    from opentelemetry import context as otel_context
    from opentelemetry import metrics, trace
    from opentelemetry.context import Context
    from opentelemetry.propagate import inject
    from opentelemetry.trace import NonRecordingSpan, SpanContext, TraceFlags

    inp = case.get("input") or {}
    scope = inp.get("scope") or "parity.lib"
    reader = _add_metric_reader() if inp.get("library_meter") else None
    lib_tracer = trace.get_tracer(scope) if inp.get("obtain") == "before_setup" else None
    _, snap = _setup(case)
    if "error" in snap:
        _flush_and_shutdown()
        return snap
    exporter = _record_spans()
    if lib_tracer is None:
        lib_tracer = trace.get_tracer(scope)
    app = trace.get_tracer("parity.app")

    parent = None
    mode = inp.get("parent", "local")
    if mode == "local":
        parent = app.start_span("parity-parent", context=Context())
        base = trace.set_span_in_context(parent, Context())
    elif mode == "remote":
        base = trace.set_span_in_context(NonRecordingSpan(SpanContext(
            _SF_REMOTE_TRACE_ID, _SF_REMOTE_SPAN_ID, is_remote=True, trace_flags=TraceFlags(TraceFlags.SAMPLED))), Context())
    else:
        base = Context()
    if inp.get("explicit_context"):
        library = lib_tracer.start_span("parity-library", context=base)  # the current context stays empty
    else:
        token = otel_context.attach(base)
        try:
            library = lib_tracer.start_span("parity-library")
        finally:
            otel_context.detach(token)
    carrier: dict = {}
    token = otel_context.attach(trace.set_span_in_context(library, base))
    try:
        inject(carrier)
        app.start_span("parity-child").end()
    finally:
        otel_context.detach(token)
    library.end()
    if parent is not None:
        parent.end()
    if reader is not None:
        if not reader.parity_attached:
            return {"adapter_error": "meter reader: the helper built no SDK MeterProvider (the wrapped __init__ never ran)"}
        metrics.get_meter(scope).create_counter("parity.lib.calls").add(1)
        data = reader.get_metrics_data()
        snap["metric_names"] = sorted(m.name for rm in (data.resource_metrics if data else ())
                                      for sm in rm.scope_metrics if sm.scope.name == scope for m in sm.metrics)

    spans = exporter.get_finished_spans()
    snap["span_names"] = sorted(s.name for s in spans)
    lib_id = next((s.context.span_id for s in spans if s.name == "parity-library"), None)
    parent_ctx = parent.get_span_context() if parent is not None else None
    parent_id = parent_ctx.span_id if parent_ctx is not None and parent_ctx.is_valid else None

    def classify(span_id) -> str:  # noqa: ANN001
        if lib_id is not None and span_id == lib_id:
            return "library"
        if parent_id is not None and span_id == parent_id:
            return "parent"
        if span_id == _SF_REMOTE_SPAN_ID:
            return "remote"
        if not span_id:
            return "root"
        return "other"

    child = next((s for s in spans if s.name == "parity-child"), None)
    snap["child_parent"] = "not_recorded" if child is None else classify(child.parent.span_id if child.parent else 0)
    header = carrier.get("traceparent")
    if header is None:
        snap["injected_parent"] = "root"
    else:
        parts = header.split("-")
        if len(parts) != 4:
            return {"adapter_error": f"injected traceparent unreadable: {header!r}"}
        snap["injected_parent"] = classify(int(parts[2], 16))
    _flush_and_shutdown()
    return snap


# ── mongo_command (design MG-D8 of specs/mongodb-instrumentation; MT3 fixture, MT5 runner, 2026-12-10) ──
# Order and readers of parity/README.md ("mongo_command"). Seeding uses a client closed before
# instrument_mongo() (the patches are per class); spans through a start-order processor on the installed
# TracerProvider; records through the helper's own HelperLogHandler (the package-scope mapping of MG-D9) on an
# in-memory logger provider, attached to the package's record logger; the metric through an InMemoryMetricReader
# appended to the helper's SDK MeterProvider (the scope_filter seam), so the helper's exemplar filter applies.
_MG_DB, _MG_COLL, _MG_COLL2 = "parity_mongo", "items", "items2"
_MG_SCOPE = "StaffOps.OtelHelper.Mongo"


class _MongoSpanRecorder:
    """The package's recording spans in start order (made a SpanProcessor by :func:`_new_mongo_span_recorder`)."""

    def __init__(self) -> None:
        self.spans: list = []
        self._lock = threading.Lock()

    def on_start(self, span, parent_context=None) -> None:  # noqa: ANN001
        if span.instrumentation_scope is not None and span.instrumentation_scope.name == _MG_SCOPE:
            with self._lock:
                self.spans.append(span)

    def on_end(self, span) -> None:  # noqa: ANN001
        pass

    def shutdown(self) -> None:
        pass

    def force_flush(self, timeout_millis: int = 30000) -> bool:  # noqa: ARG002
        return True

    def count(self) -> int:
        with self._lock:
            return len(self.spans)


def _new_mongo_span_recorder() -> _MongoSpanRecorder:
    """The recorder as a real SDK ``SpanProcessor`` (MT5 CI, 2026-12-10): SDK 1.42's multiplexer calls the private
    hook ``_on_ending`` on every processor without a guard (sdk/trace/__init__.py:179-182) and the base class
    supplies it (:111); 1.46 guards the call (:206-212), so a duck-typed recorder only failed on the lower leg.
    Imported here, after the helper, as every other SDK import of this driver."""
    from opentelemetry.sdk.trace import SpanProcessor

    class _Recorder(_MongoSpanRecorder, SpanProcessor):
        pass

    return _Recorder()


def _mongo_uri_host(uri: str) -> str:
    """The host of PARITY_MONGO_URI ("configured", parity/README.md): one host, the default port dropped."""
    hosts = uri.split("://", 1)[-1].split("/", 1)[0].split("?", 1)[0].rsplit("@", 1)[-1]
    return hosts[:-len(":27017")] if hosts.endswith(":27017") else hosts


def _mongo_failpoint(admin, app_name: str, fp: dict) -> None:
    mode = fp.get("mode")
    data = dict(fp.get("data") or {})
    data["appName"] = app_name
    admin.admin.command({"configureFailPoint": "failCommand", "mode": mode, "data": data})


def _mongo_seed(admin, scenario: str) -> dict:
    db = admin[_MG_DB]
    state: dict = {}
    ids = {"find": 3, "cleanup_commands": 3, "operation_name_table": 3, "find_one": 1, "find_one_cancelled": 1,
           "insert_many_ordered_duplicate": 1, "insert_many_unordered_duplicate": 1,
           "bulk_write_mixed_ordered_duplicate": 1, "bulk_write_unordered_duplicate_update": 1,
           "cursor_batches": 5, "count_names": 2, "client_bulk_write_errors": 1, "change_stream_resume": 1}
    docs = [{"_id": i} for i in range(1, ids.get(scenario, 0) + 1)]
    if scenario == "bulk_names_and_size":
        docs = [{"_id": 1, "n": 0}, {"_id": 2, "n": 0}]
    elif scenario == "client_bulk_write_errors":
        db.create_collection(_MG_COLL2, validator={"$jsonSchema": {"required": ["x"]}})
    elif scenario == "change_stream_resume":
        reply = db.command("ping")
        if "operationTime" not in reply:
            raise RuntimeError("ping reply has no operationTime (not a replica set?)")
        state["op_time"] = reply["operationTime"]
    if docs:
        db[_MG_COLL].insert_many(docs)
    return state


def _mongo_label(recorder: _MongoSpanRecorder, labels: dict, name: str, call) -> None:  # noqa: ANN001
    first = recorder.count()
    try:
        call()
    except Exception:  # noqa: BLE001 - the call's own error is part of what is measured
        pass
    labels[name] = (first, recorder.count())


def _mongo_operation_table(client, recorder: _MongoSpanRecorder, labels: dict) -> None:  # noqa: ANN001
    from pymongo import InsertOne, UpdateOne

    db = client[_MG_DB]
    coll = db[_MG_COLL]

    def find() -> None:
        cursor = coll.find({})
        next(cursor, None)
        cursor.close()

    def close(cursor) -> None:  # noqa: ANN001
        cursor.close()

    def watch() -> None:
        coll.watch().close()  # the label covers the watch call only (parity/README.md, corrected 2026-12-10)

    calls = [
        ("find", find),
        ("findOne", lambda: coll.find_one({"_id": 1})),
        ("insertOne", lambda: coll.insert_one({"_id": 10})),
        ("insertMany", lambda: coll.insert_many([{"_id": 11}, {"_id": 12}])),
        ("updateOne", lambda: coll.update_one({"_id": 1}, {"$set": {"n": 1}})),
        ("updateMany", lambda: coll.update_many({}, {"$set": {"n": 2}})),
        ("replaceOne", lambda: coll.replace_one({"_id": 1}, {"n": 3})),
        ("deleteOne", lambda: coll.delete_one({"_id": 10})),
        ("deleteMany", lambda: coll.delete_many({"_id": {"$in": [11, 12]}})),
        ("findOneAndUpdate", lambda: coll.find_one_and_update({"_id": 1}, {"$set": {"n": 4}})),
        ("findOneAndReplace", lambda: coll.find_one_and_replace({"_id": 1}, {"n": 5})),
        ("findOneAndDelete", lambda: coll.find_one_and_delete({"_id": 3})),
        ("countDocuments", lambda: coll.count_documents({})),
        ("estimatedDocumentCount", lambda: coll.estimated_document_count()),
        ("distinct", lambda: coll.distinct("_id")),
        ("aggregate", lambda: close(coll.aggregate([]))),
        ("createIndex", lambda: coll.create_index([("n", 1)])),
        ("listIndexes", lambda: close(coll.list_indexes())),
        ("dropIndex", lambda: coll.drop_index("n_1")),
        ("listCollections", lambda: close(db.list_collections())),
        ("listDatabases", lambda: close(client.list_databases())),
        ("createCollection", lambda: db.create_collection("c2", check_exists=False)),
        ("createView", lambda: db.create_collection("v2", viewOn=_MG_COLL, pipeline=[], check_exists=False)),
        ("renameCollection", lambda: db["c2"].rename("c3")),
        ("dropCollection", lambda: db.drop_collection("c3")),
        ("bulkWriteOneType", lambda: coll.bulk_write([InsertOne({"_id": 20}), InsertOne({"_id": 21})])),
        ("bulkWriteMixed", lambda: coll.bulk_write([InsertOne({"_id": 22}), UpdateOne({"_id": 22}, {"$set": {"n": 1}})])),
        ("runCommand", lambda: db.command({"ping": 1})),
        ("watch", watch),
    ]
    for name, call in calls:
        _mongo_label(recorder, labels, name, call)
    for i, outcome in enumerate(("commitTransaction", "abortTransaction")):
        with client.start_session() as session:
            session.start_transaction()
            coll.insert_one({"_id": 30 + i}, session=session)
            _mongo_label(recorder, labels, outcome,
                         session.commit_transaction if outcome == "commitTransaction" else session.abort_transaction)


def _mongo_scenario(scenario: str, inp: dict, client, make_async, recorder, labels: dict, state: dict) -> str:  # noqa: ANN001,PLR0911,PLR0912
    """Run the scenario's calls (step 3); their own errors are what is measured. Returns an adapter error or ''."""
    import pymongo
    from pymongo import InsertOne, ReplaceOne, UpdateMany, UpdateOne

    def quiet(call) -> None:  # noqa: ANN001
        try:
            call()
        except pymongo.errors.PyMongoError:
            pass

    coll = client[_MG_DB][_MG_COLL]
    if scenario == "find":
        cursor = coll.find({}).sort("_id", 1).batch_size(2)
        next(cursor)
        next(cursor)
        cursor.close()
    elif scenario == "find_one":
        if "client_timeout_ms" in inp:
            def call() -> None:
                with pymongo.timeout(inp["client_timeout_ms"] / 1000):
                    coll.find_one({"_id": 1})
            quiet(call)
        else:
            quiet(lambda: coll.find_one({"_id": 1}))
    elif scenario == "find_one_cancelled":
        async def cancelled() -> None:
            async_client = make_async()  # built inside the event loop that uses it
            task = asyncio.ensure_future(async_client[_MG_DB][_MG_COLL].find_one({"_id": 1}))
            await asyncio.sleep(0.2)
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, pymongo.errors.PyMongoError):
                pass
            await async_client.close()
        asyncio.run(cancelled())
    elif scenario == "cursor_batches":
        list(coll.find({}).sort("_id", 1).batch_size(2))
    elif scenario == "insert_many_ordered_duplicate":
        quiet(lambda: coll.insert_many([{"_id": 2}, {"_id": 1}, {"_id": 3}]))
    elif scenario == "insert_many_unordered_duplicate":
        quiet(lambda: coll.insert_many([{"_id": 1}, {"_id": 2}, {"_id": 2}], ordered=False))
    elif scenario == "bulk_write_mixed_ordered_duplicate":
        quiet(lambda: coll.bulk_write([InsertOne({"_id": 2}), UpdateOne({"_id": 2}, {"$set": {"n": 1}}),
                                       InsertOne({"_id": 1})]))
    elif scenario == "bulk_write_unordered_duplicate_update":
        quiet(lambda: coll.bulk_write([InsertOne({"_id": 1}), UpdateOne({"_id": 1}, {"$set": {"n": 1}})],
                                      ordered=False))
    elif scenario == "insert_many_two_batches":
        coll.insert_many([{"_id": i} for i in range(100001)])
    elif scenario == "bulk_names_and_size":
        def update(i: int):  # noqa: ANN202
            return UpdateOne({"_id": i}, {"$set": {"n": 2}})
        for models in ([InsertOne({"_id": 10}), InsertOne({"_id": 11})], [update(1), update(2)],
                       [ReplaceOne({"_id": 1}, {"n": 1}), ReplaceOne({"_id": 2}, {"n": 1})],
                       [update(1), UpdateMany({}, {"$set": {"n": 2}})], [update(1), ReplaceOne({"_id": 2}, {"n": 1})],
                       [InsertOne({"_id": 12})]):
            coll.bulk_write(models)
        coll.insert_many([{"_id": 13}, {"_id": 14}])
    elif scenario == "client_bulk_write":
        client.bulk_write([pymongo.InsertOne({"_id": 1}, namespace=f"{_MG_DB}.{_MG_COLL}"),
                           pymongo.InsertOne({"_id": 1}, namespace=f"{_MG_DB}.{_MG_COLL2}")])
    elif scenario == "client_bulk_write_errors":
        quiet(lambda: client.bulk_write([pymongo.InsertOne({"_id": 5}, namespace=f"{_MG_DB}.{_MG_COLL2}"),
                                         pymongo.InsertOne({"_id": 1}, namespace=f"{_MG_DB}.{_MG_COLL}")],
                                        ordered=False))
    elif scenario == "change_stream_resume":
        with coll.watch(batch_size=0, start_at_operation_time=state["op_time"]) as stream:
            deadline, change = time.monotonic() + 30, None
            while change is None and time.monotonic() < deadline:
                change = stream.try_next()
        if change is None:
            return "change stream: no event within 30 s"
    elif scenario == "count_names":
        coll.count_documents({})
        coll.estimated_document_count()
    elif scenario == "cleanup_commands":
        cursor = coll.find({}).batch_size(1)
        next(cursor)
        cursor.close()
        with client.start_session() as session:
            coll.find_one({"_id": 1}, session=session)
        client.close()
    elif scenario == "sensitive_command":
        quiet(lambda: client[_MG_DB].command({"createUser": "parity_user", "pwd": "parity-test-only", "roles": []}))
    elif scenario == "operation_name_table":
        _mongo_operation_table(client, recorder, labels)
    else:
        return f"unknown scenario {scenario!r}"
    return ""


def _mongo_snapshot(recorder: _MongoSpanRecorder, parent, address: str | None, records: list, reader,  # noqa: ANN001
                    labels: dict, scenario: str) -> dict:
    spans = list(recorder.spans)
    index = {s.context.span_id: i for i, s in enumerate(spans)}
    parent_id = parent.get_span_context().span_id if parent is not None else None

    def ref(span_id, named: str) -> str:  # noqa: ANN001
        if not span_id:
            return named
        if parent_id is not None and span_id == parent_id:
            return "app"
        return f"span:{index[span_id]}" if span_id in index else "other"

    cursors: dict = {}

    def cursor_ref(value) -> str:  # noqa: ANN001
        if not isinstance(value, int) or isinstance(value, bool):
            return f"<non-int:{type(value).__name__.lower()}>"
        if value == 0:
            return "cursor:0"
        return f"cursor:{cursors.setdefault(value, len(cursors) + 1)}"

    def attr_map(attributes) -> dict:  # noqa: ANN001
        out = {}
        for key, value in (attributes or {}).items():
            out[key] = cursor_ref(value) if key == "db.mongodb.cursor_id" else (
                list(value) if isinstance(value, tuple) else value)
        return out

    def server_field(attrs: dict) -> str:
        if "server.address" not in attrs:
            return "absent"
        return "configured" if attrs["server.address"] == address else "other"

    def consistent(attrs: dict) -> bool:
        code = attrs.get("db.response.status_code")
        if code is None:
            return True
        return isinstance(code, str) and code.isascii() and code.isdigit() and attrs.get("error.type") == code

    snap: dict = {"span_names": [s.name for s in spans], "spans": {}}
    for i, s in enumerate(spans):
        attrs = attr_map(s.attributes)
        snap["spans"][str(i)] = {
            "name": s.name, "kind": s.kind.name, "scope": s.instrumentation_scope.name,
            "status": s.status.status_code.name, "status_description": s.status.description or "",
            "server_address": server_field(attrs), "status_code_consistent": consistent(attrs), "attributes": attrs,
            "event_names": [e.name for e in s.events],
            "events": {str(j): {"name": e.name, "attributes": attr_map(e.attributes)} for j, e in enumerate(s.events)},
            "links": [ref(link.context.span_id, "other") for link in s.links],
            "parent": ref(s.parent.span_id if s.parent is not None else 0, "root"),
            "duration_s": ((s.end_time or s.start_time) - s.start_time) / 1e9,
        }
    if parent is not None and hasattr(parent, "attributes"):
        snap["app_span_attribute_keys"] = sorted(parent.attributes or {})
    out_records = {}
    for i, data in enumerate(records):
        record = getattr(data, "log_record", data)
        scope = getattr(data, "instrumentation_scope", None)
        span_id = getattr(record, "span_id", 0) or 0
        out_records[str(i)] = {
            "scope": scope.name if scope is not None else None, "severity": record.severity_text,
            "body": record.body, "attributes": attr_map(record.attributes), "context": ref(span_id, "none"),
        }
    snap["records"] = out_records
    snap["record_count"] = len(out_records)
    metric: dict = {"count": 0}
    data = reader.get_metrics_data()
    for rm in (data.resource_metrics if data else ()):
        for sm in rm.scope_metrics:
            if sm.scope.name != _MG_SCOPE:
                continue
            for m in sm.metrics:
                if m.name != "db.client.operation.duration":
                    continue
                series = []
                for point in m.data.data_points:
                    attrs = attr_map(point.attributes)
                    key = "\x00".join(sorted(f"{k}={v}" for k, v in attrs.items()))
                    exemplar = "none"
                    if point.exemplars and point.exemplars[0].span_id:
                        exemplar = ref(point.exemplars[0].span_id, "none")
                    series.append((key, {"attributes": attrs, "count": point.count,
                                         "server_address": server_field(attrs), "exemplar": exemplar}))
                series.sort(key=lambda item: item[0])
                metric = {"scope": sm.scope.name, "unit": m.unit, "count": sum(v["count"] for _, v in series),
                          "series": {str(i): v for i, (_, v) in enumerate(series)}}
    snap["metric"] = metric
    if scenario == "operation_name_table":
        table = {}
        for label, (first, end) in labels.items():
            names = [str(s.attributes["db.operation.name"]) for s in spans[first:end]
                     if "db.operation.name" in (s.attributes or {})]
            table[label] = ",".join(names) if names else "<none>"
        snap["operation_names"] = table
    return snap


def kind_mongo_command(case: dict) -> dict:  # noqa: PLR0915
    from opentelemetry import trace

    try:
        import pymongo
        from staffops_otel_helper.ext import mongo as helper_mongo
    except ImportError as exc:
        return {"error": f"mongo_command: {type(exc).__name__}: {exc}"}
    uri = os.environ["PARITY_MONGO_URI"]
    inp = case.get("input") or {}
    scenario = inp.get("scenario", "")
    app_name = ("parity-" + case["id"])[:128]
    # (1) seed with a client closed before the patches exist.
    admin = pymongo.MongoClient(uri)
    try:
        admin.admin.command({"configureFailPoint": "failCommand", "mode": "off"})
        admin.drop_database(_MG_DB)
        state = _mongo_seed(admin, scenario)
        if inp.get("failpoint"):
            _mongo_failpoint(admin, app_name, inp["failpoint"])
    except Exception as exc:  # noqa: BLE001
        return {"adapter_error": f"mongo seed: {type(exc).__name__}: {exc}"}
    finally:
        admin.close()
    address = _mongo_uri_host(uri)

    # (2) the helper with the case's environment, the package, the client.
    reader = _add_metric_reader()
    _, snap = _setup(case)
    if "error" in snap:
        _flush_and_shutdown()
        return snap
    if not reader.parity_attached:
        return {"adapter_error": "meter reader: the helper built no SDK MeterProvider (the wrapped __init__ never ran)"}
    recorder = _new_mongo_span_recorder()
    provider = trace.get_tracer_provider()
    if not hasattr(provider, "add_span_processor"):
        return {"adapter_error": "span reader: the installed TracerProvider takes no span processor"}
    provider.add_span_processor(recorder)
    from staffops_otel_helper._otel_logs import import_logs_module
    from staffops_otel_helper.logging_setup import HelperLogHandler

    sdk_logs = import_logs_module("opentelemetry.sdk.logs")
    log_export = import_logs_module("opentelemetry.sdk.logs.export")
    memory = (getattr(log_export, "InMemoryLogRecordExporter", None) or log_export.InMemoryLogExporter)()
    logger_provider = sdk_logs.LoggerProvider()
    logger_provider.add_log_record_processor(log_export.SimpleLogRecordProcessor(memory))
    record_logger = logging.getLogger("staffops_otel_helper.failure.mongo")
    record_logger.addHandler(HelperLogHandler(logging.NOTSET, logger_provider, False))
    if not helper_mongo.instrument_mongo(metric_target=inp.get("metric_target", True)):
        return {"error": "mongo_command: instrument_mongo() returned False (see the diagnostics)"}
    options = {"appname": app_name, "retryReads": inp.get("retry_reads", True)}
    client = pymongo.MongoClient(uri, **options)

    def make_async():  # noqa: ANN202
        return pymongo.AsyncMongoClient(uri, **options)

    # (3) the scenario under parity-parent.
    parent = None
    labels: dict = {}
    if inp.get("parent", "app") != "none":
        parent = trace.get_tracer("parity.app").start_span("parity-parent")
    try:
        if parent is not None:
            with trace.use_span(parent, end_on_exit=False):
                problem = _mongo_scenario(scenario, inp, client, make_async, recorder, labels, state)
        else:
            problem = _mongo_scenario(scenario, inp, client, make_async, recorder, labels, state)
    except Exception as exc:  # noqa: BLE001 - a call the scenario does not expect to fail
        problem = f"scenario {scenario}: {type(exc).__name__}: {exc}"
    finally:
        if parent is not None:
            parent.end()
    if problem:
        return {"adapter_error": problem}

    # (4) the snapshot, then the clean-up (uninstrumented).
    out = _mongo_snapshot(recorder, parent, address, memory.get_finished_logs(), reader, labels, scenario)
    snap.update(out)
    helper_mongo._uninstrument()
    try:
        client.close()
        cleanup = pymongo.MongoClient(uri)
        cleanup.admin.command({"configureFailPoint": "failCommand", "mode": "off"})
        cleanup.drop_database(_MG_DB)
        cleanup.close()
    except Exception:  # noqa: BLE001 - the next case starts by resetting both
        pass
    _flush_and_shutdown()
    return snap


# ── kafka_message / amqp_message (design MQ-D21 of specs/messaging-instrumentation, task MX4, 2026-12-12) ──
# Placeholders until MX7 adds the [kafka] extra and MX8 the [rabbitmq] extra, each replacing its function with the
# scenario runner and readers of parity/README.md. Until then a setup error naming the task, so every case is a
# behavior mismatch (strict xfail:MX7 / xfail:MX8) and never an adapter error. The runner only spawns them with
# PARITY_KAFKA_BOOTSTRAP / PARITY_RABBITMQ_URI set.
#
# kafka_message runner (task MX7, 2026-12-12): the order and readers of parity/README.md "Messaging cases". Broker
# objects through an uninstrumented AdminClient; the helper's producer and consumer from the [kafka] extra; spans
# through a start-order processor on the installed TracerProvider (the mongo_command seam), records through the
# helper's own HelperLogHandler on the package's record logger, metrics through an InMemoryMetricReader appended
# to the helper's MeterProvider; stdout and stderr teed for the dump. The consumer is assigned the sent partition
# at the sent offset (group.id set, no group join, no commit) and hands only that message to the process span.
_KF_TOPIC, _KF_SMALL, _KF_GROUP, _KF_CLIENT = "parity.messages", "parity.small", "parity-group", "parity-client"
_KF_SCOPE = "StaffOps.OtelHelper.Kafka"
_KF_STORED_TP = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"
_KF_STORED_SPAN = 0xB7AD6B7169203331
_KF_DECOY_TP = "00-11111111111111111111111111111111-2222222222222222-01"
_KF_MALFORMED_TP = "00-parity-not-a-traceparent-01"
_KF_EXTRA_TRACE = 0x0AF7651916CD43DD8448EB211C8031A0
_KF_TIMEOUT_S = 30.0


class _KfTee:
    """A text stream that writes through to ``stream`` and keeps a copy (the dump's ``console``)."""

    def __init__(self, stream) -> None:  # noqa: ANN001
        self._stream = stream
        self.parts: list[str] = []

    def write(self, text: str) -> int:
        self.parts.append(text)
        return self._stream.write(text)

    def flush(self) -> None:
        self._stream.flush()

    def __getattr__(self, name: str):  # noqa: ANN204
        return getattr(self._stream, name)


class _KfParityError(Exception):
    """The handler failure of the handler_failure scenario: its D15 override type is the case's error_type."""

    def __init__(self, type_value: str) -> None:
        super().__init__("parity handler failure")
        self.__otel_error_type__ = type_value


def _kf_span_recorder():  # noqa: ANN202
    """The Kafka package's recording spans in start order, as a real SDK SpanProcessor (see the Mongo one)."""
    from opentelemetry.sdk.trace import SpanProcessor

    class _Recorder(SpanProcessor):
        def __init__(self) -> None:
            self.spans: list = []

        def on_start(self, span, parent_context=None) -> None:  # noqa: ANN001
            if span.instrumentation_scope is not None and span.instrumentation_scope.name == _KF_SCOPE:
                self.spans.append(span)

        def on_end(self, span) -> None:  # noqa: ANN001
            pass

        def shutdown(self) -> None:
            pass

        def force_flush(self, timeout_millis: int = 30000) -> bool:  # noqa: ARG002
            return True

    return _Recorder()


def _kf_topics(bootstrap: str) -> None:
    """Create parity.messages and parity.small (max.message.bytes=1024), one partition each; idempotent."""
    from confluent_kafka import KafkaError
    from confluent_kafka.admin import AdminClient, NewTopic

    admin = AdminClient({"bootstrap.servers": bootstrap})
    futures = admin.create_topics([NewTopic(_KF_TOPIC, 1, 1),
                                   NewTopic(_KF_SMALL, 1, 1, config={"max.message.bytes": "1024"})],
                                  operation_timeout=_KF_TIMEOUT_S, request_timeout=_KF_TIMEOUT_S)
    for future in futures.values():
        try:
            future.result(_KF_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001 - a KafkaException carrying the KafkaError
            error = exc.args[0] if exc.args else None
            if getattr(error, "code", lambda: None)() != KafkaError.TOPIC_ALREADY_EXISTS:
                raise


def _kf_extra_links(inp: dict) -> list:
    """``extra_links`` sampled span contexts of the fixed trace, then one invalid one (dropped by the helper)."""
    from opentelemetry.trace import INVALID_SPAN_CONTEXT, SpanContext, TraceFlags

    count = inp.get("extra_links", 0)
    if not count:
        return []
    links = [SpanContext(_KF_EXTRA_TRACE, int(f"e{i + 1:015x}", 16), is_remote=True,
                         trace_flags=TraceFlags(TraceFlags.SAMPLED)) for i in range(count)]
    return links + [INVALID_SPAN_CONTEXT]


def _kf_headers(inp: dict) -> list:
    headers = [("x-parity-app", b"1")]
    if inp.get("sentinels"):
        headers.append(("x-parity-secret", b"parity-secret-header"))
    if inp.get("preset_traceparent"):
        headers.append(("traceparent", _KF_DECOY_TP.encode()))
    return headers


def _kf_stored(inp: dict) -> dict:
    mode = inp.get("stored_context", "valid")
    if mode == "missing_traceparent":
        return {"baggage": "parity=stored"}
    if mode == "malformed_traceparent":
        return {"traceparent": _KF_MALFORMED_TP}
    return {"traceparent": _KF_STORED_TP, "baggage": "parity=stored"}


def _kf_send(state: dict, inp: dict, producer, raw_producer) -> str | None:  # noqa: ANN001,PLR0911
    """Step 3, send side, under parity-parent and the baggage parity=1; returns an adapter problem or None."""
    import contextlib

    from opentelemetry import baggage as otel_baggage
    from opentelemetry import context as otel_context
    from opentelemetry import trace
    from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

    from staffops_otel_helper.ext import kafka as helper_kafka

    scenario = inp["scenario"]
    token = otel_context.attach(otel_baggage.set_baggage("parity", "1"))
    parent = None
    try:
        if inp.get("parent", "app") != "none":
            parent = trace.get_tracer("parity.app").start_span("parity-parent")
            state["parent"] = parent
        with contextlib.ExitStack() as scopes:
            if parent is not None:
                scopes.enter_context(trace.use_span(parent, end_on_exit=False))
            links = _kf_extra_links(inp)
            if links:
                scopes.enter_context(helper_kafka.send_links(*links))
            if scenario == "outbox_relay":
                scopes.enter_context(helper_kafka.outbox(_kf_stored(inp)))
            result: dict = {}

            def delivered(error, message) -> None:  # noqa: ANN001
                result["error"], result["message"] = error, message

            payload = b"parity-secret-payload" if inp.get("sentinels") else b"parity-message"
            if inp.get("tombstone"):
                payload = None  # a null value (MX14: kafka.message.tombstone)
            key = inp.get("message_key")
            if scenario in ("send_then_process", "handler_failure", "outbox_relay"):
                if inp.get("duplicate_traceparent"):
                    carrier: dict = {}
                    TraceContextTextMapPropagator().inject(carrier)
                    headers = _kf_headers(inp) + [("traceparent", _KF_DECOY_TP.encode()),
                                                  ("traceparent", carrier["traceparent"].encode())]
                    raw_producer.produce(_KF_TOPIC, value=payload, key=key, headers=headers, on_delivery=delivered)
                    raw_producer.flush(_KF_TIMEOUT_S)
                else:
                    producer.produce(_KF_TOPIC, value=payload, key=key, headers=_kf_headers(inp),
                                     on_delivery=delivered)
                    producer.flush(_KF_TIMEOUT_S)
                if "message" not in result:
                    return "send: no delivery report"
                if result["error"] is not None:
                    return f"send: {result['error']}"
                state["sent"] = result["message"]
            elif scenario == "send_fire_and_forget":
                topic, value = (_KF_SMALL, os.urandom(2048)) if inp.get("oversize") else (_KF_TOPIC, payload)
                producer.produce(topic, value=value, key=key, headers=_kf_headers(inp))
                if producer.flush(_KF_TIMEOUT_S):
                    return "fire-and-forget: the delivery report was not served"
            elif scenario == "broker_failure":
                producer.produce(_KF_SMALL, value=os.urandom(2048), key=key, headers=_kf_headers(inp),
                                 on_delivery=delivered)
                producer.flush(_KF_TIMEOUT_S)
                if "message" not in result:
                    return "broker failure: no delivery report"
            else:
                return f"unsupported scenario {scenario!r}"
    finally:
        if parent is not None:
            parent.end()
        otel_context.detach(token)
    return None


def _kf_process(state: dict, inp: dict, bootstrap: str, settings: dict) -> str | None:  # noqa: ANN001
    """Step 3, process side: the sent message, read by an assigned consumer, given to the process span."""
    import contextlib

    from confluent_kafka import TopicPartition
    from opentelemetry import baggage as otel_baggage
    from opentelemetry import trace

    from staffops_otel_helper.ext import kafka as helper_kafka

    sent = state["sent"]
    consumer = helper_kafka.kafka_consumer({"bootstrap.servers": bootstrap, "client.id": _KF_CLIENT,
                                            "group.id": _KF_GROUP, "enable.auto.commit": False,
                                            "auto.offset.reset": "earliest"}, **settings)
    if not isinstance(consumer, helper_kafka.KafkaConsumer):
        return "kafka_consumer() did not return a KafkaConsumer (see the diagnostics)"
    try:
        consumer.assign([TopicPartition(sent.topic(), sent.partition(), sent.offset())])
        deadline = time.monotonic() + _KF_TIMEOUT_S
        message = None
        while message is None and time.monotonic() < deadline:
            got = consumer.poll(1.0)
            if got is not None and got.error() is None and got.partition() == sent.partition() \
                    and got.offset() == sent.offset():
                message = got
        if message is None:
            return "consume: the sent message was not received"
        state["headers"] = sorted(name for name, _ in (message.headers() or []))
        consumer_span = None
        if inp.get("process_parent") == "consumer":
            consumer_span = trace.get_tracer("parity.app").start_span("parity-consumer")
            state["consumer"] = consumer_span
        with contextlib.ExitStack() as scopes:
            if consumer_span is not None:
                scopes.enter_context(trace.use_span(consumer_span, end_on_exit=False))
            try:
                with consumer.process(message, link_only=inp.get("link_only", False), links=_kf_extra_links(inp)):
                    state["baggage"] = otel_baggage.get_baggage("parity")
                    if inp["scenario"] == "handler_failure":
                        if inp.get("handler_error") == "cancelled":
                            raise asyncio.CancelledError()
                        raise _KfParityError(inp.get("error_type", "parity.handler_error"))
            except (_KfParityError, asyncio.CancelledError):
                pass
        if consumer_span is not None:
            consumer_span.end()
    finally:
        consumer.close()
    return None


def _kf_snapshot(state: dict, address: tuple, records: list, reader, console: str) -> dict:  # noqa: ANN001
    spans = list(state["recorder"].spans)
    index = {s.context.span_id: i for i, s in enumerate(spans)}
    named = {}
    for key, span in (("app", state.get("parent")), ("consumer", state.get("consumer"))):
        if span is not None:
            named[span.get_span_context().span_id] = key
    extras = {int(f"e{i + 1:015x}", 16): f"extra:{i}" for i in range(16)}

    def ref(span_id, default: str) -> str:  # noqa: ANN001
        if not span_id:
            return default
        if span_id in named:
            return named[span_id]
        if span_id == _KF_STORED_SPAN:
            return "stored"
        if span_id in index:
            return f"span:{index[span_id]}"
        return extras.get(span_id, "other")

    def attr_map(attributes) -> dict:  # noqa: ANN001
        return {k: list(v) if isinstance(v, tuple) else v for k, v in (attributes or {}).items()}

    def server_field(attrs: dict) -> str:
        if "server.address" not in attrs:
            return "absent"
        return "configured" if (attrs["server.address"], attrs.get("server.port")) == address else "other"

    snap: dict = {"span_names": [s.name for s in spans], "spans": {}}
    dump_spans = []
    for i, s in enumerate(spans):
        attrs = attr_map(s.attributes)
        snap["spans"][str(i)] = {
            "name": s.name, "kind": s.kind.name, "scope": s.instrumentation_scope.name,
            "schema_url": s.instrumentation_scope.schema_url or "", "status": s.status.status_code.name,
            "status_description": s.status.description or "", "server_address": server_field(attrs),
            "attributes": attrs, "event_names": [e.name for e in s.events],
            "links": [ref(link.context.span_id, "other") for link in s.links],
            "parent": ref(s.parent.span_id if s.parent is not None else 0, "root"),
        }
        dump_spans.append({"name": s.name, "attributes": attrs, "status_description": s.status.description or "",
                           "events": [{"name": e.name, "attributes": attr_map(e.attributes)} for e in s.events]})
    out_records, dump_records = {}, []
    for data in records:
        record = getattr(data, "log_record", data)
        attrs = attr_map(record.attributes)
        if attrs.get("messaging.system.name") != "kafka":
            continue
        out_records[str(len(out_records))] = {"severity": record.severity_text, "body": record.body,
                                              "attributes": attrs,
                                              "context": ref(getattr(record, "span_id", 0) or 0, "none")}
        dump_records.append({"body": record.body, "attributes": attrs})
    snap["records"] = out_records
    snap["record_count"] = len(out_records)
    out_metrics, dump_metrics = {}, []
    data = reader.get_metrics_data()
    for rm in (data.resource_metrics if data else ()):
        for sm in rm.scope_metrics:
            if sm.scope.name != _KF_SCOPE:
                continue
            for m in sm.metrics:
                series = []
                for point in m.data.data_points:
                    attrs = attr_map(point.attributes)
                    count = point.count if hasattr(point, "bucket_counts") else point.value
                    exemplar = "none"
                    if getattr(point, "exemplars", None) and point.exemplars[0].span_id:
                        exemplar = ref(point.exemplars[0].span_id, "none")
                    key = "\x00".join(sorted(f"{k}={v}" for k, v in attrs.items()))
                    series.append((key, {"attributes": attrs, "count": count, "server_address": server_field(attrs),
                                         "exemplar": exemplar}))
                    dump_metrics.append(attrs)
                if not series:
                    continue
                series.sort(key=lambda item: item[0])
                out_metrics[m.name] = {"scope": sm.scope.name, "schema_url": sm.scope.schema_url or "",
                                       "unit": m.unit, "count": sum(v["count"] for _, v in series),
                                       "series": {str(i): v for i, (_, v) in enumerate(series)}}
    snap["metrics"] = out_metrics
    if "headers" in state:
        snap["message_headers"] = state["headers"]
    if state.get("baggage") is not None:
        snap["handler_baggage"] = state["baggage"]
    snap["dump"] = json.dumps({"spans": dump_spans, "records": dump_records, "metrics": dump_metrics,
                               "diagnostics": "\n".join(_captured), "console": console}, default=str)
    return snap


def kind_kafka_message(case: dict) -> dict:
    from opentelemetry import trace

    try:
        import confluent_kafka
        from staffops_otel_helper.ext import kafka as helper_kafka
    except ImportError as exc:
        return {"error": f"kafka_message: {type(exc).__name__}: {exc}"}
    bootstrap = os.environ["PARITY_KAFKA_BOOTSTRAP"]
    address = helper_kafka.parse_bootstrap(bootstrap)
    inp = case.get("input") or {}
    # (1) broker objects, with clients the helper does not instrument.
    try:
        _kf_topics(bootstrap)
        raw_producer = confluent_kafka.Producer({"bootstrap.servers": bootstrap, "compression.type": "none"})
    except Exception as exc:  # noqa: BLE001
        return {"adapter_error": f"kafka topics: {type(exc).__name__}: {exc}"}

    # (2) the helper with the case's environment, then the package.
    out_tee, err_tee = _KfTee(sys.stdout), _KfTee(sys.stderr)
    sys.stdout, sys.stderr = out_tee, err_tee
    reader = _add_metric_reader()
    _, snap = _setup(case)
    if "error" in snap:
        _flush_and_shutdown()
        return snap
    if not reader.parity_attached:
        return {"adapter_error": "meter reader: the helper built no SDK MeterProvider (the wrapped __init__ never ran)"}
    recorder = _kf_span_recorder()
    provider = trace.get_tracer_provider()
    if not hasattr(provider, "add_span_processor"):
        return {"adapter_error": "span reader: the installed TracerProvider takes no span processor"}
    provider.add_span_processor(recorder)
    from staffops_otel_helper._otel_logs import import_logs_module
    from staffops_otel_helper.logging_setup import HelperLogHandler

    sdk_logs = import_logs_module("opentelemetry.sdk.logs")
    log_export = import_logs_module("opentelemetry.sdk.logs.export")
    memory = (getattr(log_export, "InMemoryLogRecordExporter", None) or log_export.InMemoryLogExporter)()
    logger_provider = sdk_logs.LoggerProvider()
    logger_provider.add_log_record_processor(log_export.SimpleLogRecordProcessor(memory))
    logging.getLogger("staffops_otel_helper.failure.kafka").addHandler(
        HelperLogHandler(logging.NOTSET, logger_provider, False))
    settings: dict = {"record_message_key": bool(inp.get("key_option", False))}
    if inp.get("template"):
        template = inp["template"]
        settings["destination_template"] = lambda _topic: template
    producer_conf = {"bootstrap.servers": bootstrap, "client.id": _KF_CLIENT, "compression.type": "none"}
    if inp.get("no_ack"):
        # acks=0 (MX14): no broker answer, so librdkafka reports an invalid offset; idempotence needs acks=all.
        producer_conf.update({"acks": 0, "enable.idempotence": False})
    producer = helper_kafka.kafka_producer(producer_conf, **settings)
    if not isinstance(producer, helper_kafka.KafkaProducer):
        return {"error": "kafka_message: kafka_producer() did not return a KafkaProducer (see the diagnostics)"}

    # (3) the scenario.
    state: dict = {"recorder": recorder}
    try:
        problem = _kf_send(state, inp, producer, raw_producer)
        if problem is None and "sent" in state:
            problem = _kf_process(state, inp, bootstrap, settings)
    except Exception as exc:  # noqa: BLE001 - a call the scenario does not expect to fail
        problem = f"scenario {inp.get('scenario')}: {type(exc).__name__}: {exc}"
    if problem:
        return {"adapter_error": problem}

    # (4) the snapshot.
    snap.update(_kf_snapshot(state, address, memory.get_finished_logs(), reader,
                             "".join(out_tee.parts) + "".join(err_tee.parts)))
    _flush_and_shutdown()
    return snap


# amqp_message runner (task MX8, 2026-12-12): the order and readers of parity/README.md "Messaging cases". Broker
# objects and the queue_depth seed through an uninstrumented pika BlockingConnection closed before
# instrument_rabbitmq() (the patches are per class); the client is pika's BlockingConnection (MQ-D24: the confirm
# nack is mapped on a blocking channel), or aio-pika with PARITY_AMQP_CLIENT=aio-pika (CI runs both). The process
# step receives with the client's raw consumer (BlockingChannel.consume() / queue.iterator()) and hands the
# delivery to process(). Readers as kafka_message: spans through a start-order processor, records through the
# helper's HelperLogHandler on the package's record logger, metrics through an InMemoryMetricReader on the helper's
# MeterProvider, stdout and stderr teed for the dump. pika, aio_pika and aiormq log at ERROR here: their INFO lines
# quote the connection parameters, the virtual host included (the application's logging, not the helper's).
_MQ_SCOPE = "StaffOps.OtelHelper.RabbitMQ"
_MQ_EXCHANGE, _MQ_QUEUE, _MQ_KEY = "parity.exchange", "parity.queue", "parity.key"
_MQ_REJECT, _MQ_DLQ, _MQ_MISSING, _MQ_TEMPORARY = "parity.reject", "parity.dlq", "parity.missing", "parity.temporary"
_MQ_UNBOUND = "parity.unbound"  # a direct exchange never bound (MX22)
_MQ_STORED_TP = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"
_MQ_STORED_SPAN = 0xB7AD6B7169203331
_MQ_DECOY_TP = "00-11111111111111111111111111111111-2222222222222222-01"
_MQ_MALFORMED_TP = "00-parity-not-a-traceparent-01"
_MQ_EXTRA_TRACE = 0x0AF7651916CD43DD8448EB211C8031A0
_MQ_TIMEOUT_S = 10.0


class _MqTee:
    """A text stream that writes through to ``stream`` and keeps a copy (the dump's ``console``)."""

    def __init__(self, stream) -> None:  # noqa: ANN001
        self._stream = stream
        self.parts: list[str] = []

    def write(self, text: str) -> int:
        self.parts.append(text)
        return self._stream.write(text)

    def flush(self) -> None:
        self._stream.flush()

    def __getattr__(self, name: str):  # noqa: ANN204
        return getattr(self._stream, name)


class _MqParityError(Exception):
    """The handler failure of the handler_failure scenario: its D15 override type is the case's error_type."""

    def __init__(self, type_value: str) -> None:
        super().__init__("parity handler failure")
        if type_value:
            self.__otel_error_type__ = type_value


def _mq_span_recorder():  # noqa: ANN202
    """The RabbitMQ package's recording spans in start order, as a real SDK SpanProcessor (see the Mongo one)."""
    from opentelemetry.sdk.trace import SpanProcessor

    class _Recorder(SpanProcessor):
        def __init__(self) -> None:
            self.spans: list = []
            self.ended: set = set()

        def on_start(self, span, parent_context=None) -> None:  # noqa: ANN001
            if span.instrumentation_scope is not None and span.instrumentation_scope.name == _MQ_SCOPE:
                self.spans.append(span)

        def on_end(self, span) -> None:  # noqa: ANN001
            self.ended.add(span.context.span_id)

        def shutdown(self) -> None:
            pass

        def force_flush(self, timeout_millis: int = 30000) -> bool:  # noqa: ARG002
            return True

    return _Recorder()


def _mq_address(uri: str) -> tuple:
    """The host and port of PARITY_RABBITMQ_URI ("configured", parity/README.md)."""
    from urllib.parse import urlsplit

    parts = urlsplit(uri)
    return parts.hostname, parts.port or (5671 if parts.scheme == "amqps" else 5672)


def _mq_broker(uri: str, scenario: str) -> None:
    """Step 1: the exchange and the three queues (durable, not exclusive, not auto-delete; created when missing,
    a passive check first), the binding, the purges, and the queue_depth seed, on a connection closed before the
    package is installed."""
    import pika
    from pika.exceptions import ChannelClosedByBroker

    connection = pika.BlockingConnection(pika.URLParameters(uri))
    try:
        channel = connection.channel()

        def ensure(passive, declare) -> None:  # noqa: ANN001
            nonlocal channel
            try:
                passive(channel)
            except ChannelClosedByBroker:  # the 404 closed the channel
                channel = connection.channel()
                declare(channel)

        ensure(lambda c: c.exchange_declare(_MQ_EXCHANGE, exchange_type="direct", passive=True),
               lambda c: c.exchange_declare(_MQ_EXCHANGE, exchange_type="direct", durable=True))
        ensure(lambda c: c.exchange_declare(_MQ_UNBOUND, exchange_type="direct", passive=True),
               lambda c: c.exchange_declare(_MQ_UNBOUND, exchange_type="direct", durable=True))
        for name, arguments in ((_MQ_QUEUE, None), (_MQ_REJECT, {"x-max-length": 0, "x-overflow": "reject-publish"}),
                                (_MQ_DLQ, None)):
            ensure(lambda c, n=name: c.queue_declare(n, passive=True),
                   lambda c, n=name, a=arguments: c.queue_declare(n, durable=True, arguments=a))
        channel.queue_bind(_MQ_QUEUE, _MQ_EXCHANGE, routing_key=_MQ_KEY)
        for name in (_MQ_QUEUE, _MQ_REJECT, _MQ_DLQ):
            channel.queue_purge(name)
        if scenario == "queue_depth":
            channel.confirm_delivery()
            for _ in range(3):
                channel.basic_publish("", _MQ_DLQ, b"parity")
    finally:
        connection.close()


def _mq_extra_links(inp: dict) -> list:
    """``extra_links`` sampled span contexts of the fixed trace, then one invalid one (dropped by the helper)."""
    from opentelemetry.trace import INVALID_SPAN_CONTEXT, SpanContext, TraceFlags

    count = inp.get("extra_links", 0)
    if not count:
        return []
    links = [SpanContext(_MQ_EXTRA_TRACE, int(f"e{i + 1:015x}", 16), is_remote=True,
                         trace_flags=TraceFlags(TraceFlags.SAMPLED)) for i in range(count)]
    return links + [INVALID_SPAN_CONTEXT]


def _mq_message(inp: dict) -> tuple[dict, bytes]:
    headers = {"x-parity-app": "1"}
    body = b"parity"
    if inp.get("sentinels"):
        headers["x-parity-secret"] = "parity-secret-header"
        body = b"parity-secret-payload"
    if inp.get("preset_traceparent"):
        headers["traceparent"] = _MQ_DECOY_TP
    return headers, body


def _mq_stored(inp: dict) -> dict:
    stored = {"traceparent": _MQ_STORED_TP, "baggage": "parity=stored"}
    kind = inp.get("stored_context", "valid")
    if kind == "missing_traceparent":
        del stored["traceparent"]
    elif kind == "malformed_traceparent":
        stored["traceparent"] = _MQ_MALFORMED_TP
    return stored


def _mq_send_scopes(stack, state: dict, inp: dict, helper) -> None:  # noqa: ANN001
    """The send's scopes, in Go's order: parity-parent (with baggage parity=1), send links, template, outbox."""
    from opentelemetry import baggage, context, trace

    token = context.attach(baggage.set_baggage("parity", "1"))
    stack.callback(context.detach, token)
    if inp.get("parent", "app") != "none":
        parent = trace.get_tracer("parity.app").start_span("parity-parent")
        state["parent"] = parent
        stack.callback(parent.end)
        stack.enter_context(trace.use_span(parent, end_on_exit=False))
    if state["extra"]:
        stack.enter_context(helper.send_links(*state["extra"]))
    if inp.get("template"):
        stack.enter_context(helper.send_template(inp["template"]))
    if inp.get("scenario") == "outbox_relay":
        stack.enter_context(helper.outbox(_mq_stored(inp)))


def _mq_handler(state: dict, inp: dict, settle) -> None:  # noqa: ANN001
    """The handler inside the process span: baggage read, settlement, failure."""
    from opentelemetry import baggage

    value = baggage.get_baggage("parity")
    if value is not None:
        state["baggage"] = str(value)
    scenario = inp.get("scenario")
    settlement = inp.get("settlement") or ("nack" if scenario == "nack" else None)
    if settlement:
        settle(settlement, bool(inp.get("requeue", False)))
        state["settled"] = True
    if scenario == "handler_failure":
        if inp.get("handler_error", "exception") == "cancelled":
            raise asyncio.CancelledError()
        raise _MqParityError(inp.get("error_type", ""))


def _mq_process_options(state: dict, inp: dict) -> dict:
    options: dict = {"links": state["extra"]}
    if inp.get("link_only"):
        options["link_only"] = True
    if inp.get("template"):
        options["template"] = inp["template"]
    return options


def _mq_targets(inp: dict, queue: str) -> tuple[str, str]:
    """The default exchange routes on the queue name (MX14: an anonymous queue is the RPC-reply pattern)."""
    if inp.get("exchange") == "default":
        return "", queue
    return _MQ_EXCHANGE, _MQ_KEY


def _mq_run_pika(state: dict, inp: dict, uri: str, helper) -> str | None:  # noqa: ANN001, PLR0915
    import contextlib

    import pika
    from opentelemetry import trace

    connection = pika.BlockingConnection(pika.URLParameters(uri))
    try:
        channel = connection.channel()
        queue = _MQ_QUEUE
        if inp.get("queue") in ("anonymous", "temporary"):
            name = "" if inp["queue"] == "anonymous" else _MQ_TEMPORARY
            queue = channel.queue_declare(name, exclusive=True, auto_delete=True).method.queue
            channel.queue_bind(queue, _MQ_EXCHANGE, routing_key=_MQ_KEY)
        exchange, key = _mq_targets(inp, queue)
        headers, body = _mq_message(inp)
        properties = pika.BasicProperties(headers=headers, message_id="parity-message-id",
                                          correlation_id="parity-correlation-id")
        scenario = inp.get("scenario")
        with contextlib.ExitStack() as stack:
            _mq_send_scopes(stack, state, inp, helper)
            if scenario == "closed_channel":
                # A publish on a channel the application closed (MX14): pika's ChannelWrongStateError.
                closed = connection.channel()
                closed.close()
                try:
                    closed.basic_publish(exchange, key, body, properties)
                except pika.exceptions.ChannelWrongStateError:
                    return None
                return "closed_channel: the publish on a closed channel succeeded"
            if scenario == "broker_failure":
                channel.confirm_delivery()
                try:
                    channel.basic_publish("", _MQ_REJECT, body, properties)
                except pika.exceptions.NackError:
                    return None
                return "broker_failure: the publish was not nacked"
            if scenario == "returned_message":
                # A mandatory publish to an exchange with no binding (MX22) on a blocking channel in confirm mode:
                # the broker returns the message (312) and pika raises UnroutableError.
                channel.confirm_delivery()
                try:
                    channel.basic_publish(_MQ_UNBOUND, _MQ_KEY, body, properties, mandatory=True)
                except pika.exceptions.UnroutableError:
                    return None
                return "returned_message: the publish was not returned"
            channel.basic_publish(exchange, key, body, properties)
        deliveries = channel.consume(queue, inactivity_timeout=_MQ_TIMEOUT_S)
        method, received, _ = next(deliveries)
        if method is None:
            return f"no delivery within {_MQ_TIMEOUT_S:.0f} s"
        state["headers"] = sorted((received.headers or {}).keys())

        def settle(settlement: str, requeue: bool) -> None:
            if settlement == "reject":
                channel.basic_reject(method.delivery_tag, requeue=requeue)
            else:
                channel.basic_nack(method.delivery_tag, requeue=requeue)

        failed = None
        consumer = None
        try:
            with contextlib.ExitStack() as stack:
                if inp.get("process_parent") == "consumer":
                    consumer = trace.get_tracer("parity.app").start_span("parity-consumer")
                    state["consumer"] = consumer
                    stack.enter_context(trace.use_span(consumer, end_on_exit=False))
                stack.enter_context(helper.process(channel, method, received, **_mq_process_options(state, inp)))
                _mq_handler(state, inp, settle)
        except (Exception, asyncio.CancelledError) as exc:  # noqa: BLE001 - the handler's failure, observed
            failed = exc
        finally:
            if consumer is not None:
                consumer.end()
        if not state.get("settled"):
            if failed is not None:
                channel.basic_nack(method.delivery_tag, requeue=False)
            else:
                channel.basic_ack(method.delivery_tag)
        if failed is not None and not isinstance(failed, (_MqParityError, asyncio.CancelledError)):
            return f"handler: {type(failed).__name__}: {failed}"
        channel.cancel()
        return None
    finally:
        try:
            connection.close()
        except Exception:  # noqa: BLE001
            pass


async def _mq_run_aio(state: dict, inp: dict, uri: str, helper) -> str | None:  # noqa: ANN001, PLR0915
    import contextlib

    import aio_pika
    from opentelemetry import trace

    connection = await aio_pika.connect(uri)
    try:
        channel = await connection.channel()  # publisher confirms: the channel default
        queue = await channel.get_queue(_MQ_QUEUE, ensure=False)
        if inp.get("queue") in ("anonymous", "temporary"):
            name = None if inp["queue"] == "anonymous" else _MQ_TEMPORARY
            queue = await channel.declare_queue(name, exclusive=True, auto_delete=True)
            await queue.bind(_MQ_EXCHANGE, routing_key=_MQ_KEY)
        exchange_name, key = _mq_targets(inp, queue.name)
        exchange = channel.default_exchange if not exchange_name else await channel.get_exchange(
            exchange_name, ensure=False)
        headers, body = _mq_message(inp)
        message = aio_pika.Message(body, headers=headers, message_id="parity-message-id",
                                   correlation_id="parity-correlation-id")
        scenario = inp.get("scenario")
        closed_exchange = None
        returning_exchange = None
        if scenario == "returned_message":
            # A mandatory publish to an exchange with no binding (MX22): with on_return_raises=True aio-pika raises
            # the return (aiormq PublishError).
            returning = await connection.channel(on_return_raises=True)
            returning_exchange = await returning.get_exchange(_MQ_UNBOUND, ensure=False)
        if scenario == "closed_channel":
            closed = await connection.channel()
            closed_exchange = await closed.get_exchange(exchange_name, ensure=False)
            await closed.close()
        with contextlib.ExitStack() as stack:
            _mq_send_scopes(stack, state, inp, helper)
            if closed_exchange is not None:
                # A publish on a channel the application closed (MX14): aiormq's ChannelInvalidStateError.
                try:
                    await closed_exchange.publish(message, routing_key=key)
                except Exception:  # noqa: BLE001 - the failure is the telemetry under test
                    return None
                return "closed_channel: the publish on a closed channel succeeded"
            if scenario == "broker_failure":
                try:
                    await channel.default_exchange.publish(message, routing_key=_MQ_REJECT)
                except aio_pika.exceptions.DeliveryError:
                    return None
                return "broker_failure: the publish was not nacked"
            if returning_exchange is not None:
                try:
                    await returning_exchange.publish(message, routing_key=_MQ_KEY, mandatory=True)
                except Exception as exc:  # noqa: BLE001 - the return is the telemetry under test
                    if type(exc).__name__ == "PublishError":
                        return None
                    return f"returned_message: {type(exc).__name__}"
                return "returned_message: the publish was not returned"
            await exchange.publish(message, routing_key=key)
        iterator = queue.iterator()
        try:
            received = await asyncio.wait_for(iterator.__anext__(), _MQ_TIMEOUT_S)
        except (asyncio.TimeoutError, StopAsyncIteration):
            return f"no delivery within {_MQ_TIMEOUT_S:.0f} s"
        state["headers"] = sorted((received.headers or {}).keys())
        settlements: list = []

        def settle(settlement: str, requeue: bool) -> None:
            settlements.append((settlement, requeue))

        failed = None
        consumer = None
        try:
            async with contextlib.AsyncExitStack() as stack:
                if inp.get("process_parent") == "consumer":
                    consumer = trace.get_tracer("parity.app").start_span("parity-consumer")
                    state["consumer"] = consumer
                    stack.enter_context(trace.use_span(consumer, end_on_exit=False))
                await stack.enter_async_context(helper.process(received, **_mq_process_options(state, inp)))
                try:
                    _mq_handler(state, inp, settle)
                finally:
                    for settlement, requeue in settlements:  # awaited inside the span, as the handler's own
                        if settlement == "reject":
                            await received.reject(requeue=requeue)
                        else:
                            await received.nack(requeue=requeue)
        except (Exception, asyncio.CancelledError) as exc:  # noqa: BLE001 - the handler's failure, observed
            failed = exc
        finally:
            if consumer is not None:
                consumer.end()
        if not state.get("settled"):
            if failed is not None:
                await received.nack(requeue=False)
            else:
                await received.ack()
        await iterator.close()
        if failed is not None and not isinstance(failed, (_MqParityError, asyncio.CancelledError)):
            return f"handler: {type(failed).__name__}: {failed}"
        return None
    finally:
        await connection.close()


def _mq_snapshot(state: dict, address: tuple, records: list, reader, console: str) -> dict:  # noqa: ANN001
    spans = list(state["recorder"].spans)
    index = {s.context.span_id: i for i, s in enumerate(spans)}
    named = {}
    for key, span in (("app", state.get("parent")), ("consumer", state.get("consumer"))):
        if span is not None:
            named[span.get_span_context().span_id] = key
    extras = {link.span_id: f"extra:{i}" for i, link in enumerate(state["extra"]) if link.is_valid}

    def ref(span_id, default: str) -> str:  # noqa: ANN001
        if not span_id:
            return default
        if span_id in named:
            return named[span_id]
        if span_id == _MQ_STORED_SPAN:
            return "stored"
        if span_id in index:
            return f"span:{index[span_id]}"
        return extras.get(span_id, "other")

    def attr_map(attributes) -> dict:  # noqa: ANN001
        return {k: list(v) if isinstance(v, tuple) else v for k, v in (attributes or {}).items()}

    def server_field(attrs: dict) -> str:
        if "server.address" not in attrs:
            return "absent"
        return "configured" if (attrs["server.address"], attrs.get("server.port")) == address else "other"

    snap: dict = {"span_names": [s.name for s in spans], "spans": {}}
    dump_spans = []
    for i, s in enumerate(spans):
        attrs = attr_map(s.attributes)
        snap["spans"][str(i)] = {
            "name": s.name, "kind": s.kind.name, "scope": s.instrumentation_scope.name,
            "schema_url": s.instrumentation_scope.schema_url or "", "status": s.status.status_code.name,
            "status_description": s.status.description or "", "server_address": server_field(attrs),
            "attributes": attrs, "event_names": [e.name for e in s.events],
            "links": [ref(link.context.span_id, "other") for link in s.links],
            "parent": ref(s.parent.span_id if s.parent is not None else 0, "root"),
        }
        dump_spans.append({"name": s.name, "attributes": attrs, "status_description": s.status.description or "",
                           "events": [{"name": e.name, "attributes": attr_map(e.attributes)} for e in s.events]})
    out_records, dump_records = {}, []
    for data in records:
        record = getattr(data, "log_record", data)
        attrs = attr_map(record.attributes)
        if attrs.get("messaging.system.name") != "rabbitmq":
            continue
        out_records[str(len(out_records))] = {"severity": record.severity_text, "body": record.body,
                                              "attributes": attrs,
                                              "context": ref(getattr(record, "span_id", 0) or 0, "none")}
        dump_records.append({"body": record.body, "attributes": attrs})
    snap["records"] = out_records
    snap["record_count"] = len(out_records)
    out_metrics, dump_metrics = {}, []
    data = reader.get_metrics_data()
    for rm in (data.resource_metrics if data else ()):
        for sm in rm.scope_metrics:
            if sm.scope.name != _MQ_SCOPE:
                continue
            for m in sm.metrics:
                series = []
                gauge = m.name == "otelhelper.rabbitmq.queue.messages"
                for point in m.data.data_points:
                    attrs = attr_map(point.attributes)
                    if gauge:
                        count = 1
                    else:
                        count = point.count if hasattr(point, "bucket_counts") else point.value
                    entry = {"attributes": attrs, "count": count, "server_address": server_field(attrs),
                             "exemplar": "none"}
                    if getattr(point, "exemplars", None) and point.exemplars[0].span_id:
                        entry["exemplar"] = ref(point.exemplars[0].span_id, "none")
                    if gauge:
                        entry["value"] = point.value
                    key = "\x00".join(sorted(f"{k}={v}" for k, v in attrs.items()))
                    series.append((key, entry))
                    dump_metrics.append(attrs)
                if not series:
                    continue
                series.sort(key=lambda item: item[0])
                out_metrics[m.name] = {"scope": sm.scope.name, "schema_url": sm.scope.schema_url or "",
                                       "unit": m.unit, "count": sum(v["count"] for _, v in series),
                                       "series": {str(i): v for i, (_, v) in enumerate(series)}}
    snap["metrics"] = out_metrics
    if "headers" in state:
        snap["message_headers"] = state["headers"]
    if state.get("baggage") is not None:
        snap["handler_baggage"] = state["baggage"]
    snap["dump"] = json.dumps({"spans": dump_spans, "records": dump_records, "metrics": dump_metrics,
                               "diagnostics": "\n".join(_captured), "console": console}, default=str)
    return snap


def kind_amqp_message(case: dict) -> dict:  # noqa: PLR0911, PLR0915
    from opentelemetry import trace

    for name in ("pika", "aio_pika", "aiormq"):
        logging.getLogger(name).setLevel(logging.ERROR)
    client = os.environ.get("PARITY_AMQP_CLIENT", "pika")
    if client not in ("pika", "aio-pika"):
        return {"adapter_error": f"PARITY_AMQP_CLIENT={client!r}: pika or aio-pika"}
    try:
        import pika  # noqa: F401
        from staffops_otel_helper.ext import rabbitmq as helper
        if client == "aio-pika":
            import aio_pika  # noqa: F401
    except ImportError as exc:
        return {"error": f"amqp_message: {type(exc).__name__}: {exc}"}
    uri = os.environ["PARITY_RABBITMQ_URI"]
    address = _mq_address(uri)
    inp = case.get("input") or {}
    scenario = inp.get("scenario", "")
    # (1) broker objects, with a connection the helper does not instrument.
    try:
        _mq_broker(uri, scenario)
    except Exception as exc:  # noqa: BLE001
        return {"adapter_error": f"rabbitmq broker objects: {type(exc).__name__}: {exc}"}

    # (2) the helper with the case's environment, then the package.
    out_tee, err_tee = _MqTee(sys.stdout), _MqTee(sys.stderr)
    sys.stdout, sys.stderr = out_tee, err_tee
    reader = _add_metric_reader()
    _, snap = _setup(case)
    if "error" in snap:
        _flush_and_shutdown()
        return snap
    if not reader.parity_attached:
        return {"adapter_error": "meter reader: the helper built no SDK MeterProvider (the wrapped __init__ never ran)"}
    recorder = _mq_span_recorder()
    provider = trace.get_tracer_provider()
    if not hasattr(provider, "add_span_processor"):
        return {"adapter_error": "span reader: the installed TracerProvider takes no span processor"}
    provider.add_span_processor(recorder)
    from staffops_otel_helper._otel_logs import import_logs_module
    from staffops_otel_helper.logging_setup import HelperLogHandler

    sdk_logs = import_logs_module("opentelemetry.sdk.logs")
    log_export = import_logs_module("opentelemetry.sdk.logs.export")
    memory = (getattr(log_export, "InMemoryLogRecordExporter", None) or log_export.InMemoryLogExporter)()
    logger_provider = sdk_logs.LoggerProvider()
    logger_provider.add_log_record_processor(log_export.SimpleLogRecordProcessor(memory))
    logging.getLogger("staffops_otel_helper.failure.rabbitmq").addHandler(
        HelperLogHandler(logging.NOTSET, logger_provider, False))
    if not helper.instrument_rabbitmq():
        return {"error": "amqp_message: instrument_rabbitmq() returned False (see the diagnostics)"}

    # (3) the scenario.
    state: dict = {"recorder": recorder, "extra": _mq_extra_links(inp)}
    gauge = None
    try:
        if scenario == "queue_depth":
            queues = [_MQ_DLQ] + ([_MQ_MISSING] if inp.get("missing_queue") else [])
            gauge = helper.register_queue_depth(uri, queues)
            problem = None
        elif client == "aio-pika":
            problem = asyncio.run(_mq_run_aio(state, inp, uri, helper))
        else:
            problem = _mq_run_pika(state, inp, uri, helper)
    except Exception as exc:  # noqa: BLE001 - a call the scenario does not expect to fail
        problem = f"scenario {scenario}: {type(exc).__name__}: {exc}"
    if problem:
        return {"adapter_error": problem}
    deadline = time.monotonic() + _MQ_TIMEOUT_S
    while any(s.context.span_id not in recorder.ended for s in recorder.spans) and time.monotonic() < deadline:
        time.sleep(0.005)

    # (4) the snapshot.
    snap.update(_mq_snapshot(state, address, memory.get_finished_logs(), reader,
                             "".join(out_tee.parts) + "".join(err_tee.parts)))
    if gauge is not None:
        gauge.unregister()
    helper._uninstrument()
    _flush_and_shutdown()
    return snap


KINDS = {
    "resolve": kind_resolve,
    "export": kind_export,
    "sampler": kind_sampler,
    "propagation": kind_propagation,
    "http_server": kind_http_server,
    "grpc_server": kind_grpc_server,
    "logging": kind_logging,
    "metrics_scrape": kind_metrics_scrape,
    "metrics_listener": kind_metrics_listener,
    "fork": kind_fork,
    "scope_filter": kind_scope_filter,
    "mongo_command": kind_mongo_command,
    "kafka_message": kind_kafka_message,
    "amqp_message": kind_amqp_message,
}


def main() -> None:
    with open(sys.argv[1], encoding="utf-8") as fh:
        case = json.load(fh)
    kind = KINDS.get(case["kind"])
    if kind is None:
        snap = {"adapter_error": f"unknown kind {case['kind']!r}"}
    else:
        try:
            snap = kind(case)
        except UnsupportedCodeKey as exc:
            snap = {"adapter_error": f"unsupported code key(s) {exc}"}
    if "adapter_error" not in snap:
        snap["diagnostics"] = "\n".join(_captured)
        snap["helper_log"] = "\n".join(_helper)
    with open(sys.argv[2], "w", encoding="utf-8") as fh:
        json.dump(snap, fh, default=str)
    if _COV is not None:
        _COV.stop()
        _COV.save()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)  # skip SDK atexit shutdown hooks (they would retry dead exporters)


if __name__ == "__main__":
    main()
