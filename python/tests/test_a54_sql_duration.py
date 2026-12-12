"""A54 (2026-12-01): ``db.client.operation.duration`` for SQLAlchemy statements.

Contract design D16, amendment of 2026-12-01 (task A54): the ``[sql]`` extra
records the semconv v1.45 operation duration (seconds, the semconv buckets)
for every statement of a helper-wrapped contrib span, sampled or not, with
connection attributes only (no ``db.operation.name``, no text-derived value)
and the span's ``error.type`` / ``db.response.status_code`` rule on failure.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from types import SimpleNamespace

import pytest

from staffops_otel_helper import _db_status, _scope, _sql_metrics

_PRELUDE = """
import os
if os.environ.get("PARITY_COVERAGE_DATA"):
    import coverage
    _cov = coverage.Coverage(data_file=os.environ["PARITY_COVERAGE_DATA"], data_suffix=True,
                             source=["staffops_otel_helper"], config_file=False)
    _cov.start()
    import atexit
    atexit.register(lambda: (_cov.stop(), _cov.save()))
"""


# ── connection attributes (no database needed) ──────────────────────────────


def _conn(dialect: str, host=None, port=None, database=None, info=None):
    url = SimpleNamespace(host=host, port=port, database=database)
    conn = SimpleNamespace(dialect=SimpleNamespace(name=dialect), engine=SimpleNamespace(url=url))
    cursor = SimpleNamespace(connection=SimpleNamespace(info=info)) if info is not None else SimpleNamespace()
    return conn, cursor


@pytest.fixture(autouse=True)
def fresh_caches(monkeypatch):
    """The semconv mode is read once per process and attributes are cached per engine: reset both."""
    monkeypatch.setattr(_sql_metrics, "_legacy", [None])
    monkeypatch.setattr(_sql_metrics, "_by_engine", __import__("weakref").WeakKeyDictionary())


@pytest.fixture
def dup_mode(monkeypatch):
    monkeypatch.delenv("OTEL_SEMCONV_STABILITY_OPT_IN", raising=False)


def test_postgres_url_attributes_dup_mode(dup_mode):
    conn, cursor = _conn("postgresql", "demo-postgres", 5432, "demo_python")
    assert _sql_metrics.connection_attributes(conn, cursor) == {
        "db.system.name": "postgresql", "db.system": "postgresql", "db.namespace": "demo_python",
        "db.name": "demo_python", "server.address": "demo-postgres", "server.port": 5432}


def test_stable_database_mode_drops_the_legacy_keys(monkeypatch):
    monkeypatch.setenv("OTEL_SEMCONV_STABILITY_OPT_IN", "http,database")
    conn, cursor = _conn("postgresql", "db", 6543, "orders")
    assert _sql_metrics.connection_attributes(conn, cursor) == {
        "db.system.name": "postgresql", "db.namespace": "orders", "server.address": "db", "server.port": 6543}


def test_semconv_system_name_and_contrib_legacy_vendor(dup_mode):
    conn, cursor = _conn("mssql", "sql", None, "sales")
    attrs = _sql_metrics.connection_attributes(conn, cursor)
    assert attrs["db.system.name"] == "microsoft.sql_server" and attrs["db.system"] == "mssql"
    assert "server.port" not in attrs
    assert [_sql_metrics.vendor(n) for n in ("sqlite", "postgresql", "psycopg2", "mysql", "", None)] == [
        "sqlite", "postgresql", "postgresql", "mysql", "db", "db"]


def test_sqlite_has_no_namespace_and_no_server(dup_mode):
    conn, cursor = _conn("sqlite", None, None, "/data/app.db")
    assert _sql_metrics.connection_attributes(conn, cursor) == {"db.system.name": "sqlite", "db.system": "sqlite"}


def test_postgres_without_url_host_reads_the_driver_info(dup_mode):
    tcp = SimpleNamespace(host="10.0.0.5", port="5433", dbname="from_info")
    conn, cursor = _conn("postgresql", None, None, "from_url", info=tcp)
    attrs = _sql_metrics.connection_attributes(conn, cursor)
    assert (attrs["db.namespace"], attrs["server.address"], attrs["server.port"]) == ("from_info", "10.0.0.5", 5433)
    socket = SimpleNamespace(host="/var/run/postgresql", port=5432, dbname="")
    conn, cursor = _conn("postgresql", None, None, "from_url", info=socket)
    attrs = _sql_metrics.connection_attributes(conn, cursor)
    assert attrs["server.address"] == "/var/run/postgresql/.s.PGSQL.5432" and "server.port" not in attrs
    assert attrs["db.namespace"] == "from_url", "an empty dbname keeps the URL's"
    no_port = SimpleNamespace(host="/tmp", port=None, dbname="x")
    attrs = _sql_metrics.connection_attributes(*_conn("postgresql", info=no_port))
    assert "server.address" not in attrs and attrs["db.namespace"] == "x"
    attrs = _sql_metrics.connection_attributes(*_conn("postgresql", database="only_url"))
    assert attrs == {"db.system.name": "postgresql", "db.system": "postgresql", "db.namespace": "only_url",
                     "db.name": "only_url"}


def test_unparseable_port_is_left_out(dup_mode):
    attrs = _sql_metrics.connection_attributes(*_conn("mysql", "h", "not-a-port", "d"))
    assert attrs["server.address"] == "h" and "server.port" not in attrs


def test_missing_engine_and_dialect(dup_mode):
    assert _sql_metrics.connection_attributes(SimpleNamespace(), SimpleNamespace()) == {
        "db.system.name": "db", "db.system": "db"}


# ── recording rules (fake SQLAlchemy objects, captured measurements) ────────


class _Recorder:
    def __init__(self) -> None:
        self.points: list = []

    def record(self, amount, attributes=None, context=None):
        self.points.append((amount, dict(attributes or {}), context))


@pytest.fixture
def recorder(monkeypatch, dup_mode):
    rec = _Recorder()
    monkeypatch.setattr(_sql_metrics, "_histogram", lambda: rec)
    return rec


def _wrapped_span():
    from opentelemetry.sdk.trace import TracerProvider

    return _db_status._drop_error_description(TracerProvider().get_tracer("a54").start_span("q"))


class _PgError(Exception):
    pgcode = "23505"


def test_success_and_failure_rules(recorder):
    conn, cursor = _conn("postgresql", "pg", 5432, "orders")
    ok = SimpleNamespace(_otel_span=_wrapped_span())
    _sql_metrics.before_cursor_execute(conn, cursor, "SELECT 1", None, ok, False)
    _sql_metrics.after_cursor_execute(conn, cursor, "SELECT 1", None, ok, False)
    _sql_metrics.after_cursor_execute(conn, cursor, "SELECT 1", None, ok, False)  # once per execution
    failed = SimpleNamespace(_otel_span=_wrapped_span())
    _sql_metrics.before_cursor_execute(conn, cursor, "INSERT", None, failed, False)
    exc = _PgError("duplicate key value 'secret'")
    _sql_metrics.handle_error(SimpleNamespace(execution_context=failed, connection=conn, cursor=cursor,
                                              original_exception=exc),
                              _db_status.sql_error_code(exc, "postgresql"))
    other = SimpleNamespace(_otel_span=_wrapped_span())
    _sql_metrics.before_cursor_execute(conn, cursor, "INSERT", None, other, False)
    _sql_metrics.handle_error(SimpleNamespace(execution_context=other, connection=conn, cursor=cursor,
                                              original_exception=RuntimeError("x")), None)
    assert len(recorder.points) == 3
    (d1, a1, ctx), (_, a2, _), (_, a3, _) = recorder.points
    assert d1 >= 0 and "error.type" not in a1 and "db.response.status_code" not in a1
    assert a2["error.type"] == "23505" and a2["db.response.status_code"] == "23505"
    assert a3["error.type"] == "_OTHER" and "db.response.status_code" not in a3
    for attrs in (a1, a2, a3):
        assert not any("secret" in str(v) for v in attrs.values())
        assert "db.operation.name" not in attrs and "db.query.summary" not in attrs
    from opentelemetry import trace
    assert trace.get_current_span(ctx) is ok._otel_span, "measured in the statement span's context"


def test_one_point_per_span_on_a_reused_context(recorder):
    """insertmanyvalues reuses one execution context per page; contrib starts one span per page."""
    conn, cursor = _conn("sqlite")
    ctx = SimpleNamespace()
    for _ in range(3):  # page n: contrib's new span, then the cursor events
        ctx._otel_span = _wrapped_span()
        _sql_metrics.before_cursor_execute(conn, cursor, "INSERT", None, ctx, True)
        _sql_metrics.after_cursor_execute(conn, cursor, "INSERT", None, ctx, True)
    ctx._otel_span = _wrapped_span()
    _sql_metrics.before_cursor_execute(conn, cursor, "INSERT", None, ctx, True)
    _sql_metrics.handle_error(SimpleNamespace(execution_context=ctx, connection=conn, cursor=cursor), None)
    _sql_metrics.handle_error(SimpleNamespace(execution_context=ctx, connection=conn, cursor=cursor), None)
    assert [("error.type" in a) for _, a, _ in recorder.points] == [False, False, False, True]


def test_attributes_cached_per_engine_and_mode_read_once(recorder, monkeypatch):
    class Engine:  # weak-referenceable, like SQLAlchemy's
        url = SimpleNamespace(host="pg", port=5432, database="orders")

    engine = Engine()
    conn = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"), engine=engine)
    calls = []
    real = _sql_metrics.connection_attributes
    monkeypatch.setattr(_sql_metrics, "connection_attributes", lambda c, k: calls.append(1) or real(c, k))
    for _ in range(3):
        ctx = SimpleNamespace(_otel_span=_wrapped_span())
        _sql_metrics.before_cursor_execute(conn, None, "S", None, ctx, False)
        _sql_metrics.handle_error(SimpleNamespace(execution_context=ctx, connection=conn, cursor=None), "23505")
    assert len(calls) == 1 and len(recorder.points) == 3
    assert all(a["error.type"] == "23505" for _, a, _ in recorder.points)
    assert "error.type" not in _sql_metrics._by_engine[engine], "the cache holds connection keys only"
    monkeypatch.setenv("OTEL_SEMCONV_STABILITY_OPT_IN", "database")
    assert _sql_metrics._legacy_keys() is True, "read once per process"
    # PostgreSQL through the driver info (no URL host) is not cached: the info is read each time.
    info_engine = Engine()
    info_engine.url = SimpleNamespace(host=None, port=None, database=None)
    info_conn = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"), engine=info_engine)
    _sql_metrics._cached_attributes(info_conn, None)
    assert info_engine not in _sql_metrics._by_engine


def test_handle_error_listener_reads_the_code_once(monkeypatch, recorder):
    calls = []
    real = _db_status.sql_error_code
    monkeypatch.setattr(_db_status, "sql_error_code", lambda e, s: calls.append(s) or real(e, s))
    conn, cursor = _conn("postgresql", "pg", 5432, "orders")
    ctx = SimpleNamespace(_otel_span=_wrapped_span())
    _sql_metrics.before_cursor_execute(conn, cursor, "INSERT", None, ctx, False)
    _db_status._sql_handle_error(SimpleNamespace(dialect=conn.dialect, execution_context=ctx, connection=conn,
                                                 cursor=cursor, original_exception=_PgError("dup")))
    from opentelemetry.trace import Status, StatusCode
    span = ctx._otel_span
    span.set_status(Status(StatusCode.ERROR, "dup"))  # contrib's _handle_error, then end()
    span.end()
    assert calls == ["postgresql"], "the span's end hook reuses the listener's code"
    assert span.attributes["error.type"] == "23505" == recorder.points[0][1]["error.type"]


def test_cancellation_counts_as_other(recorder):
    """A cancelled statement reaches handle_error like any failure: _OTHER, partial duration (as the span)."""
    import asyncio

    conn, cursor = _conn("postgresql", "pg", 5432, "orders")
    ctx = SimpleNamespace(_otel_span=_wrapped_span())
    _sql_metrics.before_cursor_execute(conn, cursor, "SELECT pg_sleep(9)", None, ctx, False)
    _db_status._sql_handle_error(SimpleNamespace(dialect=conn.dialect, execution_context=ctx, connection=conn,
                                                 cursor=cursor, original_exception=asyncio.CancelledError()))
    assert [a["error.type"] for _, a, _ in recorder.points] == ["_OTHER"]


def test_nothing_without_a_helper_span_or_a_start(recorder):
    conn, cursor = _conn("sqlite")
    foreign = SimpleNamespace(_otel_span=object())  # contrib without the helper wrapper
    _sql_metrics.before_cursor_execute(conn, cursor, "S", None, foreign, False)
    _sql_metrics.after_cursor_execute(conn, cursor, "S", None, foreign, False)
    no_span = SimpleNamespace()  # suppressed instrumentation / not instrumented: contrib set no span
    _sql_metrics.before_cursor_execute(conn, cursor, "S", None, no_span, False)
    _sql_metrics.after_cursor_execute(conn, cursor, "S", None, no_span, False)
    no_start = SimpleNamespace(_otel_span=_wrapped_span())
    _sql_metrics.after_cursor_execute(conn, cursor, "S", None, no_start, False)
    _sql_metrics.before_cursor_execute(conn, cursor, "S", None, None, False)
    _sql_metrics.after_cursor_execute(conn, cursor, "S", None, None, False)
    _sql_metrics.handle_error(SimpleNamespace(execution_context=None), None)  # a failed connect
    assert recorder.points == []


def test_listeners_never_raise(monkeypatch, recorder):
    class Slotted:
        __slots__ = ()

    _sql_metrics.before_cursor_execute(None, None, "S", None, Slotted(), False)

    def boom(*_a, **_k):
        raise RuntimeError("internal")

    monkeypatch.setattr(_sql_metrics, "connection_attributes", boom)
    ctx = SimpleNamespace(_otel_span=_wrapped_span())
    _sql_metrics.before_cursor_execute(None, None, "S", None, ctx, False)
    _sql_metrics.after_cursor_execute(None, None, "S", None, ctx, False)
    ctx2 = SimpleNamespace(_otel_span=_wrapped_span())
    _sql_metrics.before_cursor_execute(None, None, "S", None, ctx2, False)
    _sql_metrics.handle_error(SimpleNamespace(execution_context=ctx2), None)
    assert recorder.points == []


def test_histogram_follows_the_global_meter_provider(monkeypatch):
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import InMemoryMetricReader

    readers = [InMemoryMetricReader(), InMemoryMetricReader()]
    providers = [MeterProvider(metric_readers=[r]) for r in readers]
    current = [providers[0]]
    monkeypatch.setattr(_sql_metrics.metrics, "get_meter_provider", lambda: current[0])
    monkeypatch.setattr(_sql_metrics, "_instrument", [(None, None)])
    first = _sql_metrics._histogram()
    assert _sql_metrics._histogram() is first
    first.record(0.002, {"db.system.name": "sqlite"})
    current[0] = providers[1]
    second = _sql_metrics._histogram()
    assert second is not first
    second.record(0.2, {"db.system.name": "sqlite"})
    for reader, value in zip(readers, (0.002, 0.2)):
        metric = reader.get_metrics_data().resource_metrics[0].scope_metrics[0]
        assert metric.scope.name == "StaffOps.OtelHelper.Sql"
        # SM14 (SV-D11): the helper's version and the 1.45.0 schema URL.
        assert (metric.scope.version, metric.scope.schema_url) == (_scope.version(), _scope.SCHEMA_URL)
        point = metric.metrics[0]
        assert (point.name, point.unit) == ("db.client.operation.duration", "s")
        dp = point.data.data_points[0]
        assert list(dp.explicit_bounds) == [0.001, 0.005, 0.01, 0.05, 0.1, 0.5, 1.0, 5.0, 10.0]
        assert dp.sum == pytest.approx(value)


# ── real SQLAlchemy + SQLite through instrument_sql() ───────────────────────

_E2E = """
import json, sys
import sqlalchemy
from opentelemetry import context, metrics, trace
from opentelemetry.instrumentation.utils import suppress_instrumentation
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.sampling import ALWAYS_OFF, ALWAYS_ON, ParentBased
from opentelemetry.trace import NonRecordingSpan, SpanContext, TraceFlags
mode = sys.argv[1]
tp = TracerProvider(sampler=ALWAYS_OFF if mode == "always_off" else ParentBased(ALWAYS_ON))
ex = InMemorySpanExporter(); tp.add_span_processor(SimpleSpanProcessor(ex))
trace.set_tracer_provider(tp)
reader = InMemoryMetricReader()
metrics.set_meter_provider(MeterProvider(metric_readers=[reader]))
plain = sqlalchemy.create_engine("sqlite://")  # created before instrument_sql(): never traced
from staffops_otel_helper.ext.sql import instrument_sql
assert instrument_sql()
if mode == "parent_unsampled":
    context.attach(trace.set_span_in_context(NonRecordingSpan(SpanContext(
        0x4bf92f3577b34da6a3ce929d0e0e4736, 0x00f067aa0ba902b7, is_remote=True, trace_flags=TraceFlags(0)))))
SQL = "SELECT CASE WHEN v = 2 THEN abs(-9223372036854775807 - 1) ELSE v END FROM (SELECT 1 AS v UNION ALL SELECT 2)"
traced = sqlalchemy.create_engine("sqlite://")
with traced.connect() as c:
    c.execute(sqlalchemy.text("CREATE TABLE orders (id INTEGER PRIMARY KEY, v TEXT)"))
    c.execute(sqlalchemy.text("INSERT INTO orders (v) VALUES (:v)"), {"v": "bound-secret-a54"})
    c.execute(sqlalchemy.text("SELECT v FROM orders")).fetchall()
    try:
        c.execute(sqlalchemy.text("INSERT INTO orders (id, v) VALUES (1, :v)"), {"v": "bound-secret-a54"})
    except Exception as e:
        print("ERR", type(e).__name__, flush=True)
    result = c.execution_options(stream_results=True, yield_per=1).execute(sqlalchemy.text(SQL))
    try:  # the statement succeeds, its second row fails while fetched: one measurement, not two
        result.fetchall()
    except Exception as e:
        print("FETCH-ERR", type(e).__name__, flush=True)
    with suppress_instrumentation():
        c.execute(sqlalchemy.text("SELECT 1")).fetchall()
with plain.connect() as c:
    c.execute(sqlalchemy.text("SELECT 2")).fetchall()
points, exemplars = [], []
for rm in reader.get_metrics_data().resource_metrics:
    for sm in rm.scope_metrics:
        for m in sm.metrics:
            if m.name != "db.client.operation.duration":
                continue
            for dp in m.data.data_points:
                points.append({"scope": sm.scope.name, "unit": m.unit, "count": dp.count, "sum": dp.sum,
                               "bounds": list(dp.explicit_bounds), "attributes": dict(dp.attributes)})
                exemplars += [format(e.span_id, "016x") for e in dp.exemplars]
spans = {format(s.context.span_id, "016x"): s.attributes.get("db.query.summary") for s in ex.get_finished_spans()
         if s.kind == trace.SpanKind.CLIENT}
from staffops_otel_helper import _scope, _sql_metrics
cached = [type(e).__name__ for e in _sql_metrics._by_engine.keys()]
print("OUT " + json.dumps({"points": points, "exemplars": exemplars, "spans": spans, "cached": cached,
                           "traced_cached": traced in _sql_metrics._by_engine,
                           "plain_cached": plain in _sql_metrics._by_engine}), flush=True)
"""


@pytest.mark.parametrize("mode", ["sampled", "always_off", "parent_unsampled"])
def test_sqlalchemy_sqlite_records_the_duration_sampled_or_not(mode):
    pytest.importorskip("sqlalchemy")
    pytest.importorskip("opentelemetry.instrumentation.sqlalchemy")
    env = {k: v for k, v in os.environ.items() if not (k.startswith("OTEL_") or k in ("SERVICE_NAME", "ENVIRONMENT"))}
    proc = subprocess.run([sys.executable, "-c", _PRELUDE + textwrap.dedent(_E2E), mode],
                          env=env, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    assert "ERR IntegrityError" in proc.stdout and "FETCH-ERR OperationalError" in proc.stdout, proc.stdout
    out = json.loads(next(x for x in proc.stdout.splitlines() if x.startswith("OUT "))[4:])
    points = out["points"]
    assert {p["scope"] for p in points} == {"StaffOps.OtelHelper.Sql"}
    assert all(p["unit"] == "s" and p["bounds"] == [0.001, 0.005, 0.01, 0.05, 0.1, 0.5, 1.0, 5.0, 10.0]
               for p in points)
    ok = [p for p in points if "error.type" not in p["attributes"]]
    failed = [p for p in points if "error.type" in p["attributes"]]
    # CREATE, INSERT, SELECT and the streamed SELECT succeed; the suppressed statement and the
    # engine created before instrument_sql() record nothing; the fetch failure adds nothing.
    assert [p["attributes"] for p in ok] == [{"db.system.name": "sqlite", "db.system": "sqlite"}], points
    assert ok[0]["count"] == 4, points
    assert [p["attributes"] for p in failed] == [{"db.system.name": "sqlite", "db.system": "sqlite",
                                                  "error.type": "_OTHER"}], points
    assert failed[0]["count"] == 1
    assert "bound-secret-a54" not in json.dumps(points)
    assert out["traced_cached"] and not out["plain_cached"] and out["cached"] == ["Engine"], out
    if mode == "sampled":
        assert out["exemplars"] and set(out["exemplars"]) <= set(out["spans"]), \
            "exemplars point at the statement spans"
    else:
        assert out["exemplars"] == [] and out["spans"] == {}


_UNINSTRUMENT = """
import sqlalchemy
from opentelemetry import metrics
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
reader = InMemoryMetricReader()
metrics.set_meter_provider(MeterProvider(metric_readers=[reader]))
from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
from staffops_otel_helper.ext.sql import instrument_sql
assert instrument_sql()
SQLAlchemyInstrumentor().uninstrument()
with sqlalchemy.create_engine("sqlite://").connect() as c:
    c.execute(sqlalchemy.text("SELECT 1")).fetchall()
data = reader.get_metrics_data()
names = [m.name for rm in (data.resource_metrics if data else []) for sm in rm.scope_metrics for m in sm.metrics]
print("NAMES", "db.client.operation.duration" in names, flush=True)
"""


def test_nothing_after_uninstrument():
    pytest.importorskip("sqlalchemy")
    pytest.importorskip("opentelemetry.instrumentation.sqlalchemy")
    env = {k: v for k, v in os.environ.items() if not (k.startswith("OTEL_") or k in ("SERVICE_NAME", "ENVIRONMENT"))}
    proc = subprocess.run([sys.executable, "-c", _PRELUDE + textwrap.dedent(_UNINSTRUMENT)],
                          env=env, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    assert "NAMES False" in proc.stdout, proc.stdout


def test_listeners_are_installed_once():
    pytest.importorskip("sqlalchemy")
    import sqlalchemy

    _db_status.install_sql_error_listener()
    _db_status.install_sql_error_listener()

    def same(f, fn):  # SQLAlchemy wraps a before_cursor_execute listener without retval in a closure
        return f is fn or any(getattr(c, "cell_contents", None) is fn for c in (getattr(f, "__closure__", None) or ()))

    engine = sqlalchemy.create_engine("sqlite://")
    for listeners, fn in ((engine.dispatch.before_cursor_execute, _sql_metrics.before_cursor_execute),
                          (engine.dispatch.after_cursor_execute, _sql_metrics.after_cursor_execute),
                          (engine.dialect.dispatch.handle_error, _db_status._sql_handle_error)):
        assert sum(1 for f in listeners if same(f, fn)) == 1, list(listeners)


_PAGES = """
import json, sys
import sqlalchemy as sa
from opentelemetry import metrics, trace
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
tp = TracerProvider(); ex = InMemorySpanExporter(); tp.add_span_processor(SimpleSpanProcessor(ex))
trace.set_tracer_provider(tp)
reader = InMemoryMetricReader()
metrics.set_meter_provider(MeterProvider(metric_readers=[reader]))
from staffops_otel_helper.ext.sql import instrument_sql
assert instrument_sql()
md = sa.MetaData()
t = sa.Table("t", md, sa.Column("id", sa.Integer, primary_key=True), sa.Column("v", sa.String))
engine = sa.create_engine("sqlite://")
md.create_all(engine)
ex.clear()
reader.get_metrics_data()  # drop the CREATE TABLE point (cumulative: remember it)
before = {}
for rm in reader.get_metrics_data().resource_metrics:
    for sm in rm.scope_metrics:
        for m in sm.metrics:
            if m.name == "db.client.operation.duration":
                for dp in m.data.data_points:
                    before[json.dumps(sorted(dp.attributes.items()))] = (dp.count, dp.sum)
rows = [{"id": i, "v": "x"} for i in range(1, 6)] if sys.argv[1] == "ok" else \
       [{"id": 1, "v": "x"}, {"id": 2, "v": "x"}, {"id": 1, "v": "dup"}]
with engine.connect() as c:
    try:
        c.execution_options(insertmanyvalues_page_size=1).execute(t.insert().returning(t.c.id), rows).all()
    except Exception as e:
        print("ERR", type(e).__name__, flush=True)
points = []
for rm in reader.get_metrics_data().resource_metrics:
    for sm in rm.scope_metrics:
        for m in sm.metrics:
            if m.name == "db.client.operation.duration":
                for dp in m.data.data_points:
                    count, total = before.get(json.dumps(sorted(dp.attributes.items())), (0, 0.0))
                    points.append({"error": dp.attributes.get("error.type"), "count": dp.count - count,
                                   "sum": dp.sum - total})
spans = [s for s in ex.get_finished_spans() if s.kind == trace.SpanKind.CLIENT and s.name != "connect"]
print("OUT " + json.dumps({"points": points, "spans": len(spans),
                           "span_sum": sum((s.end_time - s.start_time) / 1e9 for s in spans)}), flush=True)
"""


def _sub(script: str, *args: str) -> dict:
    env = {k: v for k, v in os.environ.items() if not (k.startswith("OTEL_") or k in ("SERVICE_NAME", "ENVIRONMENT"))}
    proc = subprocess.run([sys.executable, "-c", _PRELUDE + textwrap.dedent(script), *args],
                          env=env, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(next(x for x in proc.stdout.splitlines() if x.startswith("OUT "))[4:])
    out["stdout"] = proc.stdout
    return out


def test_insertmanyvalues_one_point_per_page():
    """Review HIGH (A54 fix round): every page reuses one execution context; one point per contrib span."""
    pytest.importorskip("sqlalchemy")
    pytest.importorskip("opentelemetry.instrumentation.sqlalchemy")
    out = _sub(_PAGES, "ok")
    ok = [p for p in out["points"] if p["error"] is None]
    assert out["spans"] == 5 and sum(p["count"] for p in ok) == 5, out
    assert sum(p["sum"] for p in ok) == pytest.approx(out["span_sum"], abs=0.05), out


def test_insertmanyvalues_failing_page_records_its_failure():
    pytest.importorskip("sqlalchemy")
    pytest.importorskip("opentelemetry.instrumentation.sqlalchemy")
    out = _sub(_PAGES, "fail")
    assert "ERR IntegrityError" in out["stdout"]
    counts = {p["error"]: p["count"] for p in out["points"] if p["count"]}
    assert counts == {None: 2, "_OTHER": 1}, out
    assert out["spans"] == 3


_ASYNC = """
import asyncio, json
import sqlalchemy as sa
from opentelemetry import metrics, trace
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
tp = TracerProvider(); ex = InMemorySpanExporter(); tp.add_span_processor(SimpleSpanProcessor(ex))
trace.set_tracer_provider(tp)
reader = InMemoryMetricReader()
metrics.set_meter_provider(MeterProvider(metric_readers=[reader]))
from staffops_otel_helper.ext.sql import instrument_sql
assert instrument_sql()
from sqlalchemy.ext.asyncio import create_async_engine  # after instrument_sql(): contrib wraps it

async def main():
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.connect() as c:
        await c.execute(sa.text("CREATE TABLE t (id INTEGER PRIMARY KEY)"))
        await c.execute(sa.text("INSERT INTO t VALUES (1)"))
        try:
            await c.execute(sa.text("INSERT INTO t VALUES (1)"))
        except Exception as e:
            print("ERR", type(e).__name__, flush=True)
    await engine.dispose()

asyncio.run(main())
points = {}
for rm in reader.get_metrics_data().resource_metrics:
    for sm in rm.scope_metrics:
        for m in sm.metrics:
            if m.name == "db.client.operation.duration":
                for dp in m.data.data_points:
                    points[dp.attributes.get("error.type") or "ok"] = dp.count
spans = [s for s in ex.get_finished_spans() if s.kind == trace.SpanKind.CLIENT and s.name != "connect"]
print("OUT " + json.dumps({"points": points, "spans": len(spans)}), flush=True)
"""


def test_async_engine_records_success_and_failure():
    """Review MEDIUM (A54 fix round): the listeners on the sync Engine class also see an AsyncEngine."""
    pytest.importorskip("sqlalchemy")
    pytest.importorskip("aiosqlite")
    # SQLAlchemy's asyncio layer needs greenlet; SQLAlchemy 2.0.31 does not pull it on every Python
    # (absent on the 3.13 lower leg), so the test runs on the legs that have it (3.10 lower, latest).
    pytest.importorskip("greenlet")
    pytest.importorskip("opentelemetry.instrumentation.sqlalchemy")
    out = _sub(_ASYNC)
    assert "ERR IntegrityError" in out["stdout"]
    assert out["points"] == {"ok": 2, "_OTHER": 1} and out["spans"] == 3, out  # CREATE, INSERT, failed INSERT
