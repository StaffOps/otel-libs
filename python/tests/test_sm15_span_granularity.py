"""Database spans per API call (specs/semconv-v1.45 SM15, design SV-D12).

SQLAlchemy through ``instrument_sql()`` and redis-py through ``instrument_redis()``,
against the databases of the testing compose file; measured 2026-12-09.
"""

from __future__ import annotations

import os
import socket

import pytest
from opentelemetry import trace
from opentelemetry.trace import SpanKind

from sm8_support import (  # noqa: F401 - fixtures
    DRIVERS,
    clean,
    module,
    sqlalchemy_url,
    start,
)

every_driver = pytest.mark.parametrize("driver", DRIVERS, ids=repr)
sampled_or_not = pytest.mark.parametrize("sampled", [True, False], ids=["sampled", "unsampled"])


def _refused_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _client_spans(telemetry):
    return [s for s in telemetry.spans() if s.kind is SpanKind.CLIENT]


def _table(package: str, case: str, spans, records, points=None) -> None:
    print(f"SV12TABLE|python {package}|{case}|spans={len(spans)} {[s.name for s in spans]}|"
          f"failed={sum(s.status.status_code.name == 'ERROR' for s in spans)}|records={len(records)}|points={points}")


# ── SQLAlchemy ───────────────────────────────────────────────────────────────


@every_driver
@sampled_or_not
def test_sv12_a_successful_sqlalchemy_call_has_one_span_and_no_connect_span(driver, sampled, start):
    """SV12: ``Engine.connect()`` that succeeds exports no ``connect`` span; the statement keeps its span and point."""
    import sqlalchemy as sa

    telemetry = start(sampled)
    engine = sa.create_engine(sqlalchemy_url(driver.scheme))
    parent_tracer = trace.get_tracer("app")
    for case in ("first connect", "pooled connection"):
        telemetry.spans()
        before = telemetry.count()
        with parent_tracer.start_as_current_span("parent") as parent:
            with engine.connect() as c:
                c.execute(sa.text("SELECT 1")).fetchall()
        spans = [s for s in telemetry.spans() if s.name != "parent"]
        records = telemetry.records()
        _table("sqlalchemy", f"{driver} {case} sampled={sampled}", spans, records, telemetry.count() - before)
        assert telemetry.count() - before == 1
        assert records == []
        if sampled:
            assert [s.name for s in spans] == ["SELECT"], spans
            assert spans[0].parent.span_id == parent.get_span_context().span_id
        else:
            assert spans == []
    engine.dispose()


@every_driver
@sampled_or_not
def test_sv12_a_failed_sqlalchemy_connect_keeps_its_span_and_record(driver, sampled, start):
    """SV12: a suppressed connect span never hides a failure: a refused connect has one ERROR span and one record."""
    import sqlalchemy as sa

    telemetry = start(sampled)
    url = sa.make_url(sqlalchemy_url(driver.scheme)).set(host="127.0.0.1", port=_refused_port())
    engine = sa.create_engine(url)
    with trace.get_tracer("app").start_as_current_span("parent") as parent:
        with pytest.raises(sa.exc.OperationalError):
            engine.connect()
    spans = [s for s in telemetry.spans() if s.name != "parent"]
    records = telemetry.records()
    _table("sqlalchemy", f"{driver} refused connect sampled={sampled}", spans, records, telemetry.count())
    assert len(records) == 1, records
    record, context = records[0]
    assert record.levelname == "ERROR" and context.trace_id == parent.get_span_context().trace_id
    assert context.span_id != parent.get_span_context().span_id, "the record names the connect span"
    assert record.__dict__.get("db.system.name") == driver.system
    assert telemetry.count() == 0, "a connect has no duration point"
    if not sampled:
        assert spans == []
        return
    assert [s.name for s in spans] == ["connect"], spans
    span = spans[0]
    assert span.kind is SpanKind.CLIENT and span.status.status_code.name == "ERROR"
    assert span.attributes["error.type"] and span.attributes["db.system.name"] == driver.system
    assert [e.name for e in span.events] == ["exception"]
    assert span.parent.span_id == parent.get_span_context().span_id
    assert (context.span_id, context.trace_id) == (span.context.span_id, span.context.trace_id)
    assert span.start_time <= span.end_time
    engine.dispose()


@every_driver
@sampled_or_not
def test_sv12_a_failed_sqlalchemy_statement_and_fetch_keep_their_span(driver, sampled, start):
    """SV12: a failed statement or fetch has its own ERROR span (no connect span) and one record."""
    import sqlalchemy as sa

    telemetry = start(sampled)
    engine = sa.create_engine(sqlalchemy_url(driver.scheme))
    with engine.connect() as c:
        c.execute(sa.text("SELECT 1"))
    telemetry.spans()
    before = telemetry.count()
    with engine.connect() as c, pytest.raises(sa.exc.DBAPIError):
        c.execute(sa.text("SELECT * FROM no_such_table_sm15"))
    spans, records = telemetry.spans(), telemetry.records()
    _table("sqlalchemy", f"{driver} failed statement sampled={sampled}", spans, records, telemetry.count() - before)
    assert len(records) == 1 and telemetry.count() - before == 1
    if sampled:
        assert [(s.name, s.status.status_code.name) for s in spans] == [("SELECT no_such_table_sm15", "ERROR")], spans
    else:
        assert spans == []
    engine.dispose()


@pytest.mark.parametrize("scheme", ["postgresql+asyncpg", "mysql+aiomysql"])
def test_sv12_the_asyncio_engine_follows_the_same_rule(scheme, start):
    """SV12: ``AsyncEngine.connect()`` runs ``Engine.connect`` in a greenlet: no span on success, one on failure."""
    import asyncio

    import sqlalchemy as sa

    telemetry = start()
    from sqlalchemy.ext.asyncio import create_async_engine  # after instrument_sql(): the wrapped function
    refused = sa.make_url(sqlalchemy_url(scheme)).set(host="127.0.0.1", port=_refused_port())

    async def run():
        engine = create_async_engine(sqlalchemy_url(scheme))
        async with engine.connect() as c:
            await c.execute(sa.text("SELECT 1"))
        await engine.dispose()
        failing = create_async_engine(refused)
        with pytest.raises((sa.exc.OperationalError, sa.exc.InterfaceError, OSError)):
            async with failing.connect():
                pass
        await failing.dispose()

    with trace.get_tracer("app").start_as_current_span("parent") as parent:
        asyncio.run(run())
    spans = [s for s in telemetry.spans() if s.name != "parent"]
    records = telemetry.records()
    _table("sqlalchemy", f"{scheme} success then refused connect", spans, records, telemetry.count())
    assert [(s.name, s.status.status_code.name) for s in spans] == [("SELECT", "UNSET"), ("connect", "ERROR")], spans
    assert all(s.parent.span_id == parent.get_span_context().span_id for s in spans)
    assert len(records) == 1 and records[0][1].span_id == spans[1].context.span_id


def test_sv12_an_application_connect_span_with_db_system_is_kept(start):
    """SV12: the rule is keyed on the helper's SQLAlchemy tracer, not on a span's name or attributes."""
    telemetry = start()
    with trace.get_tracer("app").start_as_current_span(
            "connect", kind=SpanKind.CLIENT, attributes={"db.system.name": "postgresql"}):
        pass
    assert [s.name for s in telemetry.spans()] == ["connect"]


def test_sv12_the_pending_connect_leaves_no_state(start):
    """SV12: a suppressed connect is gone once the call returns: nothing current, no list of suppressed spans."""
    import gc

    import sqlalchemy as sa

    from staffops_otel_helper import _db_status

    telemetry = start()
    engine = sa.create_engine("sqlite://")
    for _ in range(3):
        with engine.connect() as c:
            assert not trace.get_current_span().get_span_context().is_valid, "no span is current after connect"
            c.execute(sa.text("SELECT 1"))
    assert [s.name for s in telemetry.spans()] == ["SELECT"] * 3
    gc.collect()
    assert not [o for o in gc.get_objects() if isinstance(o, _db_status._PendingConnect)]
    engine.dispose()


def test_sv12_a_helper_failure_on_a_failed_connect_is_contained(start, monkeypatch, caplog):
    """SV12: when the real span of a failed connect cannot be started, the application still gets its error."""
    import sqlalchemy as sa

    from staffops_otel_helper import _db_status, _diag

    start()
    monkeypatch.setattr(_diag, "_emitted", set())
    original = _db_status._ErrorDescriptionDroppingTracer.start_span

    def broken(self, *args, **kwargs):
        if kwargs.get("name") == "connect":
            raise RuntimeError("sm15-broken")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(_db_status._ErrorDescriptionDroppingTracer, "start_span", broken)
    engine = sa.create_engine("sqlite:////nonexistent-sm15/x.db")
    with caplog.at_level("WARNING", logger="staffops_otel_helper"), pytest.raises(sa.exc.OperationalError):
        engine.connect()
    assert any("failed SQLAlchemy connect may have no span" in r.getMessage() for r in caplog.records)
    assert not any("sm15-broken" in r.getMessage() for r in caplog.records), "never the exception's text"


# ── redis-py ─────────────────────────────────────────────────────────────────


@pytest.fixture
def redis_telemetry(clean, monkeypatch):
    from sm8_support import Telemetry

    redis = module("redis")
    if not os.environ.get("REDIS_TEST_URL"):
        if os.environ.get("SQL_TEST_REQUIRE") == "1":
            pytest.fail("REDIS_TEST_URL is not set")
        pytest.skip("REDIS_TEST_URL is not set")
    from opentelemetry.instrumentation.redis import RedisInstrumentor

    from staffops_otel_helper._db_status import clear_wrapped
    from staffops_otel_helper.ext.redis import instrument_redis

    telemetry = Telemetry()
    assert instrument_redis() is True
    yield redis, telemetry
    telemetry.close()
    RedisInstrumentor().uninstrument()
    clear_wrapped(RedisInstrumentor())


def test_sv12_redis_calls_success_failure_and_retry(redis_telemetry):
    """SV12: one CLIENT span per redis-py call, including the retries redis-py makes inside ``execute_command``."""
    redis, telemetry = redis_telemetry
    from redis.backoff import NoBackoff
    from redis.exceptions import ConnectionError as RedisConnectionError
    from redis.retry import Retry

    url = os.environ["REDIS_TEST_URL"]
    client = redis.Redis.from_url(url, retry=Retry(NoBackoff(), 2), retry_on_error=[RedisConnectionError])
    admin = redis.Redis.from_url(url)
    try:
        client.set("sm15-list-x", "v")
        client.delete("sm15-list")
        client.lpush("sm15-list", "x")
        telemetry.spans()
        telemetry.records()

        def measure(case, call, fails):
            raised = None
            try:
                call()
            except Exception as e:  # noqa: BLE001
                raised = e
            assert (raised is not None) == fails, raised
            spans, records = _client_spans(telemetry), telemetry.records()
            _table("redis", case, spans, records)
            return spans, records

        spans, records = measure("warm call", lambda: client.get("sm15-list-x"), False)
        assert [s.name for s in spans] == ["GET"] and records == []

        spans, records = measure("failed call (WRONGTYPE)", lambda: client.get("sm15-list"), True)
        assert [(s.name, s.status.status_code.name) for s in spans] == [("GET", "ERROR")] and len(records) == 1

        # The server closes the client's pooled connection: the next call fails once on it and is retried.
        client_id = client.client_id()
        admin.client_kill_filter(_id=client_id)
        telemetry.spans()
        spans, records = measure("retried call (connection killed)", lambda: client.get("sm15-list-x"), False)
        assert [s.name for s in spans] == ["GET"] and records == []
        assert client.client_id() != client_id, "the call ran on a new connection"
        telemetry.spans()

        refused = redis.Redis(host="127.0.0.1", port=_refused_port(), retry=Retry(NoBackoff(), 2),
                              retry_on_error=[RedisConnectionError])
        spans, records = measure("refused connection, two retries", lambda: refused.get("k"), True)
        assert [(s.name, s.status.status_code.name) for s in spans] == [("GET", "ERROR")] and len(records) == 1
        assert spans[0].attributes["error.type"]
    finally:
        client.close()
        admin.close()
