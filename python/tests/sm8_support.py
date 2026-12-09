"""Databases, drivers and captured telemetry of the raw DB-API driver tests (test_sm8_*.py).

``SQL_TEST_POSTGRES`` / ``SQL_TEST_MYSQL`` are the URLs of the testing compose file (throwaway
credentials). Without them the tests skip; ``SQL_TEST_REQUIRE=1`` (compose, CI) makes that a failure.
"""

from __future__ import annotations

import importlib
import logging
import os
from urllib.parse import urlsplit

import pytest
import sqlalchemy.ext.asyncio  # noqa: F401 - imported while instrumented it would keep that test's create_engine wrapper
from opentelemetry import metrics, trace
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.sampling import ALWAYS_OFF, ALWAYS_ON, ParentBased

DURATION = "db.client.operation.duration"
PASSWORD = "otel-test-only"


def module(name: str):
    if os.environ.get("SQL_TEST_REQUIRE") == "1":
        return importlib.import_module(name)
    return pytest.importorskip(name)


def database(kind: str) -> dict:
    url = os.environ.get(f"SQL_TEST_{kind.upper()}")
    if not url:
        if os.environ.get("SQL_TEST_REQUIRE") == "1":
            pytest.fail(f"SQL_TEST_{kind.upper()} is not set")
        pytest.skip(f"SQL_TEST_{kind.upper()} is not set")
    u = urlsplit(url)
    return {"host": u.hostname, "port": u.port, "user": u.username, "password": u.password, "database": u.path[1:]}


def sqlalchemy_url(scheme: str) -> str:
    db = database("mysql" if scheme.startswith("mysql") else "postgres")
    return f"{scheme}://{db['user']}:{db['password']}@{db['host']}:{db['port']}/{db['database']}"


class Driver:
    """One driver: how to connect, its system, its SQLAlchemy dialect and instrumentor."""

    def __init__(self, name, kind, system, scheme, instrumentation, instrumentor):
        self.name, self.kind, self.system, self.scheme = name, kind, system, scheme
        self.instrumentation, self.instrumentor_name = instrumentation, instrumentor

    def __repr__(self):
        return self.name

    @property
    def module(self):
        return module(self.name)

    @property
    def instrumentor(self):
        return getattr(module(self.instrumentation), self.instrumentor_name)()

    def arguments(self) -> dict:
        db = database(self.kind)
        if self.kind == "postgres":
            db["dbname"] = db.pop("database")
        return db

    def connect(self, **extra):
        connection = self.module.connect(**{**self.arguments(), **extra})
        if self.kind == "postgres":
            connection.autocommit = True
        else:
            connection.autocommit(True)
        return connection

    @property
    def duplicate(self) -> tuple[str, str]:
        """A statement that fails with a value in the server's text, and its code."""
        if self.kind == "postgres":
            return "SELECT CAST(%s AS integer)", "22P02"
        return "SELECT * FROM no_such_table_sm8 WHERE v = %s", "1146"


CONTRIB = "opentelemetry.instrumentation."
DRIVERS = [
    Driver("pymysql", "mysql", "mysql", "mysql+pymysql", CONTRIB + "pymysql", "PyMySQLInstrumentor"),
    Driver("MySQLdb", "mysql", "mysql", "mysql+mysqldb", CONTRIB + "mysqlclient", "MySQLClientInstrumentor"),
    Driver("psycopg2", "postgres", "postgresql", "postgresql+psycopg2", CONTRIB + "psycopg2", "Psycopg2Instrumentor"),
    Driver("psycopg", "postgres", "postgresql", "postgresql+psycopg", CONTRIB + "psycopg", "PsycopgInstrumentor"),
]
every_driver = pytest.mark.parametrize("driver", DRIVERS, ids=repr)


class _Records(logging.Handler):
    def __init__(self):
        super().__init__(logging.NOTSET)
        self.items = []

    def emit(self, record):
        self.items.append((record, trace.get_current_span().get_span_context()))


class Telemetry:
    def __init__(self, sampler=ALWAYS_ON):
        self.exporter, self.reader = InMemorySpanExporter(), InMemoryMetricReader()
        provider = TracerProvider(sampler=sampler)
        provider.add_span_processor(SimpleSpanProcessor(self.exporter))
        trace.set_tracer_provider(provider)
        metrics.set_meter_provider(MeterProvider(metric_readers=[self.reader]))
        self.failures = _Records()
        logging.getLogger("staffops_otel_helper.failure").addHandler(self.failures)

    def close(self):
        logging.getLogger("staffops_otel_helper.failure").removeHandler(self.failures)

    def spans(self):
        """The finished spans since the last call, as immutable copies."""
        out = list(self.exporter.get_finished_spans())
        self.exporter.clear()
        return out

    def records(self):
        out, self.failures.items = self.failures.items, []
        return out

    def points(self, name=DURATION):
        """``(attributes, count, scope)`` of every point of ``name`` so far (cumulative)."""
        data = self.reader.get_metrics_data()
        return [(dict(p.attributes), p.count, sm.scope.name)
                for rm in (data.resource_metrics if data else []) for sm in rm.scope_metrics
                for m in sm.metrics if m.name == name for p in m.data.data_points]

    def count(self) -> int:
        return sum(c for _, c, _ in self.points())


def every_value(span) -> str:
    """Everything a span exports, as one text."""
    return repr((span.name, span.status.description, dict(span.attributes),
                 [(e.name, dict(e.attributes)) for e in span.events]))


def restore_drivers() -> None:
    from staffops_otel_helper import _dbapi

    for driver in _dbapi.DRIVERS:
        driver.uninstrument()


@pytest.fixture
def requested_scopes(monkeypatch):
    """Spans named ``"<helper scope>|<name contrib asked for>"``, so a test can tell SQLAlchemy's spans from a
    raw driver's: since SM14 both are ``StaffOps.OtelHelper.Sql`` (specs/semconv-v1.45 SV-D11)."""
    from staffops_otel_helper import _scope

    original = _scope.get_tracer

    def tagging(provider, scope, *args, **kwargs):
        requested = args[0] if args else kwargs.get("instrumenting_module_name", "")
        return original(provider, f"{scope}|{requested}", *args, **kwargs)

    monkeypatch.setattr(_scope, "get_tracer", tagging)


def instrumentation_of(span) -> str:
    """The last part of the name the contrib instrumentation asked for (with :func:`requested_scopes`)."""
    helper, _, requested = span.instrumentation_scope.name.partition("|")
    assert helper == "StaffOps.OtelHelper.Sql", span.instrumentation_scope.name
    return requested.rpartition(".")[2]


@pytest.fixture
def clean(monkeypatch):
    """Process-wide state of the SQL instrumentation, restored afterwards."""
    from staffops_otel_helper import _sql_metrics
    from opentelemetry.instrumentation._semconv import _OpenTelemetrySemanticConventionStability as stability

    monkeypatch.setattr(_sql_metrics, "_legacy", [None])
    monkeypatch.setattr(_sql_metrics, "_instrument", [(None, None)])
    monkeypatch.setattr(stability, "_initialized", False)
    yield
    restore_drivers()
    from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

    from staffops_otel_helper._db_status import clear_wrapped
    if SQLAlchemyInstrumentor().is_instrumented_by_opentelemetry:
        SQLAlchemyInstrumentor().uninstrument()
    clear_wrapped(SQLAlchemyInstrumentor())


@pytest.fixture
def start(clean):
    """``start(sampled=True)``: providers, then ``instrument_sql()``."""
    started = []

    def run(sampled=True, instrument=True):
        telemetry = Telemetry(ParentBased(ALWAYS_ON) if sampled else ALWAYS_OFF)
        started.append(telemetry)
        if instrument:
            from staffops_otel_helper.ext.sql import instrument_sql

            assert instrument_sql() is True
        return telemetry

    yield run
    for telemetry in started:
        telemetry.close()

