"""Raw DB-API drivers of the ``[sql]`` extra on real databases (specs/semconv-v1.45 SV7, SV-D8, task SM8).

PyMySQL, mysqlclient, psycopg2 and psycopg 3 (sync and async): the spans, the
duration metric and the failure records of the SQLAlchemy path, one span and
one point per API call with and without SQLAlchemy on top, and objects that
behave as the driver's own.
"""

from __future__ import annotations

import asyncio
import gc
import inspect
import logging
import threading

import pytest
from opentelemetry import context, metrics, trace
from opentelemetry.trace import NonRecordingSpan, SpanContext, SpanKind, StatusCode, TraceFlags

from sm8_support import (
    DRIVERS,
    DURATION,
    PASSWORD,
    clean,  # noqa: F401 - fixture
    database,
    every_driver,
    every_value,
    instrumentation_of,
    module,
    requested_scopes,  # noqa: F401 - fixture
    restore_drivers,
    sqlalchemy_url,
    start,  # noqa: F401 - fixture
)

sampled_or_not = pytest.mark.parametrize("sampled", [True, False], ids=["sampled", "unsampled"])
P = pytest.param


def _labels(driver, **extra):
    db = database(driver.kind)
    return {"db.system.name": driver.system, "db.system": driver.system, "db.namespace": db["database"],
            "db.name": db["database"], "server.address": db["host"], "server.port": db["port"], **extra}


# ── one call ────────────────────────────────────────────────────────────────


@every_driver
def test_a_statement_has_one_span_and_one_point(driver, start):
    """SV7: a raw driver statement gives one CLIENT span and one duration point."""
    telemetry = start()
    connection = driver.connect()
    cursor = connection.cursor()
    cursor.execute("SELECT %s", ("bound-secret",))
    assert cursor.fetchone() == ("bound-secret",)
    (span,) = telemetry.spans()
    assert (span.name, span.kind, span.status.status_code) == ("SELECT", SpanKind.CLIENT, StatusCode.UNSET)
    assert dict(span.attributes) == _labels(driver, **{
        "db.query.text": "SELECT %s", "db.statement": "SELECT %s", "db.query.summary": "SELECT",
        "db.user": database(driver.kind)["user"]})
    assert list(span.events) == [] and PASSWORD not in every_value(span)
    assert telemetry.points() == [(_labels(driver), 1, "StaffOps.OtelHelper.Sql")]
    assert telemetry.points("db.client.response.returned_rows") == []
    assert telemetry.records() == []
    connection.close()


@sampled_or_not
@every_driver
def test_a_failure_has_its_code_and_one_record(driver, sampled, start):
    telemetry = start(sampled)
    cursor = driver.connect().cursor()
    statement, code = driver.duplicate
    with pytest.raises(driver.module.Error) as caught:
        cursor.execute(statement, ("bound-secret",))
    error = {"error.type": code, "db.response.status_code": code}
    assert telemetry.points() == [(_labels(driver, **error), 1, "StaffOps.OtelHelper.Sql")]
    ((record, ctx),) = telemetry.records()
    assert record.getMessage() == str(caught.value)
    kind = type(caught.value)
    assert getattr(record, "exception.type") == f"{kind.__module__}.{kind.__qualname__}"
    assert {k: getattr(record, k) for k in ("db.system.name", *error)} == {"db.system.name": driver.system, **error}
    stack = getattr(record, "exception.stacktrace")
    assert "test_a_failure_has_its_code_and_one_record" in stack, "the application's frame"
    assert "staffops_otel_helper/" not in stack and "/opentelemetry/" not in stack
    assert ctx.is_valid
    spans = telemetry.spans()
    if not sampled:
        assert spans == []
        return
    (span,) = spans
    assert (span.context.trace_id, span.context.span_id) == (ctx.trace_id, ctx.span_id)
    assert span.status.status_code is StatusCode.ERROR and span.status.description is None
    assert {k: span.attributes[k] for k in error} == error
    assert [(e.name, dict(e.attributes)) for e in span.events] == [
        ("exception", {"exception.type": getattr(record, "exception.type")})]
    assert "bound-secret" not in every_value(span) and str(caught.value) not in every_value(span)


@sampled_or_not
@every_driver
def test_labels_equal_the_sqlalchemy_ones(driver, sampled, start, monkeypatch):
    """S5: the same statements through the driver and through SQLAlchemy, in each opt-in mode."""
    import sqlalchemy as sa

    def statements(execute):
        execute("SELECT 1")
        with pytest.raises(Exception):  # noqa: B017 - the driver's or SQLAlchemy's
            execute("SELECT * FROM no_such_table_sm8")

    for mode in ("", "http", "database", "http,database/dup"):
        monkeypatch.setenv("OTEL_SEMCONV_STABILITY_OPT_IN", mode)
        from opentelemetry.instrumentation._semconv import _OpenTelemetrySemanticConventionStability as stability
        from conftest import _reset_otel_globals
        from staffops_otel_helper import _sql_metrics

        seen = {}
        for path in ("driver", "sqlalchemy"):
            restore_drivers()
            monkeypatch.setattr(stability, "_initialized", False)
            monkeypatch.setattr(_sql_metrics, "_legacy", [None])
            _reset_otel_globals()
            telemetry = start(sampled)
            if path == "driver":
                statements(lambda text: driver.connect().cursor().execute(text))
            else:
                engine = sa.create_engine(sqlalchemy_url(driver.scheme))
                with engine.connect() as c:
                    statements(lambda text: c.execute(sa.text(text)))
                engine.dispose()
            assert telemetry.count() == 2, (mode, path)
            seen[path] = sorted(telemetry.points(), key=repr)
        assert seen["driver"] == seen["sqlalchemy"], mode
        assert all("db.operation.name" not in labels for labels, _, _ in seen["driver"])
        assert all(("db.system" in labels) == (mode != "database") for labels, _, _ in seen["driver"]), mode


# ── counts ──────────────────────────────────────────────────────────────────


def _calls(driver, connection):
    """Every cursor API call of the driver that is one operation, as (label, callable)."""
    cursor = connection.cursor()
    calls = [
        ("execute", lambda: cursor.execute("SELECT 1")),
        ("execute args", lambda: cursor.execute("SELECT %s", (1,))),
        ("execute keyword", lambda: cursor.execute(query="SELECT 1")),
        ("executemany", lambda: cursor.executemany("INSERT INTO sm8_t VALUES (%s)", [(1,), (2,), (3,)])),
        ("failure", lambda: cursor.execute("SELECT * FROM no_such_table_sm8")),
        ("comment only", lambda: cursor.execute("/* ping */")),
    ]
    if driver.name != "psycopg":
        calls.append(("callproc", lambda: connection.cursor().callproc("sm8_p", (1,))))
    if driver.name == "psycopg2":
        from psycopg2 import extras

        calls += [("cursor(cursor_factory=)", lambda: connection.cursor(
            cursor_factory=extras.RealDictCursor).execute("SELECT 1")),
            ("cursor(None, factory)", lambda: connection.cursor(None, extras.DictCursor).execute("SELECT 1")),
            ("execute_values", lambda: extras.execute_values(cursor, "INSERT INTO sm8_t VALUES %s", [(1,), (2,)])),
            ("named", lambda: connection.cursor("sm8", withhold=True).execute("SELECT 1"))]
    if driver.name == "psycopg":
        calls += [("connection.execute", lambda: connection.execute("SELECT 1")),
                  ("named", lambda: connection.cursor("sm8", withhold=True).execute("SELECT 1"))]
    if driver.kind == "mysql":
        cursors = module(f"{driver.name}.cursors")
        calls += [("SSCursor", lambda: _drain(connection.cursor(cursors.SSCursor))),
                  ("DictCursor", lambda: connection.cursor(cursors.DictCursor).execute("SELECT 1"))]
    return calls


def _drain(cursor):
    cursor.execute("SELECT 1")
    cursor.fetchall()
    cursor.close()


def _prepare(driver, connection):
    cursor = connection.cursor()
    cursor.execute("DROP TABLE IF EXISTS sm8_t")
    cursor.execute("CREATE TABLE sm8_t (v integer)")
    if driver.kind == "postgres":
        cursor.execute("CREATE OR REPLACE FUNCTION sm8_p(integer) RETURNS integer AS 'SELECT $1' LANGUAGE sql")
    else:
        cursor.execute("DROP PROCEDURE IF EXISTS sm8_p")
        cursor.execute("CREATE PROCEDURE sm8_p(IN a integer) SELECT a")
    cursor.close()


@sampled_or_not
@every_driver
def test_every_api_call_has_exactly_one_point(driver, sampled, start):
    telemetry = start(sampled)
    connection = driver.connect()
    _prepare(driver, connection)
    telemetry.spans()
    seen = {}
    for label, call in _calls(driver, connection):
        before = telemetry.count()
        try:
            call()
        except driver.module.Error:
            assert label in ("failure", "comment only"), label
        seen[label] = (telemetry.count() - before, len(telemetry.spans()))
    assert seen == {label: (1, 1 if sampled else 0) for label in seen}


@every_driver
def test_the_point_is_measured_in_the_span_context(driver, start, monkeypatch):
    from staffops_otel_helper import _sql_metrics

    contexts = []

    class Histogram:
        def record(self, amount, attributes=None, context=None):
            contexts.append(trace.get_current_span(context).get_span_context().span_id)

    telemetry = start()
    monkeypatch.setattr(_sql_metrics, "_histogram", Histogram)
    driver.connect().cursor().execute("SELECT 1")
    assert contexts == [s.context.span_id for s in telemetry.spans()]


# ── values never leave through the text ─────────────────────────────────────


@pytest.mark.parametrize("name", ["psycopg2", "psycopg"])
def test_composed_statements_keep_names_and_lose_literals(name, start):
    driver = next(d for d in DRIVERS if d.name == name)
    sql = module(f"{name}.sql")
    telemetry = start()
    connection = driver.connect()
    cursor = connection.cursor()
    cursor.execute(sql.SQL("SELECT {} AS {}, {}").format(
        sql.Literal("literal-secret"), sql.Identifier("col"), sql.Placeholder()), (1,))
    cursor.execute(sql.SQL("SELECT 1"))
    composed, plain = telemetry.spans()
    assert composed.attributes["db.query.text"] == 'SELECT ? AS "col", %s'
    assert "literal-secret" not in every_value(composed)
    assert plain.attributes["db.query.text"] == "SELECT 1"


def test_client_side_merged_statements_have_a_summary_and_no_text(start):
    """psycopg2 ``execute_values``, ``execute_batch`` and ``mogrify`` send ``bytes`` that hold the values."""
    driver = next(d for d in DRIVERS if d.name == "psycopg2")
    from psycopg2 import extras

    telemetry = start()
    cursor = driver.connect().cursor()
    cursor.execute("CREATE TEMP TABLE sm8_v (v text)")
    telemetry.spans()
    extras.execute_values(cursor, "INSERT INTO sm8_v VALUES %s", [("row-secret",)])
    extras.execute_batch(cursor, "INSERT INTO sm8_v VALUES (%s)", [("row-secret",)])
    cursor.execute(cursor.mogrify("INSERT INTO sm8_v VALUES (%s)", ("row-secret",)))
    spans = telemetry.spans()
    assert [s.name for s in spans] == ["INSERT sm8_v"] * 3
    assert all("db.query.text" not in s.attributes and "db.statement" not in s.attributes for s in spans)
    assert "row-secret" not in "".join(map(every_value, spans))


@every_driver
def test_callproc_is_named_after_the_procedure(driver, start):
    if driver.name == "psycopg":
        assert not hasattr(start() and driver.connect().cursor(), "callproc"), "psycopg 3 has none"
        return
    telemetry = start()
    connection = driver.connect()
    _prepare(driver, connection)
    telemetry.spans()
    connection.cursor().callproc("sm8_p", (4711,))
    (span,) = telemetry.spans()
    assert span.name == "CALL sm8_p" and span.attributes["db.stored_procedure.name"] == "sm8_p"
    assert "db.query.text" not in span.attributes and "4711" not in every_value(span)


# ── a value the converters reject is not a database failure ─────────────────


@sampled_or_not
@pytest.mark.parametrize("name", ["pymysql", "MySQLdb"])
def test_a_rejected_row_value_is_no_database_failure(name, sampled, start):
    driver = next(d for d in DRIVERS if d.name == name)
    telemetry = start(sampled)
    raised = []

    def reject(value):
        raised.append(ValueError(f"cannot convert {value!r}"))
        raise raised[-1]

    field = module(f"{name}.constants.FIELD_TYPE")
    converters = dict(module(f"{name}.converters").conversions)
    converters[field.LONGLONG] = reject
    connection = driver.connect(conv=converters)
    with pytest.raises(ValueError) as caught:
        connection.cursor().execute("SELECT 40000 + 711")
    assert caught.value is raised[0] and caught.value.__context__ is None
    assert telemetry.points() == [(_labels(driver), 1, "StaffOps.OtelHelper.Sql")]
    assert telemetry.records() == []
    for span in telemetry.spans():
        assert span.status.status_code is StatusCode.UNSET and "40711" not in every_value(span)


def test_an_error_before_the_server_answers_is_a_failure(start):
    """Only the row conversion functions count: a wrong parameter list, an interrupt of the application."""
    driver = next(d for d in DRIVERS if d.name == "pymysql")
    telemetry = start()
    with pytest.raises((TypeError, driver.module.ProgrammingError)):  # by PyMySQL version
        driver.connect().cursor().execute("SELECT %s", (1, 2))
    (span,) = telemetry.spans()
    assert span.status.status_code is StatusCode.ERROR and span.attributes["error.type"] == "_OTHER"
    assert len(telemetry.records()) == 1


def _rejecting(name, raised=None):
    """Converters of ``name`` that reject a BIGINT (``SELECT 40000 + 711``)."""
    def reject(value):
        error = ValueError(f"cannot convert {value!r}")
        if raised is not None:
            raised.append(error)
        raise error

    converters = dict(module(f"{name}.converters").conversions)
    converters[module(f"{name}.constants.FIELD_TYPE").LONGLONG] = reject
    return converters


def _failed_without_the_value(telemetry, driver, sampled):
    """One failed call whose record names the type and no text of the exception."""
    assert [(labels.get("error.type"), n) for labels, n, _ in telemetry.points() if "error.type" in labels] == [
        ("_OTHER", 1)]
    ((record, _),) = telemetry.records()
    assert record.getMessage() == "a row value could not be converted before the call was complete"
    assert getattr(record, "exception.type") == "ValueError" and not hasattr(record, "exception.message")
    assert getattr(record, "error.type") == "_OTHER" and getattr(record, "db.system.name") == driver.system
    assert "test_sm8_dbapi.py" in getattr(record, "exception.stacktrace")
    assert "40711" not in repr(vars(record))
    spans = [s for s in telemetry.spans() if s.name != "connect"]
    assert [(s.status.status_code, s.attributes["error.type"]) for s in spans] == (
        [(StatusCode.ERROR, "_OTHER")] if sampled else [])
    assert "40711" not in "".join(map(every_value, spans))


@sampled_or_not
@pytest.mark.parametrize("name", ["pymysql", "MySQLdb"])
def test_a_statement_that_was_never_sent_is_a_failure(name, sampled, start):
    """``execute`` reads leftover results first (PyMySQL; mysqlclient before 2.2 or so)."""
    if name == "MySQLdb" and hasattr(module("MySQLdb.cursors").BaseCursor, "_discard"):
        pytest.skip("this mysqlclient discards leftover results without converting them")
    driver = next(d for d in DRIVERS if d.name == name)
    telemetry = start(sampled)
    flag = module(f"{name}.constants.CLIENT").MULTI_STATEMENTS
    cursor = driver.connect(conv=_rejecting(name), client_flag=flag).cursor()
    cursor.execute("SELECT 'a'; SELECT 40000 + 711")
    telemetry.spans()
    with pytest.raises(ValueError):
        cursor.execute("INSERT INTO no_such_table_sm8 VALUES (1)")
    _failed_without_the_value(telemetry, driver, sampled)


@sampled_or_not
@pytest.mark.parametrize("name", ["pymysql", "MySQLdb"])
def test_executemany_stopped_by_a_row_value_is_a_failure(name, sampled, start):
    driver = next(d for d in DRIVERS if d.name == name)
    telemetry = start(sampled)
    with pytest.raises(ValueError):
        driver.connect(conv=_rejecting(name)).cursor().executemany("SELECT %s + 711", [(40000,), (1,), (2,)])
    _failed_without_the_value(telemetry, driver, sampled)


def test_an_executemany_of_the_application_stopped_by_a_row_value_is_a_failure(start):
    """The loop is in the cursor class: the driver's own ``executemany`` is not in the traceback."""
    driver = DRIVERS[0]

    class Own(module("pymysql.cursors").Cursor):
        def executemany(self, query, rows):
            for row in rows:
                self.execute(query, row)

    telemetry = start()
    with pytest.raises(ValueError):
        driver.connect(conv=_rejecting("pymysql")).cursor(Own).executemany("SELECT %s + 711", [(40000,), (1,)])
    _failed_without_the_value(telemetry, driver, True)


def _engine_with(driver, converters):
    """An engine whose connections use ``converters`` after the dialect's own first connect."""
    import sqlalchemy as sa

    engine = sa.create_engine(sqlalchemy_url(driver.scheme), poolclass=sa.pool.NullPool)
    with engine.connect():
        pass

    @sa.event.listens_for(engine, "do_connect")
    def with_converters(dialect, record, cargs, cparams):
        cparams["conv"] = converters

    return engine


def _run_and_drop(engine, statement, parameters=None):
    """Run on a connection that is closed, not returned: PyMySQL is out of step after a converter raised."""
    connection = engine.connect()
    try:
        connection.exec_driver_sql(statement, parameters)
    finally:
        connection.invalidate()
        connection.close()


@sampled_or_not
@pytest.mark.parametrize("name", ["pymysql", "MySQLdb"])
def test_a_rejected_row_value_through_sqlalchemy(name, sampled, start):
    """The rule of the raw drivers (owner ruling of 2026-12-08)."""
    driver = next(d for d in DRIVERS if d.name == name)
    telemetry, raised = start(sampled), []
    engine = _engine_with(driver, _rejecting(name, raised))
    telemetry.spans()
    with pytest.raises(ValueError) as caught:
        _run_and_drop(engine, "SELECT 40000 + 711")
    assert caught.value is raised[0]
    assert telemetry.points() == [(_labels(driver), 1, "StaffOps.OtelHelper.Sql")] and telemetry.records() == []
    spans = [s for s in telemetry.spans() if s.name != "connect"]
    assert [s.status.status_code for s in spans] == ([StatusCode.UNSET] if sampled else [])
    assert all("error.type" not in s.attributes and "40711" not in every_value(s) for s in spans)


@sampled_or_not
@pytest.mark.parametrize("name", ["pymysql", "MySQLdb"])
def test_executemany_stopped_by_a_row_value_through_sqlalchemy(name, sampled, start):
    driver = next(d for d in DRIVERS if d.name == name)
    telemetry = start(sampled)
    engine = _engine_with(driver, _rejecting(name))
    telemetry.spans()
    with pytest.raises(ValueError):
        _run_and_drop(engine, "SELECT %s + 711", [(40000,), (1,)])
    _failed_without_the_value(telemetry, driver, sampled)


@sampled_or_not
def test_a_rejected_row_value_through_the_asyncio_engine(sampled, start):
    """SQLAlchemy's psycopg_async adapter fetches inside ``execute``; psycopg quotes the value in its DataError."""
    import sqlalchemy as sa

    telemetry = start(sampled)
    from sqlalchemy.ext.asyncio import create_async_engine

    async def run():
        engine = create_async_engine(sqlalchemy_url("postgresql+psycopg_async"))
        async with engine.connect() as c:
            with pytest.raises(sa.exc.DataError, match="10000-01-01"):
                await c.execute(sa.text("SELECT DATE '9999-12-31' + 1"))
            await c.rollback()
            with pytest.raises(sa.exc.DBAPIError):
                await c.execute(sa.text("SELECT 1 / 0"))
        await engine.dispose()

    asyncio.run(run())
    assert sorted((labels.get("error.type", ""), n) for labels, n, _ in telemetry.points()) == [("", 1), ("22012", 1)]
    ((record, _),) = telemetry.records()
    assert getattr(record, "error.type") == "22012"
    spans = [s for s in telemetry.spans() if s.name != "connect"]
    assert [s.status.status_code for s in spans] == ([StatusCode.UNSET, StatusCode.ERROR] if sampled else [])


@sampled_or_not
@pytest.mark.parametrize("error", [SystemExit(1), KeyError(1146), type("SoftTimeLimit", (Exception,), {})(1146)],
                         ids=["SystemExit", "KeyError", "SoftTimeLimit"])
def test_only_driver_errors_have_a_code_through_sqlalchemy(error, sampled, start):
    import sqlalchemy as sa

    driver = DRIVERS[0]
    telemetry = start(sampled)
    engine = sa.create_engine(sqlalchemy_url(driver.scheme))
    with engine.connect():
        pass
    telemetry.spans()

    @sa.event.listens_for(engine, "do_execute")
    def interrupted(cursor, statement, parameters, ctx):
        raise error

    with pytest.raises(type(error)), engine.connect() as c:
        c.execute(sa.text("SELECT 1"))
    assert [labels["error.type"] for labels, _, _ in telemetry.points()] == ["_OTHER"]
    records = telemetry.records()
    assert [getattr(r, "error.type") for r, _ in records] == ([] if isinstance(error, SystemExit) else ["_OTHER"])
    assert [s.attributes["error.type"] for s in telemetry.spans() if s.name != "connect"] == (
        ["_OTHER"] if sampled else [])
    engine.dispose()


@sampled_or_not
def test_an_application_error_while_connecting_has_no_code(sampled, start):
    import sqlalchemy as sa

    telemetry = start(sampled)

    def creator():
        raise type("NoCredentials", (Exception,), {})(1146)

    engine = sa.create_engine("mysql+pymysql://", creator=creator)
    with pytest.raises(Exception, match="1146"):
        engine.connect()
    ((record, _),) = telemetry.records()
    assert getattr(record, "error.type") == "_OTHER"
    assert [s.attributes["error.type"] for s in telemetry.spans()] == (["_OTHER"] if sampled else [])


@pytest.mark.parametrize("sampled", [True, False], ids=["sampled", "unsampled"])
@pytest.mark.parametrize("name, converters", [("aiomysql", "pymysql"), ("asyncmy", "asyncmy")])
def test_a_rejected_row_value_through_the_asyncio_mysql_drivers(name, converters, sampled, start):
    """Not instrumented raw: they run under SQLAlchemy, whose spans follow the same rule."""
    import sqlalchemy as sa

    module(name)
    telemetry = start(sampled)
    from sqlalchemy.ext.asyncio import create_async_engine

    async def failing(engine, statement, parameters):
        connection = await engine.connect()
        with pytest.raises(ValueError):
            await connection.exec_driver_sql(statement, parameters)
        await connection.invalidate()  # the driver is out of step after a converter raised
        await connection.close()

    async def run():
        engine = create_async_engine(sqlalchemy_url(f"mysql+{name}"), poolclass=sa.pool.NullPool)
        async with engine.connect():
            pass

        @sa.event.listens_for(engine.sync_engine, "do_connect")
        def with_converters(dialect, record, cargs, cparams):
            cparams["conv"] = {**module(f"{converters}.converters").conversions, **_rejecting("pymysql")}

        await failing(engine, "SELECT 40000 + 711", ())
        assert telemetry.records() == [] and [labels for labels, _, _ in telemetry.points()] == [_labels(DRIVERS[0])]
        spans = [s for s in telemetry.spans() if s.name != "connect"]
        assert [s.status.status_code for s in spans] == ([StatusCode.UNSET] if sampled else [])
        assert "40711" not in "".join(map(every_value, spans))
        await failing(engine, "SELECT %s + 711", [(40000,), (1,)])

    asyncio.run(run())
    _failed_without_the_value(telemetry, DRIVERS[0], sampled)


@sampled_or_not
def test_a_rejected_row_value_and_a_lost_connection_through_asyncpg(sampled, start):
    import sqlalchemy as sa

    module("asyncpg")
    telemetry = start(sampled)
    from sqlalchemy.ext.asyncio import create_async_engine

    def reject(value):
        raise ValueError(f"cannot convert {value!r}")

    async def run():
        engine = create_async_engine(sqlalchemy_url("postgresql+asyncpg"))
        async with engine.connect() as c:
            raw = await c.get_raw_connection()
            await raw.driver_connection.set_type_codec("int8", encoder=str, decoder=reject, schema="pg_catalog")
            with pytest.raises(ValueError):
                await c.execute(sa.text("SELECT CAST(40711 AS bigint)"))
            await c.rollback()
            assert telemetry.records() == [] and telemetry.count() == 1
            with pytest.raises(sa.exc.DBAPIError):
                await c.execute(sa.text("SELECT pg_terminate_backend(pg_backend_pid())"))
        await engine.dispose()

    asyncio.run(run())
    assert len(telemetry.records()) == 1, "a connection error is a failure"
    spans = [s for s in telemetry.spans() if s.name != "connect"]
    assert [s.status.status_code for s in spans] == ([StatusCode.UNSET, StatusCode.ERROR] if sampled else [])
    assert all("40711" not in repr(dict(e.attributes)) for s in spans for e in s.events)


def test_asyncpg_connect_errors_keep_their_code(start):
    """SQLAlchemy lets asyncpg's own exception through ``connect()``."""
    module("asyncpg")
    telemetry = start()
    from sqlalchemy.ext.asyncio import create_async_engine

    async def run():
        engine = create_async_engine(sqlalchemy_url("postgresql+asyncpg").replace(PASSWORD, "wrong"))
        with pytest.raises(Exception, match="password authentication failed"):
            await engine.connect()

    asyncio.run(run())
    (span,) = telemetry.spans()
    assert span.attributes["error.type"] == span.attributes["db.response.status_code"] == "28P01"


@sampled_or_not
def test_a_replaced_connect_error_keeps_the_code_of_its_cause(sampled, start):
    import sqlalchemy as sa

    telemetry = start(sampled)
    engine = sa.create_engine(sqlalchemy_url("mysql+pymysql").replace(PASSWORD, "wrong"))
    sa.event.listen(engine, "handle_error", lambda ctx: RuntimeError("database unavailable"))
    with pytest.raises(RuntimeError):
        engine.connect()
    ((record, _),) = telemetry.records()
    assert getattr(record, "error.type") == "1045"
    assert [s.attributes["error.type"] for s in telemetry.spans()] == (["1045"] if sampled else [])


@sampled_or_not
def test_an_executemany_of_the_application_through_sqlalchemy_is_a_failure(sampled, start):
    """As raw: the loop is in the cursor class, so only SQLAlchemy knows that it is an executemany."""
    import sqlalchemy as sa

    driver = DRIVERS[0]

    class Own(module("pymysql.cursors").Cursor):
        def executemany(self, query, rows):
            for row in rows:
                self.execute(query, row)

    telemetry = start(sampled)
    engine = _engine_with(driver, _rejecting("pymysql"))
    sa.event.listen(engine, "do_connect", lambda d, r, cargs, cparams: cparams.update(cursorclass=Own))
    telemetry.spans()
    with pytest.raises(ValueError):
        _run_and_drop(engine, "SELECT %s + 711", [(40000,), (1,)])
    _failed_without_the_value(telemetry, driver, sampled)


def test_a_rejected_row_value_in_the_exception_chain(start):
    """A database call that fails while the application handles the rejected value."""
    driver = DRIVERS[0]
    telemetry = start()
    rows, other = driver.connect(conv=_rejecting("pymysql")).cursor(), driver.connect().cursor()
    try:
        rows.execute("SELECT 40000 + 711")
    except ValueError:
        with pytest.raises(driver.module.Error):
            other.execute("SELECT * FROM no_such_table_sm8")
    ((record, _),) = telemetry.records()
    stack = getattr(record, "exception.stacktrace")
    assert "40711" not in stack and "\nValueError\n" in stack and "in reject" in stack
    assert "During handling of the above exception" in stack and "no_such_table_sm8" in stack


@pytest.mark.parametrize("driver", [d for d in DRIVERS if d.kind == "postgres"], ids=repr)
def test_a_failure_without_a_host_in_the_url_has_the_address(driver, start):
    """The address comes from the cursor then, on a failed statement too (PostgreSQL only)."""
    import sqlalchemy as sa

    db = database("postgres")
    telemetry = start()
    engine = sa.create_engine(f"{driver.scheme}://{db['user']}:{db['password']}@/{db['database']}?host={db['host']}")
    with engine.connect() as c:
        c.execute(sa.text("SELECT 1"))
        with pytest.raises(sa.exc.DBAPIError):
            c.execute(sa.text("SELECT * FROM no_such_table_sm8"))
    assert sorted((p[0]["server.address"], p[0]["server.port"], p[0].get("error.type", ""))
                  for p in telemetry.points()) == [(db["host"], 5432, ""), (db["host"], 5432, "42P01")]
    engine.dispose()


@sampled_or_not
@pytest.mark.parametrize("driver", [d for d in DRIVERS if d.kind == "postgres"], ids=repr)
def test_a_failure_on_a_connection_the_driver_closed_has_its_point(driver, sampled, start, caplog):
    """psycopg 3 closes the connection of an interrupted statement when the server does not answer; its
    ``info`` then raises. The point keeps what the URL says."""
    import sqlalchemy as sa

    db = database("postgres")
    telemetry = start(sampled)
    engine = sa.create_engine(f"{driver.scheme}://{db['user']}:{db['password']}@/{db['database']}?host={db['host']}")
    with engine.connect():
        pass
    telemetry.spans()

    @sa.event.listens_for(engine, "do_execute")
    def closed(cursor, statement, parameters, ctx):
        cursor.connection.close()

    with engine.connect() as c, pytest.raises(sa.exc.DBAPIError):
        c.execute(sa.text("SELECT 1"))
    ((labels, count, _),) = telemetry.points()
    assert count == 1 and (labels["db.namespace"], labels["error.type"]) == (db["database"], "_OTHER")
    if driver.name == "psycopg":
        assert "server.address" not in labels and "server.port" not in labels
    spans = [s for s in telemetry.spans() if s.name != "connect"]
    assert len(telemetry.records()) == 1 and len(spans) == (1 if sampled else 0)
    assert "[OtelHelper]" not in caplog.text
    engine.dispose()


@every_driver
def test_a_raw_call_on_a_closed_connection_has_its_point_and_address(driver, start, caplog):
    """The raw path reads the address once, when the connection is made."""
    telemetry = start()
    connection = driver.connect()
    cursor = connection.cursor()
    connection.close()
    with pytest.raises(driver.module.Error):
        cursor.execute("SELECT 1")
    assert telemetry.points() == [(_labels(driver, **{"error.type": "_OTHER"}), 1, "StaffOps.OtelHelper.Sql")]
    assert len(telemetry.records()) == len(telemetry.spans()) == 1 and "[OtelHelper]" not in caplog.text


# ── SQLAlchemy on top ───────────────────────────────────────────────────────


@sampled_or_not
@every_driver
def test_sqlalchemy_statements_have_the_sqlalchemy_span_only(driver, sampled, requested_scopes, start):
    import sqlalchemy as sa

    telemetry = start(sampled)
    engine = sa.create_engine(sqlalchemy_url(driver.scheme), pool_pre_ping=True)
    table = sa.Table("sm8_sa", sa.MetaData(), sa.Column("id", sa.Integer, primary_key=True),
                     sa.Column("v", sa.String(50)))

    def measure(work):
        before = telemetry.count()
        work()
        spans = [s for s in telemetry.spans() if s.name != "connect"]
        return telemetry.count() - before, [instrumentation_of(s) for s in spans]

    def one(statement, *args, **options):
        def work():
            with engine.connect() as c:
                c.execution_options(**options).execute(statement, *args)
                c.commit()
        return work

    def failing():
        with engine.connect() as c, pytest.raises(sa.exc.DBAPIError):
            c.execute(sa.text("SELECT * FROM no_such_table_sm8"))

    def streamed():
        with engine.connect() as c:
            c.execution_options(stream_results=True).execute(sa.text("SELECT 1")).fetchall()

    expected = (1, ["sqlalchemy"] if sampled else [])
    one(sa.text("DROP TABLE IF EXISTS sm8_sa"))()  # the first connect, with the dialect's own queries
    telemetry.spans()
    assert measure(one(sa.text("CREATE TABLE sm8_sa (id integer primary key, v varchar(50))"))) == expected
    assert measure(one(sa.text("SELECT 1"))) == expected, "pre-ping included"
    assert measure(one(sa.insert(table), [{"id": i, "v": "x"} for i in range(1, 6)])) == expected
    assert measure(one(sa.insert(table).values(id=9, v="x"))) == expected
    assert measure(failing) == expected
    assert len(telemetry.records()) == 1, "one record per failure"
    assert measure(streamed) == expected

    def raw():
        connection = engine.raw_connection()
        connection.cursor().execute("SELECT 1")
        connection.close()

    name = {"MySQLdb": "mysqlclient"}.get(driver.name, driver.name)
    assert measure(raw) == (1, [name] if sampled else []), "nobody else sees a raw_connection() statement"
    engine.dispose()


@every_driver
def test_the_first_connect_has_no_driver_span(driver, start):
    import sqlalchemy as sa

    telemetry = start()
    engine = sa.create_engine(sqlalchemy_url(driver.scheme))
    with engine.connect():
        pass
    # No driver span; and since SM15 (SV12) no SQLAlchemy connect span either: it succeeded.
    assert [s.name for s in telemetry.spans()] == [] and telemetry.count() == 0
    engine.dispose()


@every_driver
def test_the_isolation_level_is_reset_without_driver_spans(driver, start):
    """MySQL's dialects set it with two statements on a raw cursor (a known gap: no public event
    surrounds them) and reset it before ``checkin``; PostgreSQL's drivers send nothing."""
    import sqlalchemy as sa

    telemetry = start()
    engine = sa.create_engine(sqlalchemy_url(driver.scheme))
    with engine.connect():
        pass
    telemetry.spans()
    connection = engine.connect().execution_options(isolation_level="READ COMMITTED")
    assert [s.name for s in telemetry.spans() if s.name != "connect"] == (
        ["SET", "COMMIT"] if driver.kind == "mysql" else [])
    connection.execute(sa.text("SELECT 1"))
    connection.connection.cursor().execute("SELECT 'raw'")
    assert len(telemetry.spans()) == 2, "a raw statement of the application is not silenced"
    before = telemetry.count()
    connection.close()
    assert telemetry.spans() == [] and telemetry.count() == before
    raw = engine.raw_connection()
    raw.cursor().execute("SELECT 1")
    assert len(telemetry.spans()) == 1, "traced again after the next checkout"
    raw.close()
    engine.dispose()


@every_driver
def test_a_connection_that_two_checkouts_share(driver, start):
    """StaticPool: returning one of them silences nothing of the other."""
    import sqlalchemy as sa

    telemetry = start()
    engine = sa.create_engine(sqlalchemy_url(driver.scheme), poolclass=sa.pool.StaticPool)
    first, second = engine.raw_connection(), engine.raw_connection()
    telemetry.spans()
    first.close()
    cursor = second.cursor()
    cursor.execute("SELECT 1")
    cursor.close()
    assert len(telemetry.spans()) == 1
    integration = _integration_of(second)
    assert (integration.checkouts, integration.in_pool) == (1, False)
    second.close()
    assert (integration.checkouts, integration.in_pool) == (0, True)
    engine.dispose()


def _integration_of(connection):
    raw = connection.driver_connection
    return getattr(raw, "_self_db_api_integration", None) or raw._staffops_integration


@every_driver
def test_the_checkout_count_does_not_drift(driver, start):
    """invalidate, detach and a raising reset listener: SQLAlchemy closes that connection."""
    import sqlalchemy as sa

    telemetry = start()
    engine = sa.create_engine(sqlalchemy_url(driver.scheme), pool_size=1, max_overflow=0)
    fail = []

    @sa.event.listens_for(engine, "reset")
    def reset(dbapi_connection, record, state):
        if fail:
            raise RuntimeError(fail.pop())

    for end in ("close", "invalidate", "detach", "reset", "close"):
        connection = engine.raw_connection()
        integration = _integration_of(connection)
        assert (integration.checkouts, integration.in_pool) == (1, False), end
        telemetry.spans()
        cursor = connection.cursor()
        cursor.execute("SELECT 1")
        cursor.close()
        assert len(telemetry.spans()) == 1, end
        if end == "reset":
            fail.append("listener")
        elif end != "close":
            getattr(connection, end)()
        connection.close()
        if end == "close":
            assert (integration.checkouts, integration.in_pool) == (0, True)
    engine.dispose()


@every_driver
def test_an_engine_sqlalchemy_does_not_trace_has_driver_spans(driver, start):
    import sqlalchemy as sa

    engine = sa.create_engine(sqlalchemy_url(driver.scheme), pool_pre_ping=True)  # before instrument_sql()
    telemetry = start()
    for _ in range(2):
        with engine.connect() as c:
            c.execute(sa.text("SELECT 1"))
    assert [s.attributes["db.query.text"] for s in telemetry.spans() if s.name != "connect"] == ["SELECT 1"] * 2
    assert telemetry.count() == 2
    engine.dispose()


def test_an_asyncio_engine_sqlalchemy_does_not_trace_has_driver_spans(start):
    import sqlalchemy as sa
    from sqlalchemy.ext.asyncio import create_async_engine

    async def run():
        engine = create_async_engine(sqlalchemy_url("postgresql+psycopg_async"), pool_pre_ping=True)
        for _ in range(2):
            async with engine.connect() as c:
                await c.execute(sa.text("SELECT 1"))
        await engine.dispose()

    telemetry = start()  # create_async_engine was imported before
    asyncio.run(run())
    assert [s.attributes["db.query.text"] for s in telemetry.spans() if s.name != "connect"] == ["SELECT 1"] * 2
    assert telemetry.count() == 2


@every_driver
def test_a_raising_listener_silences_nothing_else(driver, start):
    """The mark is on the cursor of the failed execution: later calls of the same context are traced."""
    import sqlalchemy as sa

    telemetry = start()
    engine = sa.create_engine(sqlalchemy_url(driver.scheme))

    @sa.event.listens_for(engine, "before_cursor_execute")
    def broken(conn, cursor, statement, parameters, ctx, executemany):
        raise RuntimeError("listener")

    with engine.connect() as c, pytest.raises(RuntimeError):
        c.execute(sa.text("SELECT 1"))
    telemetry.spans()
    before = telemetry.count()
    driver.connect().cursor().execute("SELECT 1")
    assert len(telemetry.spans()) == 1 and telemetry.count() == before + 1
    engine.dispose()


@sampled_or_not
def test_the_asyncio_engine_has_one_span_per_statement(sampled, requested_scopes, start):
    import sqlalchemy as sa

    telemetry = start(sampled)
    from sqlalchemy.ext.asyncio import create_async_engine

    async def run():
        engine = create_async_engine(sqlalchemy_url("postgresql+psycopg_async"), pool_pre_ping=True)

        async def one(i):
            async with engine.connect() as c:
                await c.execute(sa.text(f"SELECT {i}, pg_sleep(0.05)"))

        await one(0)
        await one(1)
        await asyncio.gather(*(one(i) for i in range(2, 5)))
        async with engine.connect() as c:
            async for _ in await c.stream(sa.text("SELECT 1")):
                pass
        await engine.dispose()

    asyncio.run(run())
    scopes = [instrumentation_of(s) for s in telemetry.spans() if s.name != "connect"]
    assert scopes == (["sqlalchemy"] * 6 if sampled else []) and telemetry.count() == 6


# ── psycopg async ───────────────────────────────────────────────────────────


def _dsn() -> dict:
    db = database("postgres")
    return {**{k: v for k, v in db.items() if k != "database"}, "dbname": db["database"], "autocommit": True}


@sampled_or_not
def test_async_calls_and_failures(sampled, start):
    psycopg = module("psycopg")
    telemetry = start(sampled)

    async def run():
        async with await psycopg.AsyncConnection.connect(**_dsn()) as connection:
            assert type(connection) is psycopg.AsyncConnection
            assert inspect.iscoroutinefunction(connection.cursor().execute)
            assert await (await connection.execute("SELECT 1")).fetchone() == (1,)
            async with connection.cursor("sm8", withhold=True) as named:
                await named.execute("SELECT 2")
                assert isinstance(named, psycopg.AsyncServerCursor) and await named.fetchall() == [(2,)]
            await connection.execute("CREATE TEMP TABLE sm8_a (v integer)")
            await connection.cursor().executemany("INSERT INTO sm8_a VALUES (%s)", [(1,), (2,)])
            with pytest.raises(psycopg.errors.InvalidTextRepresentation):
                await connection.execute("SELECT CAST(%s AS integer)", ("bound-secret",))

    asyncio.run(run())
    assert telemetry.count() == 5 and len(telemetry.spans()) == (5 if sampled else 0)
    ((record, _),) = telemetry.records()
    assert getattr(record, "error.type") == "22P02"
    assert "test_async_calls_and_failures" in getattr(record, "exception.stacktrace")


@sampled_or_not
def test_a_cancelled_statement_is_no_success(sampled, start):
    """contrib's dbapi counts it as a success; SQLAlchemy: ERROR, ``_OTHER``, no record."""
    psycopg = module("psycopg")
    telemetry = start(sampled)

    async def run():
        async with await psycopg.AsyncConnection.connect(**_dsn()) as connection:
            task = asyncio.create_task(connection.execute("SELECT pg_sleep(5)"))
            await asyncio.sleep(0.2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert (await (await connection.execute("SELECT 1")).fetchone()) == (1,)

    asyncio.run(run())
    assert sorted((labels.get("error.type"), n) for labels, n, _ in telemetry.points() if "error.type" in labels) == [
        ("_OTHER", 1)] and telemetry.count() == 2
    assert telemetry.records() == []
    if sampled:
        cancelled, after = telemetry.spans()
        assert cancelled.status.status_code is StatusCode.ERROR and cancelled.attributes["error.type"] == "_OTHER"
        assert after.status.status_code is StatusCode.UNSET


def test_concurrent_async_connections_do_not_mix(start):
    psycopg = module("psycopg")
    telemetry = start()

    async def one(i):
        tracer = trace.get_tracer("app")
        async with await psycopg.AsyncConnection.connect(**_dsn()) as connection:
            for _ in range(3):
                with tracer.start_as_current_span(f"app{i}"):
                    await connection.execute(f"SELECT pg_sleep(0.01), {i}")

    async def run():
        await asyncio.gather(*(one(i) for i in range(6)))

    asyncio.run(run())
    spans = telemetry.spans()
    parents = {s.context.span_id: s.name for s in spans if s.name.startswith("app")}
    driver = [s for s in spans if not s.name.startswith("app")]
    assert len(driver) == 18 and telemetry.count() == 18
    assert all(s.attributes["db.query.text"].endswith(parents[s.parent.span_id][3:]) for s in driver)


# ── what the application sees ───────────────────────────────────────────────


@pytest.mark.parametrize("name", ["pymysql", "MySQLdb"])
def test_mysql_objects_behave_as_the_drivers_own(name, start):
    driver = next(d for d in DRIVERS if d.name == name)
    cursors, connections = module(f"{name}.cursors"), module(f"{name}.connections")
    start()
    with driver.connect() as connection:
        assert isinstance(connection, connections.Connection)
        with connection.cursor(cursors.DictCursor) as cursor:
            assert isinstance(cursor, cursors.DictCursor)
            assert cursor.execute("SELECT 1 AS a UNION SELECT 2") == 2
            assert list(cursor) == [{"a": 1}, {"a": 2}]
            assert cursor.rowcount == 2 and cursor.description[0][0] == "a"
        cursor = connection.cursor()
        cursor.execute("SELECT 1")
        if hasattr(cursors.Cursor, "__next__"):
            assert next(cursor) == (1,)
        connection.cursorclass = cursors.DictCursor
        assert isinstance(connection.cursor(), cursors.DictCursor)

        class Swallowing(cursors.Cursor):
            def __exit__(self, *exc):
                return True

        with connection.cursor(Swallowing):
            raise RuntimeError("the cursor's __exit__ decides")


def test_psycopg2_factories_and_types(start):
    psycopg2 = module("psycopg2")
    driver = next(d for d in DRIVERS if d.name == "psycopg2")
    from psycopg2 import extensions, extras

    telemetry = start()

    def row(cursor):
        cursor.execute("SELECT 1 AS a")
        return cursor.fetchone()

    plain = driver.connect()
    assert isinstance(plain, extensions.connection) and plain.cursor_factory is None
    assert type(plain).__name__ == "connection" and type(plain.cursor()).__name__ == "cursor"
    assert row(plain.cursor()) == (1,)
    assert row(driver.connect(cursor_factory=extras.RealDictCursor).cursor()) == {"a": 1}
    assert row(plain.cursor(cursor_factory=extras.NamedTupleCursor)).a == 1
    assert row(driver.connect(connection_factory=extras.RealDictConnection).cursor()) == {"a": 1}, \
        "contrib returns tuples here"
    arguments = driver.arguments()
    dsn = " ".join(f"{k}={v}" for k, v in arguments.items())
    assert row(psycopg2.connect(dsn, None, extras.RealDictCursor).cursor()) == {"a": 1}, "contrib raises TypeError"
    assert row(psycopg2.connect(dsn, extras.DictConnection).cursor())["a"] == 1
    assert type(plain.cursor()) is type(driver.connect().cursor()), "one class per cursor class"
    with plain, plain.cursor() as cursor:
        assert row(cursor) == (1,)
        assert cursor.connection is plain
    assert len(telemetry.spans()) == telemetry.count() == 7
    # A factory that is no class (contrib: the connect call fails).
    made = []

    def factory(*args, **kwargs):
        made.append(1)
        return extras.RealDictCursor(*args, **kwargs)

    assert row(driver.connect(cursor_factory=factory).cursor()) == {"a": 1} and made == [1]
    assert row(driver.connect(connection_factory=lambda dsn, **kw: extensions.connection(dsn, **kw)).cursor()) == (1,)


def test_psycopg_factories_and_types(start):
    psycopg = module("psycopg")
    driver = next(d for d in DRIVERS if d.name == "psycopg")
    from psycopg.rows import dict_row

    telemetry = start()
    plain = driver.connect()
    assert type(plain) is psycopg.Connection and "psycopg.Cursor" in repr(plain.cursor())
    assert plain.execute("SELECT 1").fetchone() == (1,)
    assert driver.connect(row_factory=dict_row).execute("SELECT 1 AS a").fetchone() == {"a": 1}
    assert plain.cursor(row_factory=dict_row).execute("SELECT 1 AS a").fetchone() == {"a": 1}
    assert isinstance(driver.connect(cursor_factory=psycopg.ClientCursor).cursor(), psycopg.ClientCursor)

    class Own(psycopg.Connection):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.cursor_factory = psycopg.ClientCursor

    own = Own.connect(**driver.arguments())
    assert type(own) is Own and isinstance(own.cursor(), psycopg.ClientCursor), "contrib replaces it with Cursor"
    own.execute("SELECT %s", ("x",))
    with plain.cursor("sm8", withhold=True) as named:
        assert isinstance(named, psycopg.ServerCursor)
        assert named.execute("SELECT 1 UNION SELECT 2").fetchall() == [(1,), (2,)]
    assert telemetry.count() == 5
    with plain.cursor().copy("COPY (SELECT 1) TO STDOUT") as copy:
        assert list(copy.rows()) == [("1",)]
    assert list(plain.cursor().stream("SELECT 1")) == [(1,)]
    assert telemetry.count() == 5, "copy and stream are not PEP 249 calls: not traced, as in contrib"


def test_a_cursor_class_that_calls_itself_has_one_span(start):
    driver = next(d for d in DRIVERS if d.name == "psycopg2")
    from psycopg2 import extensions

    class Own(extensions.cursor):
        def executemany(self, query, rows):
            for row in rows:
                self.execute(query, row)

        def execute(self, query, args=None):
            try:
                return super().execute(query, args)
            except driver.module.Error:
                return super().execute("SELECT 'retried'")

    telemetry = start()
    cursor = driver.connect(cursor_factory=Own).cursor()
    cursor.executemany("SELECT %s", [(1,), (2,), (3,)])
    cursor.execute("SELECT * FROM no_such_table_sm8")
    assert cursor.fetchone() == ("retried",)
    spans = telemetry.spans()
    assert len(spans) == telemetry.count() == 2, "one span per API call, retries included"
    assert all(s.status.status_code is StatusCode.UNSET for s in spans) and telemetry.records() == []


def test_both_factories_that_are_no_class_are_warned(start, caplog):
    driver = next(d for d in DRIVERS if d.name == "psycopg2")
    from psycopg2 import extensions, extras

    start()
    with caplog.at_level(logging.WARNING, "staffops_otel_helper"):
        driver.connect(cursor_factory=lambda *a, **k: extras.DictCursor(*a, **k)).cursor()
        driver.connect(connection_factory=lambda dsn, **k: extensions.connection(dsn, **k))
    assert "psycopg2: the cursors of a cursor_factory are not traced" in caplog.text
    assert "psycopg2: the connections of a connection_factory are not traced" in caplog.text


@every_driver
def test_threads(driver, start):
    telemetry = start()
    errors = []

    def work():
        try:
            cursor = driver.connect().cursor()
            for _ in range(20):
                cursor.execute("SELECT 1")
                cursor.fetchall()
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=work) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == [] and telemetry.count() == 120 and len(telemetry.spans()) == 120


# ── addresses ───────────────────────────────────────────────────────────────


def test_mysqlclient_labels_from_positional_arguments(start):
    """Before its late 2.2 releases the connection has no host, user or database."""
    MySQLdb = module("MySQLdb")
    db = database("mysql")
    telemetry = start()
    MySQLdb.connect(db["host"], db["user"], db["password"], db["database"], db["port"]).cursor().execute("SELECT 1")
    (labels, _, _), = telemetry.points()
    assert (labels["server.address"], labels["server.port"], labels["db.namespace"]) == (
        db["host"], db["port"], db["database"])
    (span,) = telemetry.spans()
    assert span.attributes["db.user"] == db["user"] and PASSWORD not in every_value(span)


# ── order, uninstrument ─────────────────────────────────────────────────────


@every_driver
def test_the_application_instrumented_first(driver, start, caplog, monkeypatch):
    telemetry = start(instrument=False)
    instrumentor = driver.instrumentor
    if driver.name == "psycopg":  # contrib's own unwrapping, at the end, leaves connect bound to the base class
        for cls in (driver.module.Connection, driver.module.AsyncConnection):
            monkeypatch.setattr(cls, "connect", vars(cls)["connect"])
    instrumentor.instrument()
    try:
        with caplog.at_level(logging.WARNING, "staffops_otel_helper"):
            from staffops_otel_helper.ext.sql import instrument_sql

            instrument_sql()
            instrument_sql()
        warnings = [r for r in caplog.records if "already instrumented without the helper" in r.getMessage()]
        assert len(warnings) == 1 and warnings[0].name == "staffops_otel_helper.ext.sql"
        driver.connect().cursor().execute("SELECT 1")
        assert len(telemetry.spans()) == 1, "left alone"
    finally:
        instrumentor.uninstrument()


@pytest.mark.parametrize("name", ["pymysql", "psycopg"])
def test_the_application_wrapped_connect_itself(name, start, caplog):
    """``dbapi.wrap_connect`` sets no flag on the instrumentor."""
    from opentelemetry.instrumentation import dbapi

    driver = next(d for d in DRIVERS if d.name == name)
    telemetry = start(instrument=False)
    dbapi.wrap_connect("app", driver.module, "connect", driver.system)
    try:
        with caplog.at_level(logging.WARNING, "staffops_otel_helper"):
            from staffops_otel_helper.ext.sql import instrument_sql

            instrument_sql()
        assert "already instrumented without the helper" in caplog.text
        driver.connect().cursor().execute("SELECT 1")
        assert [s.instrumentation_scope.name for s in telemetry.spans()] == ["app"]
    finally:
        dbapi.unwrap_connect(driver.module, "connect")


@every_driver
def test_the_helper_first_then_the_application(driver, start):
    telemetry = start()
    driver.instrumentor.instrument()  # upstream: "Attempting to instrument while already instrumented"
    connection = driver.connect()
    connection.cursor().execute("SELECT 1")
    assert len(telemetry.spans()) == 1 and telemetry.count() == 1
    driver.instrumentor.uninstrument()
    connection.cursor().execute("SELECT 1")
    driver.connect().cursor().execute("SELECT 1")
    assert telemetry.spans() == [] and telemetry.count() == 1, "open connections stop too"
    from staffops_otel_helper.ext.sql import instrument_sql

    assert instrument_sql() is True
    driver.connect().cursor().execute("SELECT 1")
    assert len(telemetry.spans()) == 1 and telemetry.count() == 2


@pytest.mark.parametrize("public", [True, False], ids=["contrib's uninstrument()", "the helper's"])
def test_uninstrument_keeps_psycopg_subclasses(public, start):
    psycopg = module("psycopg")
    before = vars(psycopg.Connection)["connect"]
    start()

    class Own(psycopg.Connection):
        pass

    if public:  # what HOW-TO section 9 tells the user to call
        next(d for d in DRIVERS if d.name == "psycopg").instrumentor.uninstrument()
    else:
        restore_drivers()
    assert vars(psycopg.Connection)["connect"] is before
    assert type(Own.connect(**_dsn())) is Own, "contrib's unwrap binds connect to psycopg.Connection"


@every_driver
def test_setup_telemetry_turns_drivers_on_and_shutdown_off(driver, clean, monkeypatch):
    from staffops_otel_helper import _dbapi, setup_telemetry, shutdown_telemetry

    monkeypatch.setenv("OTEL_HELPER_METRICS_PORT", "0")
    before = driver.module.connect
    setup_telemetry()
    assert _dbapi.any_active() and driver.module.connect is not before
    shutdown_telemetry()
    assert driver.module.connect is before and not _dbapi.any_active()


def test_one_engine_leaves_the_drivers_alone(clean, monkeypatch):
    import sqlalchemy as sa

    from staffops_otel_helper import _dbapi, setup_telemetry
    from staffops_otel_helper.ext.sql import instrument_sql

    monkeypatch.setenv("OTEL_HELPER_METRICS_PORT", "0")
    assert instrument_sql(engine=sa.create_engine("sqlite://")) is True
    setup_telemetry()
    assert not _dbapi.any_active()


# ── many calls, no exporter ─────────────────────────────────────────────────

_REMOTE = NonRecordingSpan(SpanContext(0x4BF92F3577B34DA6A3CE929D0E0E4736, 0x00F067AA0BA902B7, is_remote=True,
                                       trace_flags=TraceFlags(0)))


@pytest.mark.parametrize("mode", ["traces disabled", "no-op provider", "sdk disabled", "unsampled", "unsampled parent"])
@every_driver
def test_5000_calls_change_no_shared_object(driver, mode, clean, start, monkeypatch):
    from staffops_otel_helper import setup_telemetry
    from staffops_otel_helper.ext.sql import instrument_sql

    monkeypatch.setenv("OTEL_HELPER_METRICS_PORT", "0")
    token = None
    if mode == "traces disabled":
        monkeypatch.setenv("OTEL_TRACES_EXPORTER", "none")
        setup_telemetry()
    elif mode == "sdk disabled":
        monkeypatch.setenv("OTEL_SDK_DISABLED", "true")
        setup_telemetry()
    elif mode == "no-op provider":
        trace.set_tracer_provider(trace.NoOpTracerProvider())
    else:
        start(sampled=mode == "unsampled parent", instrument=False)
    instrument_sql()
    if mode == "unsampled parent":
        token = context.attach(trace.set_span_in_context(_REMOTE))
    shared = [trace.INVALID_SPAN, _REMOTE]
    state = [dict(vars(s)) for s in shared]
    connection = driver.connect()
    cursor = connection.cursor()
    statement = driver.duplicate[0]

    def calls(n):
        for i in range(n):
            if i % 50 == 0:
                with pytest.raises(driver.module.Error):
                    cursor.execute(statement, ("x",))
            else:
                cursor.execute("SELECT 1")
                cursor.fetchall()

    logging.getLogger("staffops_otel_helper.failure").propagate, propagate = False, logging.getLogger(
        "staffops_otel_helper.failure").propagate
    try:
        calls(500)
        gc.collect()
        before = len(gc.get_objects())
        calls(5000)
        gc.collect()
        assert len(gc.get_objects()) - before < 500
    finally:
        logging.getLogger("staffops_otel_helper.failure").propagate = propagate
        if token is not None:
            context.detach(token)
    assert [dict(vars(s)) for s in shared] == state
    assert metrics.get_meter_provider() is not None and DURATION


@every_driver
def test_connections_leave_nothing_behind(driver, start):
    start(sampled=False)

    def connections(n):
        for _ in range(n):
            connection = driver.connect()
            connection.cursor().execute("SELECT 1")
            connection.close()

    connections(20)
    gc.collect()
    before = len(gc.get_objects())
    connections(200)
    gc.collect()
    assert len(gc.get_objects()) - before < 300
