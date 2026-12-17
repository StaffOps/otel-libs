"""Backend: order logic in demo.order.process, custom metrics, servicer status mapping."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager

import grpc
import pytest
from opentelemetry.trace import StatusCode

import backend
import democommon as dc


class FakeRepo:
    def __init__(self, duplicate: bool = True):
        self.rows: dict[str, dict] = {}
        self.inserted: list[str] = []
        self.duplicate = duplicate

    def upsert(self, order_id, customer, amount, scenario):
        self.rows[order_id] = {"order_id": order_id, "customer": customer, "amount": amount,
                               "scenario": scenario, "updated_at": "2026-11-16T00:00:00+00:00"}

    def insert(self, order_id, customer, amount, scenario):
        self.inserted.append(order_id)
        if self.duplicate:
            raise backend.DuplicateOrder(f"duplicate order {order_id}")
        self.upsert(order_id, customer, amount, scenario)

    def get(self, order_id):
        return self.rows.get(order_id)


def make_logic(otel, repo=None, run="r1"):
    return backend.OrderLogic(repo or FakeRepo(), otel.tracer, otel.meter, run)


def test_ok_upserts_reads_back_logs_and_measures(otel):
    repo = FakeRepo()
    logic = make_logic(otel, repo)
    with otel.tracer.start_as_current_span("server"):
        assert logic.place("ok-3", "cust-a", 12.0, "ok") == "ok-3"
    assert "ok-3" in repo.rows
    (span,) = otel.finished("demo.order.process")
    assert span.attributes["demo.scenario"] == "ok" and span.attributes["order.id"] == "ok-3"
    assert span.status.status_code is StatusCode.UNSET and not span.events
    (rec,) = otel.records()
    assert rec.body == "order processed" and rec.span_id == span.context.span_id
    assert rec.attributes["order.id"] == "ok-3" and rec.attributes["demo.scenario"] == "ok"

    ((counter, cp),) = otel.points(dc.METRIC_PROCESSED)
    assert counter.unit == "{order}" and cp.value == 1
    assert dict(cp.attributes) == {"demo.scenario": "ok", "demo.outcome": "ok"}
    ((hist, hp),) = otel.points(dc.METRIC_DURATION)
    assert hist.unit == "s" and tuple(hp.explicit_bounds) == dc.DURATION_BOUNDARIES
    # trace_based exemplar from inside the sampled demo span (DE-D9, DE-D10).
    assert hp.exemplars and hp.exemplars[0].span_id == span.context.span_id
    assert hp.exemplars[0].trace_id == span.context.trace_id


def test_business_error_owning_span_and_log(otel):
    logic = make_logic(otel)
    with pytest.raises(dc.OrderRejectedError, match="amount over limit rej-r1"):
        logic.place("ord-2", "cust-c", 5000.0, "business_error")
    (span,) = otel.finished("demo.order.process")
    assert span.status.status_code is StatusCode.ERROR and span.status.description is None
    assert span.attributes["error.type"] == "OrderRejectedError"
    assert not span.events  # A45: no exception event (DE-D8 note 2026-11-17)
    (rec,) = otel.records()  # the helper's one record, in the owning span
    assert rec.span_id == span.context.span_id and rec.attributes["exception.stacktrace"]
    assert rec.attributes["exception.type"] == "OrderRejectedError"
    assert rec.body == rec.attributes["exception.message"] == "amount over limit rej-r1"
    assert rec.severity_number.value >= 17
    ((_, cp),) = otel.points(dc.METRIC_PROCESSED)
    assert dict(cp.attributes) == {"demo.scenario": "business_error", "demo.outcome": "error",
                                   "error.type": "OrderRejectedError"}


def test_db_error_wraps_the_duplicate(otel):
    repo = FakeRepo()
    logic = make_logic(otel, repo)
    with pytest.raises(dc.OrderExistsError, match="order dup-r1 exists") as info:
        logic.place("ord-5", "cust-c", 15.0, "db_error")
    assert repo.inserted == ["dup-r1"]
    assert isinstance(info.value.__cause__, backend.DuplicateOrder)
    (span,) = otel.finished("demo.order.process")
    assert span.attributes["error.type"] == "OrderExistsError"
    assert span.attributes["order.id"] == "ord-5"  # never the run token (DR12)
    ((_, hp),) = otel.points(dc.METRIC_DURATION)
    assert hp.attributes["error.type"] == "OrderExistsError"


def test_db_error_insert_that_succeeds_returns_the_id(otel):
    assert make_logic(otel, FakeRepo(duplicate=False)).place("ord-5", "c", 1.0, "db_error") == "dup-r1"


def test_unexpected_failure_is_recorded_like_a_scenario_error(otel):
    class Lost(FakeRepo):
        def get(self, order_id):
            return None

    with pytest.raises(RuntimeError):
        make_logic(otel, Lost()).place("ok-1", "c", 1.0, "ok")
    (span,) = otel.finished("demo.order.process")
    assert span.status.status_code is StatusCode.ERROR and span.status.description is None
    assert span.attributes["error.type"] == "RuntimeError"
    assert not span.events
    (rec,) = otel.records()
    assert rec.span_id == span.context.span_id and rec.attributes["exception.type"] == "RuntimeError"
    expected = {"demo.scenario": "ok", "demo.outcome": "error", "error.type": "RuntimeError"}
    ((_, cp),) = otel.points(dc.METRIC_PROCESSED)
    ((_, hp),) = otel.points(dc.METRIC_DURATION)
    assert dict(cp.attributes) == expected and cp.value == 1
    assert dict(hp.attributes) == expected and hp.count == 1
    assert hp.exemplars and hp.exemplars[0].span_id == span.context.span_id


class Aborted(Exception):
    pass


class FakeContext:
    def __init__(self):
        self.code = None
        self.details = None

    async def abort(self, code, details):
        self.code, self.details = code, details
        raise Aborted()


@pytest.mark.parametrize("scenario, amount, code, details", [
    ("business_error", 5000.0, grpc.StatusCode.FAILED_PRECONDITION, "order rejected"),
    ("db_error", 10.0, grpc.StatusCode.ALREADY_EXISTS, "order exists"),
])
def test_servicer_maps_errors_to_constant_status(otel, scenario, amount, code, details):
    import demo_pb2

    repo = FakeRepo()
    servicer = backend.build_servicer(make_logic(otel, repo), repo)
    ctx = FakeContext()
    req = demo_pb2.PlaceOrderRequest(order_id="ord-1", customer="c", amount=amount, scenario=scenario)
    with pytest.raises(Aborted):
        asyncio.run(servicer.PlaceOrder(req, ctx))
    assert (ctx.code, ctx.details) == (code, details)
    assert "r1" not in ctx.details  # run tokens stay out of the gRPC status (DE-D8)


def test_servicer_unexpected_failure_is_internal_with_a_constant_message(otel):
    import demo_pb2

    class Broken(FakeRepo):
        def upsert(self, *a):
            raise OSError("disk on fire")

    repo = Broken()
    servicer = backend.build_servicer(make_logic(otel, repo), repo)
    ctx = FakeContext()
    req = demo_pb2.PlaceOrderRequest(order_id="ok-1", customer="c", amount=1.0, scenario="ok")
    with pytest.raises(Aborted):
        asyncio.run(servicer.PlaceOrder(req, ctx))
    assert (ctx.code, ctx.details) == (grpc.StatusCode.INTERNAL, "order failed")
    (span,) = otel.finished("demo.order.process")
    assert span.attributes["error.type"] == "OSError"


@pytest.mark.parametrize("scenario", ["unhandled", "", "nope"])
def test_servicer_rejects_unknown_scenarios(otel, scenario):
    import demo_pb2

    repo = FakeRepo()
    servicer = backend.build_servicer(make_logic(otel, repo), repo)
    ctx = FakeContext()
    req = demo_pb2.PlaceOrderRequest(order_id="ord-1", customer="c", amount=1.0, scenario=scenario)
    with pytest.raises(Aborted):
        asyncio.run(servicer.PlaceOrder(req, ctx))
    assert (ctx.code, ctx.details) == (grpc.StatusCode.INVALID_ARGUMENT, "invalid scenario")
    assert not otel.finished("demo.order.process") and not repo.rows


def test_servicer_ok_and_get_order(otel):
    import demo_pb2

    repo = FakeRepo()
    servicer = backend.build_servicer(make_logic(otel, repo), repo)
    req = demo_pb2.PlaceOrderRequest(order_id="ok-7", customer="c", amount=1.0, scenario="ok")
    reply = asyncio.run(servicer.PlaceOrder(req, FakeContext()))
    assert (reply.order_id, reply.status) == ("ok-7", "processed")
    order = asyncio.run(servicer.GetOrder(demo_pb2.GetOrderRequest(order_id="ok-7"), FakeContext()))
    assert order.order_id == "ok-7" and order.scenario == "ok"
    ctx = FakeContext()
    with pytest.raises(Aborted):
        asyncio.run(servicer.GetOrder(demo_pb2.GetOrderRequest(order_id="nope"), ctx))
    assert ctx.code is grpc.StatusCode.NOT_FOUND


class FakeConn:
    def __init__(self, engine):
        self.engine = engine

    def exec_driver_sql(self, sql, params=None):
        self.engine.calls.append((sql, params))
        if self.engine.fail:
            raise self.engine.fail.pop(0)
        return self

    def first(self):
        return self.engine.row


class FakeEngine:
    def __init__(self, fail=None, row=None):
        self.calls = []
        self.fail = list(fail or [])
        self.row = row

    @contextmanager
    def begin(self):
        yield FakeConn(self)

    connect = begin

    def raw_connection(self):
        engine = self

        class Cursor:
            def execute(self, sql, *params):
                engine.calls.append((sql, params or None))
                if engine.fail:
                    raise engine.fail.pop(0)

            def close(self):
                engine.closed_cursors += 1

        class Raw:
            def cursor(self):
                return Cursor()

            def commit(self):
                engine.commits += 1

            def close(self):
                engine.closed += 1

        return Raw()

    commits = 0
    closed = 0
    closed_cursors = 0


def _integrity(sqlstate):
    from sqlalchemy.exc import IntegrityError

    class Orig(Exception):
        pass

    orig = Orig("duplicate order dup-r1\n")
    orig.sqlstate = sqlstate
    return IntegrityError("INSERT", {}, orig)


def test_sql_repository_binds_every_value_and_translates_23505():
    engine = FakeEngine(fail=[_integrity("23505")])
    repo = backend.SqlRepository(engine)
    with pytest.raises(backend.DuplicateOrder, match="^duplicate order dup-r1$"):
        repo.insert("dup-r1", "c", 1.0, "db_error")
    sql, params = engine.calls[0]
    assert "dup-r1" not in sql and params["id"] == "dup-r1"


def test_sql_repository_other_integrity_errors_pass_through():
    from sqlalchemy.exc import IntegrityError

    repo = backend.SqlRepository(FakeEngine(fail=[_integrity("23503")]))
    with pytest.raises(IntegrityError):
        repo.insert("x", "c", 1.0, "db_error")


def test_sql_repository_upsert_and_get():
    import datetime as dt

    when = dt.datetime(2026, 11, 16, tzinfo=dt.timezone.utc)
    engine = FakeEngine(row=("ok-1", "c", 12.5, "ok", when))
    repo = backend.SqlRepository(engine)
    repo.upsert("ok-1", "c", 12.5, "ok")
    assert repo.get("ok-1") == {"order_id": "ok-1", "customer": "c", "amount": 12.5,
                                "scenario": "ok", "updated_at": when.isoformat()}
    assert "ON CONFLICT (id) DO UPDATE" in engine.calls[0][0]
    engine.row = None
    assert repo.get("missing") is None


def test_apply_schema_sends_one_command_without_parameters_and_retries():
    engine = FakeEngine(fail=[ConnectionError("not yet")])
    backend.apply_schema(engine, "SELECT 1; SELECT 2;", attempts=3, delay=0)
    assert engine.calls == [("SELECT 1; SELECT 2;", None), ("SELECT 1; SELECT 2;", None)]
    assert (engine.commits, engine.closed, engine.closed_cursors) == (1, 2, 2)


def test_apply_schema_gives_up():
    engine = FakeEngine(fail=[ConnectionError("a"), ConnectionError("b")])
    with pytest.raises(ConnectionError):
        backend.apply_schema(engine, "SELECT 1", attempts=2, delay=0)


def test_schema_file_is_the_shared_contract():
    from conftest import REPO

    schema = (REPO / "demo" / "sql" / "schema.sql").read_text()
    assert "pg_advisory_xact_lock" in schema and "WHEN (NEW.id LIKE 'dup-%')" in schema


def test_engine_from_env_builds_the_url_in_memory(monkeypatch, tmp_path):
    pw = tmp_path / "pg-pw"
    pw.write_text("not-printed\n")
    monkeypatch.setenv("DEMO_PG_HOST", "pg.test:5433")
    monkeypatch.setenv("DEMO_PG_DB", "demo_python")
    monkeypatch.setenv("DEMO_PG_USER", "demo_python")
    monkeypatch.setenv("DEMO_PG_PASSWORD_FILE", str(pw))
    engine = backend.create_engine_from_env()  # no connection yet
    try:
        url = engine.url
        assert (url.drivername, url.host, url.port, url.database, url.username) == (
            "postgresql+psycopg", "pg.test", 5433, "demo_python", "demo_python")
        assert url.password == "not-printed"
        assert "not-printed" not in repr(url) and "not-printed" not in str(url)
    finally:
        engine.dispose()


# ── MongoDB leg (specs/mongodb-instrumentation MG-D10) ──

class FakeCollection:
    def __init__(self, error=None, find_error=None, missing=False):
        self.error, self.find_error, self.missing = error, find_error, missing
        self.calls = []

    def update_one(self, flt, update, upsert=False):
        self.calls.append(("update_one", flt, sorted(update["$set"]), upsert))
        if self.error is not None:
            raise self.error

    def find_one(self, flt):
        self.calls.append(("find_one", flt))
        if self.find_error is not None:
            raise self.find_error
        return None if self.missing else {"_id": flt["_id"]}


def bounds_recorder():
    bounds = []

    @contextmanager
    def timeout(seconds):
        bounds.append(seconds)
        yield

    return bounds, timeout


def test_mongo_names_and_bound():
    assert backend.MONGO_DATABASE == "demo_mongo_python" != "demo_python"
    assert backend.MONGO_COLLECTION == "orders" and backend.MONGO_BOUND_SECONDS == 1.0
    assert backend.MONGO_URI_DEFAULT == "mongodb://demo-mongo:27017/?replicaSet=demo"


def test_ok_mirrors_to_mongo_after_postgres_under_one_bound(otel):
    repo, coll = FakeRepo(), FakeCollection()
    bounds, timeout = bounds_recorder()
    logic = backend.OrderLogic(repo, otel.tracer, otel.meter, "r1", backend.MongoMirror(coll, timeout=timeout))
    assert logic.place("ok-8", "cust-a", 18.0, "ok") == "ok-8"
    assert coll.calls == [("update_one", {"_id": "ok-8"}, ["amount", "customer", "scenario", "updated_at"], True),
                          ("find_one", {"_id": "ok-8"})]
    assert bounds == [1.0]  # both calls inside one bound
    (span,) = otel.finished("demo.order.process")
    assert span.status.status_code is StatusCode.UNSET
    assert [r.body for r in otel.records()] == ["order processed"]


def test_error_scenarios_never_reach_mongo(otel):
    coll = FakeCollection()
    logic = backend.OrderLogic(FakeRepo(), otel.tracer, otel.meter, "r1", backend.MongoMirror(coll))
    with pytest.raises(dc.OrderRejectedError):
        logic.place("ord-2", "cust-c", 5000.0, "business_error")
    with pytest.raises(dc.OrderExistsError):
        logic.place("ord-5", "cust-a", 15.0, "db_error")
    assert coll.calls == []


@pytest.mark.parametrize("coll, want", [
    (FakeCollection(error=TimeoutError("operation exceeded time limit")), "TimeoutError"),
    (FakeCollection(find_error=ConnectionError("server down")), "ConnectionError"),
    (FakeCollection(missing=True), "not_found"),
])
def test_mongo_failure_is_one_warn_and_the_order_succeeds(otel, coll, want):
    _, timeout = bounds_recorder()
    logic = backend.OrderLogic(FakeRepo(), otel.tracer, otel.meter, "r1", backend.MongoMirror(coll, timeout=timeout))
    assert logic.place("ok-9", "cust-b", 19.0, "ok") == "ok-9"
    (span,) = otel.finished("demo.order.process")
    assert span.status.status_code is StatusCode.UNSET and not span.events
    (warn,) = [r for r in otel.records() if r.body == "order not mirrored to MongoDB"]
    assert warn.severity_number.value == 13 and warn.attributes["error.type"] == want
    assert warn.span_id == span.context.span_id and warn.attributes["order.id"] == "ok-9"
    ((_, cp),) = otel.points(dc.METRIC_PROCESSED)
    assert dict(cp.attributes) == {"demo.scenario": "ok", "demo.outcome": "ok"}


def test_mongo_timeout_with_the_real_driver_bound(otel):
    """pymongo.timeout is the bound (CSOT): a call that would wait past it raises, the demo goes on."""
    pymongo = pytest.importorskip("pymongo")
    import time as _time

    class Slow(FakeCollection):
        def update_one(self, flt, update, upsert=False):
            from pymongo.errors import ExecutionTimeout

            assert pymongo.timeout is not None
            raise ExecutionTimeout("operation exceeded time limit")

    mirror = backend.MongoMirror(Slow())
    started = _time.monotonic()
    assert mirror.mirror("ok-1", "c", 1.0, "ok") is False
    assert _time.monotonic() - started < 1.0
    (warn,) = [r for r in otel.records() if r.body == "order not mirrored to MongoDB"]
    assert warn.attributes["error.type"] == "pymongo.errors.ExecutionTimeout"


def test_mongo_server_down_with_the_real_driver(otel):
    """A closed port: server selection fails within the bound; one WARN, nothing raised (no Docker needed)."""
    pymongo = pytest.importorskip("pymongo")
    import socket
    import time as _time

    with socket.socket() as s:  # a free port nobody listens on
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    client = pymongo.MongoClient(f"mongodb://127.0.0.1:{port}/?directConnection=true",
                                 serverSelectionTimeoutMS=300, connectTimeoutMS=300)
    try:
        mirror = backend.MongoMirror(client[backend.MONGO_DATABASE][backend.MONGO_COLLECTION], bound=0.5)
        logic = backend.OrderLogic(FakeRepo(), otel.tracer, otel.meter, "r1", mirror)
        started = _time.monotonic()
        assert logic.place("ok-10", "cust-a", 20.0, "ok") == "ok-10"
        assert _time.monotonic() - started < 3.0
    finally:
        client.close()
    (warn,) = [r for r in otel.records() if r.body == "order not mirrored to MongoDB"]
    assert warn.attributes["error.type"].startswith("pymongo.errors.")
    (span,) = otel.finished("demo.order.process")
    assert span.status.status_code is StatusCode.UNSET


def test_close_bounded_ok_overrun_and_failure(caplog):
    import threading

    assert backend.close_bounded(lambda: None, 0.5) is True
    gate = threading.Event()
    assert backend.close_bounded(lambda: gate.wait(2), 0.01) is False
    gate.set()

    def boom():
        raise RuntimeError("close")

    assert backend.close_bounded(boom, 0.5) is False
    assert [r.getMessage() for r in caplog.records] == ["shutdown step abandoned", "shutdown step failed"]


# ── PostgreSQL replaced: the schema is applied again (messaging MQ-D25 item 6) ──

class SqlStateError(Exception):
    def __init__(self, sqlstate):
        super().__init__(f"sqlstate {sqlstate}")
        self.sqlstate = sqlstate


class Wrapped(Exception):
    """Like SQLAlchemy's ProgrammingError: the driver error in ``.orig``."""

    def __init__(self, orig):
        super().__init__("wrapped")
        self.orig = orig


class GoneRepo(FakeRepo):
    """Fails the first ``failures`` database calls with ``error``."""

    def __init__(self, failures=1, error=None):
        super().__init__()
        self.failures, self.error, self.attempts = failures, error or Wrapped(SqlStateError("42P01")), 0

    def _maybe_fail(self):
        self.attempts += 1
        if self.attempts <= self.failures:
            raise self.error

    def upsert(self, *a):
        self._maybe_fail()
        super().upsert(*a)

    def insert(self, *a):
        self._maybe_fail()
        super().insert(*a)


def healer(clock=None, fail=False):
    applied = []

    def apply():
        applied.append(1)
        if fail:
            raise ConnectionError("postgres away")

    now = clock or [0.0]
    return backend.SchemaHealer(apply, clock=lambda: now[0]), applied, now


@pytest.mark.parametrize("exc, want", [
    (Wrapped(SqlStateError("42P01")), True),
    (SqlStateError("42883"), True),
    (RuntimeError("outer"), False),
    (Wrapped(SqlStateError("23505")), False),
])
def test_schema_missing_detection(exc, want):
    assert backend.schema_missing(exc) is want


def test_schema_missing_follows_the_cause_chain():
    try:
        try:
            raise Wrapped(SqlStateError("42P01"))
        except Wrapped as inner:
            raise RuntimeError("outer") from inner
    except RuntimeError as e:
        assert backend.schema_missing(e) is True


def test_missing_schema_is_applied_again_and_the_order_retried_once(otel):
    heal, applied, _ = healer()
    repo = GoneRepo(failures=1)
    logic = backend.OrderLogic(repo, otel.tracer, otel.meter, "r1", schema=heal)
    assert logic.place("ok-11", "cust-a", 21.0, "ok") == "ok-11"
    assert applied == [1] and repo.attempts == 2 and "ok-11" in repo.rows
    (span,) = otel.finished("demo.order.process")
    assert span.status.status_code is StatusCode.UNSET
    bodies = [r.body for r in otel.records()]
    assert bodies == ["postgres schema missing: applied again", "order processed"]


def test_undefined_function_on_the_db_error_path_is_healed_too(otel):
    heal, applied, _ = healer()
    repo = GoneRepo(failures=1, error=Wrapped(SqlStateError("42883")))
    logic = backend.OrderLogic(repo, otel.tracer, otel.meter, "r1", schema=heal)
    with pytest.raises(dc.OrderExistsError):  # the retried insert reaches the trigger as usual
        logic.place("ord-5", "cust-a", 15.0, "db_error")
    assert applied == [1] and repo.attempts == 2


def test_reapply_is_serialized_at_most_every_five_seconds_one_warn_per_series(otel):
    heal, applied, now = healer()
    logic = backend.OrderLogic(GoneRepo(failures=1), otel.tracer, otel.meter, "r1", schema=heal)
    assert logic.place("ok-1", "c", 1.0, "ok") == "ok-1"
    # A second order failing within 5 s retries without applying again.
    now[0] = 3.0
    logic2 = backend.OrderLogic(GoneRepo(failures=1), otel.tracer, otel.meter, "r1", schema=heal)
    assert logic2.place("ok-2", "c", 1.0, "ok") == "ok-2"
    assert applied == [1]
    # The series ended with the successes; a later loss is a new series: applied and warned again.
    now[0] = 20.0
    logic3 = backend.OrderLogic(GoneRepo(failures=1), otel.tracer, otel.meter, "r1", schema=heal)
    assert logic3.place("ok-3", "c", 1.0, "ok") == "ok-3"
    assert applied == [1, 1]
    warns = [r for r in otel.records() if r.body == "postgres schema missing: applied again"]
    assert len(warns) == 2 and all(r.severity_number.value == 13 for r in warns)


def test_series_warns_once_while_orders_keep_failing(otel):
    heal, applied, now = healer()
    for i, t in enumerate((0.0, 6.0, 12.0)):
        now[0] = t
        logic = backend.OrderLogic(GoneRepo(failures=2), otel.tracer, otel.meter, "r1", schema=heal)
        with pytest.raises(Wrapped):  # the retry fails too: the order fails, only one retry
            logic.place(f"ok-{i}", "c", 1.0, "ok")
    assert applied == [1, 1, 1]
    assert len([r for r in otel.records() if r.body == "postgres schema missing: applied again"]) == 1


def test_failed_apply_fails_the_order_and_is_not_retried_within_the_interval(otel):
    heal, applied, now = healer(fail=True)
    repo = GoneRepo(failures=5)
    logic = backend.OrderLogic(repo, otel.tracer, otel.meter, "r1", schema=heal)
    with pytest.raises(Wrapped):
        logic.place("ok-1", "c", 1.0, "ok")
    now[0] = 2.0
    with pytest.raises(Wrapped):
        logic.place("ok-2", "c", 1.0, "ok")
    assert applied == [1] and repo.attempts == 2  # no retry without a successful apply
    assert [r.body for r in otel.records() if r.body.startswith("postgres schema")] == \
        ["postgres schema could not be applied"]


def test_other_database_errors_are_not_healed(otel):
    heal, applied, _ = healer()
    logic = backend.OrderLogic(GoneRepo(failures=1, error=RuntimeError("connection reset")), otel.tracer,
                               otel.meter, "r1", schema=heal)
    with pytest.raises(RuntimeError):
        logic.place("ok-1", "c", 1.0, "ok")
    assert applied == []
