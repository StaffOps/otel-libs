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


# ── mongo_command (design MG-D8 of specs/mongodb-instrumentation, task MT3, 2026-12-10) ──
# Placeholder until MT5 adds the [mongo] extra and replaces it with the scenario runner and readers of
# parity/README.md ("mongo_command"). Until then a setup error naming the task, so every case is a behavior mismatch
# (strict xfail:MT5) and never an adapter error. The runner only spawns it with PARITY_MONGO_URI set.
def kind_mongo_command(case: dict) -> dict:  # noqa: ARG001 - the scenario is not run yet
    return {"error": "mongo_command: staffops_otel_helper has no MongoDB instrumentation yet "
                     "(task MT5 of specs/mongodb-instrumentation)"}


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
