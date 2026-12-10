"""Opt-in SQL instrumentation extension: SQLAlchemy and the raw DB-API drivers."""

from __future__ import annotations

import inspect
import logging

from opentelemetry import trace

from staffops_otel_helper._db_status import (  # noqa: F401  (moved to _db_status in A26; names kept for tests and instrumentation)
    _WRAPPED_MARK,
    _drop_error_description,
    _ErrorDescriptionDroppingTracer,
    _ErrorDescriptionDroppingTracerProvider,
    clear_wrapped,
    mark_wrapped,
    warn_foreign,
    wrapped_instrument_kwargs,
)
from staffops_otel_helper._semconv import ensure_semconv_default
from staffops_otel_helper._diag import warn_once_per_process
from staffops_otel_helper._support import missing_dependency_hint as _missing_hint
from staffops_otel_helper._support import warn_if_unsupported

_log = logging.getLogger("staffops_otel_helper.ext.sql")


def _pool_instrument(engine_tracer, meter):
    """The pool instrument contrib's ``EngineTracer`` writes to, under the name contrib itself uses (SV-D5).

    The third parameter names the generation: ``connection_count`` (contrib >=
    0.67b0, ``db.client.connection.count``) or ``connections_usage`` (before,
    ``db.client.connections.usage``). The class adds that generation's
    attributes, so one pool never has two names.
    """
    parameters = inspect.signature(engine_tracer.__init__).parameters
    if "connection_count" in parameters:
        from opentelemetry.semconv._incubating.metrics.db_metrics import create_db_client_connection_count

        return create_db_client_connection_count(meter)
    if "connections_usage" in parameters:
        from opentelemetry.semconv.metrics import MetricInstruments

        return meter.create_up_down_counter(
            name=MetricInstruments.DB_CLIENT_CONNECTIONS_USAGE,
            unit="connections",
            description="The number of connections that are currently in state described by the state attribute.",
        )
    raise TypeError("EngineTracer takes neither connection_count nor connections_usage")


def _attach_engine(engine) -> bool:
    """Trace ``engine`` when SQLAlchemy is already instrumented globally (2026-11-03, M1).

    The global instrumentation wraps ``create_engine``, so an engine created
    before ``setup_telemetry()`` is never traced, and ``instrument(engine=…)`` is
    a no-op once the instrumentor is active. Builds the per-engine
    ``EngineTracer`` exactly as contrib's ``_instrument(engine=…)`` does — same
    constructor ``(tracer, engine, <pool instrument>)`` in 0.63b0
    (``engine.py:208-216``, ``__init__.py:270-278``) and 0.67b1
    (``engine.py:205-213``, ``__init__.py:293-301``), the instrument from
    :func:`_pool_instrument` — with the wrapped tracer.
    An engine contrib already traces (listed in ``EngineTracer._remove_event_listener_params``)
    is left alone, so spans are never doubled. When that structure is not what
    these versions have, nothing is attached: warned, False.
    """
    try:
        from opentelemetry import metrics
        from opentelemetry.instrumentation.sqlalchemy.engine import EngineTracer
        from opentelemetry.instrumentation.sqlalchemy.version import __version__

        params = EngineTracer._remove_event_listener_params
        if not isinstance(params, list):
            raise TypeError("EngineTracer._remove_event_listener_params is not a list")
        if any(ref() is engine for ref, *_ in params):
            return True
        try:  # the schema URL contrib uses; absent: none (span content unchanged)
            from opentelemetry.instrumentation._semconv import (
                _OpenTelemetryStabilitySignalType as _signal,
                _get_schema_url_for_signal_types,
            )
            schema_url = _get_schema_url_for_signal_types([_signal.DATABASE, _signal.HTTP])
        except Exception:  # noqa: BLE001 - private API, optional
            schema_url = None
        # contrib's request, through the providers that re-scope it to StaffOps.OtelHelper.Sql (SV-D11).
        scope = "opentelemetry.instrumentation.sqlalchemy"
        providers = wrapped_instrument_kwargs(sqlalchemy=True)
        tracer = trace.get_tracer(scope, __version__, providers["tracer_provider"], schema_url=schema_url)
        meter = metrics.get_meter(scope, __version__, providers["meter_provider"], schema_url=schema_url)
        EngineTracer(tracer, engine, _pool_instrument(EngineTracer, meter))
        return True
    except Exception as e:  # noqa: BLE001 - a contrib layout this helper does not know
        warn_once_per_process(
            _log, "sql:engine-not-attached",
            "[OtelHelper] instrument_sql(engine): SQLAlchemy is already instrumented globally and this "
            "engine (created before setup_telemetry()) could not be traced (%s); create engines after "
            "setup_telemetry() or call instrument_sql(engine) before it.", type(e).__name__,
        )
        return False


def _instrument_drivers(instrumented: list | None = None) -> bool:
    """The installed raw drivers (:mod:`_dbapi`); True when the helper instruments at least one.

    ``instrumented`` gets the drivers this call turned on. Never raises. Silent
    only when contrib's dbapi package is not installed (an older set of packages).
    """
    try:
        from staffops_otel_helper import _dbapi

        _dbapi.instrument_drivers(instrumented)
        return _dbapi.any_active()
    except Exception as e:  # noqa: BLE001 - SQLAlchemy stays instrumented
        missing = isinstance(e, ModuleNotFoundError) and e.name == "opentelemetry.instrumentation.dbapi"
        if not missing:
            warn_once_per_process(
                _log, f"sql:drivers:{type(e).__name__}",
                "[OtelHelper] the raw database drivers are not instrumented (%s); SQLAlchemy is not affected.",
                type(e).__name__)
        return False


def instrument_sql(engine=None) -> bool:
    """Enable tracing and ``db.client.operation.duration`` for SQLAlchemy and the raw DB-API drivers.

    The drivers are PyMySQL, mysqlclient, psycopg2 and psycopg 3 (sync and
    async), each when it is installed (specs/semconv-v1.45 SV7): one CLIENT
    span and one point per ``execute`` / ``executemany`` / ``callproc`` on
    connections made by ``<driver>.connect()`` after this call. A statement
    SQLAlchemy runs has SQLAlchemy's span only. A driver the application
    instrumented itself is left alone, with a warning.

    Args:
        engine: Optional SQLAlchemy engine instance. If provided, instruments
                only that engine and no driver; otherwise all engines and drivers.

    Returns True when the SQLAlchemy instrumentor is active, or, without
    SQLAlchemy installed, when a driver is instrumented. False (with a warning on the
    ``staffops_otel_helper`` logger) when it refuses the installed SQLAlchemy version —
    contrib 0.63b0-0.66b3 support ``< 2.1.0``, 0.67b0 and newer ``< 2.2.0`` (P18).

    A failed statement's span keeps the ERROR status code without its
    description, which is the database's error text (A25 R1). That text and
    the stack trace go to one ERROR record in the span's context on the
    ``staffops_otel_helper.failure`` logger (ADR-014, A36: OTLP with a logs
    exporter, else the stdout JSON fallback), and a recorded exception event
    (the ``connect`` span) keeps only ``exception.type``. Logs can therefore
    carry the database's error text, which may quote a statement value.

    Already instrumented by ``setup_telemetry()`` (the deprecated ``SQL`` flag,
    same wrapper): True; with ``engine``, that engine is traced too when it was
    created before ``setup_telemetry()`` (``_attach_engine``; False and a warning
    if that cannot be done). Already instrumented by someone else
    without the wrapper: kept as it is and warned once — uninstrumenting would
    remove the event listeners of every engine created so far (contrib
    ``_uninstrument`` → ``EngineTracer.remove_all_event_listeners()``), so those
    engines would silently stop being traced.
    """
    ensure_semconv_default()  # before the instrumentor reads it (design D12)
    try:
        from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
    except ImportError as e:
        if engine is None and isinstance(e, ModuleNotFoundError) and (e.name or "").split(".")[0] == "sqlalchemy" \
                and _instrument_drivers():
            return True  # an application without SQLAlchemy
        hint = _missing_hint(e, "sql", "SQL", library="sqlalchemy",
                            module="opentelemetry.instrumentation.sqlalchemy")
        raise ImportError(hint) from e

    instrumentor = SQLAlchemyInstrumentor()
    if instrumentor.is_instrumented_by_opentelemetry:
        if engine is None:
            _instrument_drivers()
        if not getattr(instrumentor, _WRAPPED_MARK, False):
            warn_foreign(_log, "sql")
            return True
        return _attach_engine(engine) if engine else True
    clear_wrapped(instrumentor)  # a mark left by an earlier, since uninstrumented, helper call
    kwargs = wrapped_instrument_kwargs(sqlalchemy=True)
    if engine:
        instrumentor.instrument(engine=engine, **kwargs)
    else:
        instrumentor.instrument(**kwargs)
        _instrument_drivers()
    if instrumentor.is_instrumented_by_opentelemetry:
        mark_wrapped(instrumentor)
    warn_if_unsupported(instrumentor)
    return bool(instrumentor.is_instrumented_by_opentelemetry)
