"""Auto-instrumentation setup for common Python frameworks.

Health-check exclusion (R7, design D5): HTTP server spans are dropped by the
helper's sampler (``tracing.HealthCheckSampler``), never through FastAPI's
``excluded_urls``, which would drop the request from the HTTP server metrics
too. ``OTEL_PYTHON_FASTAPI_EXCLUDED_URLS`` / ``OTEL_PYTHON_EXCLUDED_URLS`` set by
the user keep their upstream meaning (span and metric dropped). gRPC servers use
the instrumentation's native filter: it emits no RPC metrics, so nothing is lost.
Client calls to health paths / health RPCs are not traced either (A5/A7 rulings:
exact path match; upstream ``excluded_urls`` drops the client metric too).
"""

import importlib
import logging
import os
import re
from contextlib import contextmanager

from staffops_otel_helper import _db_status, _grpc_status, _http_peer, _system_metrics
from staffops_otel_helper._diag import warn_once_per_process
from staffops_otel_helper._support import warn_if_unsupported
from staffops_otel_helper.config import ENV_EXTRA_INSTRUMENTATION, TelemetryOptions
from staffops_otel_helper.tracing import DEFAULT_HEALTH_PATHS, normalize_health_path

_GRPC = frozenset(["GrpcInstrumentorServer", "GrpcAioInstrumentorServer",
                   "GrpcInstrumentorClient", "GrpcAioInstrumentorClient"])
_ENV_GRPC_EXCLUDED_SERVICES = "OTEL_PYTHON_GRPC_EXCLUDED_SERVICES"
_ENV_EXCLUDED_URLS = "OTEL_PYTHON_EXCLUDED_URLS"
_ENV_HTTPX_EXCLUDED_URLS = "OTEL_PYTHON_HTTPX_EXCLUDED_URLS"
_ENV_REQUESTS_EXCLUDED_URLS = "OTEL_PYTHON_REQUESTS_EXCLUDED_URLS"
#: contrib ASGI's INTERNAL per-message spans (`<route> http receive` / `<route> http send`), left
#: out unless TelemetryOptions.asgi_event_spans (contract design D16, amendment of 2026-12-01, A59).
ASGI_EVENT_SPANS = ("receive", "send")
# The asgi_event_spans value of the last configure_instrumentations() that instrumented FastAPI,
# for instrument_fastapi().
_asgi_event_spans = [False]
_log = logging.getLogger("staffops_otel_helper.instrumentation")
# Explicit replacement per OTEL_HELPER_EXTRA_INSTRUMENTATION flag (deprecated, R8/D8).
_EXT_ENTRY_POINTS = {"SQL": "staffops_otel_helper.ext.sql.instrument_sql()",
                     "REDIS": "staffops_otel_helper.ext.redis.instrument_redis()",
                     "AWS": "staffops_otel_helper.ext.aws.instrument_aws()"}

# (module, class, helper EXTRA_INSTRUMENTATION flag or None = always on)
# DB instrumentors bound to the _db_status wrapper -> (ext kind, its logger) (A25, A26).
_DB_EXT = {
    "SQLAlchemyInstrumentor": ("sql", logging.getLogger("staffops_otel_helper.ext.sql")),
    "RedisInstrumentor": ("redis", logging.getLogger("staffops_otel_helper.ext.redis")),
    "BotocoreInstrumentor": ("aws", logging.getLogger("staffops_otel_helper.ext.aws")),
}

_INSTRUMENTORS = (
    ("opentelemetry.instrumentation.fastapi", "FastAPIInstrumentor", None),
    ("opentelemetry.instrumentation.httpx", "HTTPXClientInstrumentor", None),
    ("opentelemetry.instrumentation.requests", "RequestsInstrumentor", None),
    ("opentelemetry.instrumentation.sqlalchemy", "SQLAlchemyInstrumentor", "SQL"),
    ("opentelemetry.instrumentation.redis", "RedisInstrumentor", "REDIS"),
    ("opentelemetry.instrumentation.botocore", "BotocoreInstrumentor", "AWS"),
    # gRPC client + server: grpc.aio and the sync grpc.server()/channels (P13)
    ("opentelemetry.instrumentation.grpc", "GrpcAioInstrumentorClient", None),
    ("opentelemetry.instrumentation.grpc", "GrpcAioInstrumentorServer", None),
    ("opentelemetry.instrumentation.grpc", "GrpcInstrumentorClient", None),
    ("opentelemetry.instrumentation.grpc", "GrpcInstrumentorServer", None),
    # System/runtime metrics (CPU, memory, GC, network)
    ("opentelemetry.instrumentation.system_metrics", "SystemMetricsInstrumentor", None),
)


@contextmanager
def _env_hidden_or_set(values: dict):
    """Temporarily set (str) or hide (None) env vars around an upstream constructor/instrument().

    Restored on exit: the helper never leaves the environment changed.
    """
    saved = {k: os.environ.get(k) for k in values}
    try:
        for k, v in values.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _user_grpc_excluded_services() -> list[str]:
    """``OTEL_PYTHON_GRPC_EXCLUDED_SERVICES`` parsed as upstream does (comma list, trimmed)."""
    return [s.strip() for s in os.environ.get(_ENV_GRPC_EXCLUDED_SERVICES, "").split(",") if s.strip()]


def _grpc_filter():
    """Trace unless the call is a health RPC or a service the user excluded.

    Upstream ORs any ``filter_`` with its own ``OTEL_PYTHON_GRPC_EXCLUDED_SERVICES``
    filter (trace when either says trace), which would re-enable the user's
    excluded services; so the helper folds the variable into one filter and
    hides it from the instrumentors while they are built.
    """
    from opentelemetry.instrumentation.grpc import filters

    excluded = [filters.health_check()] + [filters.service_name(s) for s in _user_grpc_excluded_services()]
    return filters.negate(filters.any_of(*excluded))


def _system_metrics_foreign(cls) -> bool:
    """Whether other code already instrumented ``SystemMetricsInstrumentor`` (SV-D13, SM16).

    The instrumentor is a singleton and ``cls()`` runs ``__init__`` again on the running
    instance, which would reset that code's ``config`` and ``labels``: so it is not built
    again, and its metrics keep upstream's names and keys (warned once per process).
    """
    existing = getattr(cls, "_instance", None)
    if existing is None or not existing.is_instrumented_by_opentelemetry:
        return False
    warn_once_per_process(
        _log, "system-metrics:foreign",
        "[OtelHelper] SystemMetricsInstrumentor was instrumented before setup_telemetry() by other code: "
        "its metrics keep upstream's names, units and attribute keys, not the semantic conventions v1.45 "
        "ones the helper writes. Let setup_telemetry() instrument it instead.")
    return True


def health_url_pattern(paths) -> str:
    """One anchored regex matching full URLs whose path is a health path (D5 normalization).

    Exact path, case-insensitive, trailing slashes, query and fragment ignored;
    no commas (upstream splits ``excluded_urls`` on them). Empty -> "".
    """
    normalized = sorted({normalize_health_path(p) for p in paths})
    if not normalized:
        return ""
    alternatives = "|".join(re.escape(p.rstrip("/")) for p in normalized)
    return rf"^[A-Za-z][A-Za-z0-9+.-]*://[^/?#]*(?i:{alternatives})/*(?:[?#].*)?$"


def _client_excluded_urls(library_var: str, health: str) -> str:
    """The user's upstream value (library var, else the generic one) plus the health pattern."""
    user = os.environ.get(library_var, os.environ.get(_ENV_EXCLUDED_URLS, ""))
    return ",".join(x for x in (user, health) if x)


def configure_instrumentations(options: TelemetryOptions, instrumented: list | None = None) -> list:
    """Auto-instrument available frameworks based on options.

    Appends every instrumentor this call turned on to ``instrumented`` as it goes
    (so a failure midway still reports what to undo) and returns the list;
    instrumentors already active before the call are left alone.
    """
    instrumented = [] if instrumented is None else instrumented
    paths = DEFAULT_HEALTH_PATHS if options.health_paths is None else options.health_paths
    health = health_url_pattern(paths)

    implicit: list[str] = []
    drivers = options.has_instrumentation("SQL")
    for module_name, class_name, flag in _INSTRUMENTORS:
        if flag is not None and not options.has_instrumentation(flag):
            continue
        try:
            module = importlib.import_module(module_name)
            cls = getattr(module, class_name)
            env: dict = {}
            kwargs: dict = {}
            ctor: dict = {}
            if class_name == "SystemMetricsInstrumentor":
                if _system_metrics_foreign(cls):
                    continue
                # v1.45 names, units and keys; no process.runtime.* (specs/semconv-v1.45 SV-D13, SM16).
                ctor = {"config": _system_metrics.helper_config(module)}
                kwargs = {"meter_provider": _system_metrics.RenamingMeterProvider()}
            elif class_name in _GRPC:
                env = {_ENV_GRPC_EXCLUDED_SERVICES: None}
                # The semconv v1.45 keys (SM4) and error.type on failed spans (D16, A46).
                kwargs = _grpc_status.grpc_instrument_kwargs()
            elif class_name == "FastAPIInstrumentor":
                kwargs = _fastapi_kwargs(options.asgi_event_spans)
            elif class_name == "HTTPXClientInstrumentor":  # reads env only, no excluded_urls kwarg
                env = {_ENV_HTTPX_EXCLUDED_URLS: _client_excluded_urls(_ENV_HTTPX_EXCLUDED_URLS, health)}
                kwargs = _http_peer.instrument_kwargs()  # network.peer.* for IP literals only (SV-D13)
            elif class_name == "RequestsInstrumentor":
                kwargs = {"excluded_urls": _client_excluded_urls(_ENV_REQUESTS_EXCLUDED_URLS, health),
                          **_http_peer.instrument_kwargs()}
            elif class_name == "SQLAlchemyInstrumentor":
                # The same wrapped tracer as ext.sql.instrument_sql() (A25 R1): ERROR keeps its code, no description.
                from staffops_otel_helper.ext import sql as _sql_ext

                kwargs = _sql_ext.wrapped_instrument_kwargs(sqlalchemy=True)
            elif class_name == "RedisInstrumentor":
                # The same wrapped tracer as ext.redis.instrument_redis() (A26): ERROR keeps its code, no description.
                kwargs = _db_status.wrapped_instrument_kwargs(redis=True)
            elif class_name == "BotocoreInstrumentor":
                # The same wrapped tracer as ext.aws.instrument_aws() (A27): ERROR keeps its code, no description.
                from staffops_otel_helper._aws_status import aws_instrument_kwargs

                kwargs = aws_instrument_kwargs()
            grpc_filter = _grpc_filter() if class_name in _GRPC else None
            with _env_hidden_or_set(env):
                instrumentor = cls(filter_=grpc_filter) if class_name in _GRPC else cls(**ctor)
                if instrumentor.is_instrumented_by_opentelemetry:
                    # Instrumented by other code without the status wrapper: kept, warned once (A26).
                    if class_name in _DB_EXT and not _db_status.is_wrapped(instrumentor):
                        kind, log = _DB_EXT[class_name]
                        _db_status.warn_foreign(log, kind)
                    elif class_name == "SQLAlchemyInstrumentor":
                        drivers = False  # instrument_sql() ran: it did the drivers, or was given one engine
                    continue
                if class_name in _DB_EXT:
                    _db_status.clear_wrapped(instrumentor)
                if class_name == "GrpcInstrumentorClient":  # contrib ignores tracer_provider for sync channels
                    _grpc_status.unbind_sync_client(instrumentor)
                    _grpc_status.bind_sync_client(instrumentor, kwargs["tracer_provider"])
                try:
                    instrumentor.instrument(**kwargs)
                except BaseException:
                    _grpc_status.unbind_sync_client(instrumentor)  # A46: nothing of ours left behind
                    raise
        except ImportError:
            continue
        # instrument() is a no-op when the library is missing (skipped silently) or
        # installed in a version the instrumentor refuses (warned, P18).
        if instrumentor.is_instrumented_by_opentelemetry:
            if class_name == "FastAPIInstrumentor":
                # Only when this call instrumented FastAPI: instrument_fastapi() then follows what
                # the patched class actually got (an already-instrumented FastAPI is left as it is).
                _asgi_event_spans[0] = options.asgi_event_spans
            if class_name == "SQLAlchemyInstrumentor":
                _sql_ext.mark_wrapped(instrumentor)
            elif class_name in ("RedisInstrumentor", "BotocoreInstrumentor"):
                _db_status.mark_wrapped(instrumentor)
            instrumented.append(instrumentor)
            if flag is not None:
                implicit.append(flag)
        else:
            _grpc_status.unbind_sync_client(instrumentor)  # refused (A46): contrib's own wrapper_fn again
            warn_if_unsupported(instrumentor)
    if drivers:  # the raw DB-API drivers of the SQL flag (specs/semconv-v1.45 SV7)
        from staffops_otel_helper.ext.sql import _instrument_drivers

        before = len(instrumented)
        _instrument_drivers(instrumented)
        if len(instrumented) > before and "SQL" not in implicit:
            implicit.append("SQL")
    _warn_implicit_extras(implicit)
    return instrumented


def _warn_implicit_extras(flags: list[str]) -> None:
    """Extension instrumentors turned on by the deprecated flag mechanism without the env var.

    That is the ``extra_instrumentation`` default (``SQL``: SQLAlchemy is instrumented
    globally just because it is installed), a code value, or debug mode. When the
    env var is set its own deprecation warning already covers this (config.py).
    The explicit ``staffops_otel_helper.ext`` call, made before ``setup_telemetry()``, is the
    one mechanism from 0.3 and leaves nothing for this path to turn on.
    """
    if not flags or os.getenv(ENV_EXTRA_INSTRUMENTATION) is not None:
        return
    warn_once_per_process(
        _log, "extra-instrumentation:implicit",
        "[OtelHelper] %s instrumented implicitly through the deprecated %s mechanism (default "
        "'SQL', or debug mode); the implicit instrumentation is removed in 1.0. Call %s before "
        "setup_telemetry() instead.",
        ", ".join(flags), ENV_EXTRA_INSTRUMENTATION, ", ".join(_EXT_ENTRY_POINTS[f] for f in flags),
    )


def _fastapi_kwargs(asgi_event_spans: bool) -> dict:
    """FastAPI ``instrument()`` / ``instrument_app()`` kwargs: no ASGI message spans unless asked (A59).

    contrib ASGI starts one INTERNAL span per ``receive()`` and per ``send()``
    message (``<route> http receive``, ``<route> http send``: two or more per
    request); no other language's helper emits them. ``exclude_spans`` exists
    in contrib fastapi and asgi 0.63b0 to 0.67b1 (the whole supported range).
    """
    return {} if asgi_event_spans else {"exclude_spans": list(ASGI_EVENT_SPANS)}


def instrument_fastapi(app, asgi_event_spans: bool | None = None):
    """Instrument a FastAPI app created from a class imported before ``setup_telemetry()`` (P11).

    ``setup_telemetry()`` patches the ``fastapi.FastAPI`` class, which only
    affects apps built from the patched class. With ``from fastapi import FastAPI``
    executed before setup (a common import order), call this on the app instead.
    Idempotent: an app already instrumented (either way) is left alone. Health
    paths are excluded from traces only, as for auto-instrumented apps.

    ``asgi_event_spans``: keep contrib ASGI's INTERNAL ``http receive`` /
    ``http send`` spans (task A59); ``None`` (the default) takes
    ``TelemetryOptions.asgi_event_spans`` of the last ``setup_telemetry()``,
    else ``False`` (left out).

    Returns the app.
    """
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    if asgi_event_spans is not None and not isinstance(asgi_event_spans, bool):
        raise TypeError(f"asgi_event_spans must be a bool or None, got {type(asgi_event_spans).__name__}")
    if getattr(app, "_is_instrumented_by_opentelemetry", False):
        return app
    keep = _asgi_event_spans[0] if asgi_event_spans is None else asgi_event_spans
    FastAPIInstrumentor.instrument_app(app, **_fastapi_kwargs(keep))
    return app


def uninstrument(instrumented: list) -> list[str]:
    """Undo configure_instrumentations() in reverse order; returns the errors."""
    errors = []
    for instrumentor in reversed(instrumented):
        try:
            instrumentor.uninstrument()
            _db_status.clear_wrapped(instrumentor)  # A26: a later instrumentation is not ours
        except Exception as e:  # noqa: BLE001 - reported by the caller
            errors.append(f"{type(instrumentor).__name__}: {e}")
        finally:
            _grpc_status.unbind_sync_client(instrumentor)  # A46: contrib's own wrapper_fn again
    instrumented.clear()
    return errors
