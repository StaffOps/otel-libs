"""Rules of the raw DB-API driver instrumentation that need no database (specs/semconv-v1.45 SV7, SV-D8, SM8).

A failure of the helper or of contrib never reaches the application: the driver
call runs once, its result or its exception comes back, one warning names the
exception type.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from contextlib import contextmanager
from types import ModuleType, SimpleNamespace

import pytest
from opentelemetry import metrics
from opentelemetry.instrumentation.instrumentor import BaseInstrumentor
from opentelemetry.trace import StatusCode

from sm8_support import clean, every_value, start  # noqa: F401 - fixtures
from staffops_otel_helper import _db_status, _dbapi, _sql_metrics
from staffops_otel_helper._db_status import wrapped_instrument_kwargs
from staffops_otel_helper._row_values import ANSWERED, INCOMPLETE, rejected_row_value
from staffops_otel_helper._semconv import ensure_semconv_default

SECRET = "value-secret"


class DriverError(Exception):
    pass


class FakeCursor:
    def __init__(self, error=None):
        self.calls, self.error = [], error

    def execute(self, query, args=None):
        self.calls.append(query)
        if self.error is not None:
            raise self.error
        return len(self.calls)

    executemany = execute


class FakeDriver:
    """The parts of ``_dbapi._Driver`` a call uses."""

    label, module, system = "Fake", "fake", "mysql"
    error = DriverError

    @staticmethod
    def active():
        return True

    @staticmethod
    def sql_module():
        return None

    @staticmethod
    def read(connection, args, kwargs):
        return {"host": "db", "port": 3306, "database": "shop", "user": "app"}


def _integration(**attributes):
    ensure_semconv_default()
    driver = FakeDriver()
    vars(driver).update(attributes)
    integration = _dbapi._Integration(
        driver, _dbapi._connect_proxied, "fake", "mysql", tracer_provider=wrapped_instrument_kwargs()["tracer_provider"],
        meter_provider=metrics.NoOpMeterProvider())
    integration.describe(None, (), {})
    return integration


@pytest.fixture
def telemetry(start):
    return start(instrument=False)


@pytest.fixture
def warned(caplog):
    caplog.set_level(logging.DEBUG, "staffops_otel_helper")

    def check(text, error="RuntimeError", count=1):
        found = [r.getMessage() for r in caplog.records
                 if r.levelno == logging.WARNING and r.name == "staffops_otel_helper.ext.sql"]
        assert len(found) == count and text in found[0] and f"({error})" in found[0], found
        assert found[0].startswith(("[OtelHelper] Fake: ", "[OtelHelper] SQLAlchemy: ")), "names the driver"
        assert SECRET not in caplog.text

    return check


def _boom(*_args, **_kwargs):
    raise RuntimeError(SECRET)


# ── containment ─────────────────────────────────────────────────────────────


def test_a_span_that_cannot_start(telemetry, warned):
    integration = _integration()
    integration._tracer = SimpleNamespace(start_as_current_span=_boom)
    raw = FakeCursor()
    cursor = _dbapi._CursorProxy(raw, integration)
    assert [cursor.execute("SELECT 1"), cursor.execute("SELECT 2")] == [1, 2]
    assert raw.calls == ["SELECT 1", "SELECT 2"], "each statement ran once"
    warned("a driver span was not recorded")


@pytest.mark.parametrize("error", [None, DriverError("failed")], ids=["success", "failure"])
def test_a_span_that_cannot_end(error, telemetry, warned):
    @contextmanager
    def broken_end(*_args, **_kwargs):
        try:
            yield SimpleNamespace(is_recording=lambda: False)
        finally:
            _boom()

    integration = _integration()
    integration._tracer = SimpleNamespace(start_as_current_span=broken_end)
    raw = FakeCursor(error)
    cursor = _dbapi._CursorProxy(raw, integration)
    if error is None:
        assert cursor.execute("SELECT 1") == 1
    else:
        with pytest.raises(DriverError) as caught:
            cursor.execute("SELECT 1")
        assert caught.value is error and error.__context__ is None and error.__cause__ is None
    assert raw.calls == ["SELECT 1"]
    warned("a driver span was not recorded")


def test_async_spans_that_cannot_start_or_end(telemetry, warned):
    class AsyncFake(FakeCursor):
        async def execute(self, query, args=None):
            return super().execute(query, args)

    @contextmanager
    def broken_end(*_args, **_kwargs):
        try:
            yield SimpleNamespace(is_recording=lambda: False)
        finally:
            _boom()

    async def run(tracer, error=None):
        integration, raw = _integration(), AsyncFake(error)
        integration._tracer = SimpleNamespace(start_as_current_span=tracer)
        result = await _dbapi._traced_call_async(integration, raw, False, "execute", raw.execute, ("SELECT 1",), {})
        return result, raw.calls

    assert asyncio.run(run(_boom)) == (1, ["SELECT 1"])
    assert asyncio.run(run(broken_end)) == (1, ["SELECT 1"])
    error = DriverError("failed")
    with pytest.raises(DriverError) as caught:
        asyncio.run(run(broken_end, error))
    assert caught.value is error
    warned("a driver span was not recorded")


def test_a_metric_that_cannot_be_recorded(telemetry, warned, monkeypatch):
    monkeypatch.setattr(_sql_metrics, "_histogram", _boom)
    cursor = _dbapi._CursorProxy(FakeCursor(), _integration())
    assert cursor.execute("SELECT 1") == 1 and cursor.execute("SELECT 1") == 2
    assert len(telemetry.spans()) == 2
    warned("db.client.operation.duration was not recorded")


def test_a_failure_that_cannot_be_reported(telemetry, warned, monkeypatch):
    monkeypatch.setattr(_dbapi, "driver_error_code", _boom)
    error = DriverError("failed")
    with pytest.raises(DriverError) as caught:
        _dbapi._CursorProxy(FakeCursor(error), _integration()).execute("SELECT 1")
    assert caught.value is error
    (span,) = telemetry.spans()
    assert span.status.status_code is StatusCode.ERROR
    warned("a failed database call was not fully reported")


def test_a_statement_that_cannot_be_rendered(telemetry, warned):
    sql = ModuleType("fake.sql")
    sql.Composable = type("Composable", (), {"as_string": _boom})
    sql.Composed = sql.Identifier = sql.Placeholder = type("Other", (), {})
    sql.SQL = type("SQL", (sql.Composable,), {})
    cursor = _dbapi._CursorProxy(FakeCursor(), _integration(sql_module=lambda: sql))
    assert cursor.execute(sql.SQL()) == 1
    (span,) = telemetry.spans()
    assert "db.query.text" not in span.attributes and span.name == "shop"
    warned("a driver span has no query text")


def test_a_summary_that_cannot_be_built(telemetry, warned, monkeypatch):
    monkeypatch.setattr(_dbapi, "query_summary", _boom)
    assert _dbapi._CursorProxy(FakeCursor(), _integration()).execute(b"SELECT 1") == 1
    warned("a driver span has no query summary")


def test_connections_that_cannot_be_traced(telemetry, warned):
    connection = object()
    integration = _integration()
    integration.driver.read = _boom
    assert _dbapi._connect_proxied(integration, lambda: connection, (), {}) is connection
    warned("a connection is not traced")
    for attach in (False, True):
        own = SimpleNamespace(cursor_factory="own")
        assert _dbapi._attach_psycopg(integration, own, (), {}, attach) is own and own.cursor_factory == "own"


def test_an_integration_that_cannot_be_built(telemetry, warned, monkeypatch):
    monkeypatch.setattr(_dbapi._Integration, "__init__", _boom)
    built = _dbapi._factory(FakeDriver(), _dbapi._connect_proxied)("fake", "mysql")
    assert built.wrapped_connection(lambda *a, **k: (a, k), (1,), {"b": 2}) == ((1,), {"b": 2})
    warned("a connection is not traced")


def test_a_cursor_that_cannot_be_wrapped(telemetry, warned, monkeypatch):
    raw = FakeCursor()
    proxy = _dbapi._ConnectionProxy(SimpleNamespace(cursor=lambda: raw), _integration())
    monkeypatch.setattr(_dbapi, "_CursorProxy", _boom)
    assert proxy.cursor() is raw
    warned("a cursor is not traced")


def test_cursor_classes_that_cannot_be_subclassed(telemetry, warned):
    class Final:
        def __init_subclass__(cls):
            raise RuntimeError(SECRET)

    assert _dbapi._traced_factory(FakeDriver(), Final) is Final
    warned("the cursors of a cursor_factory are not traced")


def test_sqlalchemy_listeners_never_raise(telemetry, warned):
    class Hostile:
        def __getattribute__(self, name):
            raise RuntimeError(SECRET)

    _dbapi._do_execute(object(), "SELECT 1", (), Hostile())
    _dbapi._do_execute_no_params(object(), "SELECT 1", Hostile())
    warned("a SQLAlchemy statement may have a second span")


def test_pool_listeners_never_raise(telemetry, warned):
    class Record:
        @property
        def driver_connection(self):
            raise RuntimeError(SECRET)

    _dbapi._pool_connect(object(), Record())
    _dbapi._pool_checkout(object(), Record(), None)
    _dbapi._pool_reset(None, Record(), None)
    warned("a SQLAlchemy pool query may have a span")


# ── outcomes ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("error", [KeyboardInterrupt(), SystemExit(1)], ids=repr)
def test_an_interrupted_call_is_an_error_without_a_record(error, telemetry):
    with pytest.raises(type(error)) as caught:
        _dbapi._CursorProxy(FakeCursor(error), _integration()).execute("SELECT 1")
    assert caught.value is error
    (span,) = telemetry.spans()
    assert span.status.status_code is StatusCode.ERROR and span.attributes["error.type"] == "_OTHER"
    assert [labels["error.type"] for labels, _, _ in telemetry.points()] == ["_OTHER"] and telemetry.records() == []


@pytest.mark.parametrize("sampled", [True, False])
@pytest.mark.parametrize("error, code", [(DriverError(1146, "text"), "1146"), (KeyError(1146), "_OTHER")], ids=repr)
def test_only_the_drivers_errors_have_a_code(error, code, sampled, start):
    telemetry = start(sampled, instrument=False)
    with pytest.raises(type(error)):
        _dbapi._CursorProxy(FakeCursor(error), _integration()).execute("SELECT 1")
    ((record, _),) = telemetry.records()
    assert getattr(record, "error.type") == code and telemetry.points()[0][0]["error.type"] == code
    assert hasattr(record, "db.response.status_code") == (code != "_OTHER")
    assert [s.attributes["error.type"] for s in telemetry.spans()] == ([code] if sampled else [])


def test_an_exception_of_the_application_is_a_failure(telemetry):
    """Raised while the driver waits (a timeout signal handler): not a row conversion."""
    error = DriverError("soft time limit")
    cursor = _dbapi._CursorProxy(FakeCursor(error), _integration())
    with pytest.raises(DriverError):
        cursor.execute("SELECT 1")
    assert telemetry.spans()[0].status.status_code is StatusCode.ERROR and len(telemetry.records()) == 1


def _raised_through(*frames, error=None):
    """An exception raised through functions with the given module and name."""
    source = "def {}(inner):\n    inner()\n"

    def inner():
        raise error or ValueError(SECRET)

    for module, name in reversed(frames):
        space = {"__name__": module}
        short = name.replace(".", "_")
        exec(source.format(short), space)  # noqa: S102 - builds a frame with a driver's module and function name
        space[short].__code__ = space[short].__code__.replace(co_name=name)
        inner = (lambda f, i: lambda: f(i))(space[short], inner)
    try:
        inner()
    except Exception as e:  # noqa: BLE001
        return e


class OperationalError(Exception):
    """The name of PEP 249: a lost connection while rows are read."""


class LoaderError(Exception):
    sqlstate = None


class ServerError(Exception):
    sqlstate = "57014"


def test_rejected_row_values_are_known_by_the_drivers_functions():
    row, convert = ("pymysql.connections", "_read_row_from_packet"), ("app", "convert")
    cursors, fetch = "pymysql.cursors", ("MySQLdb.cursors", "_fetch_row")
    execute = (cursors, "execute")
    for frames, expected in (
        ((execute, ("pymysql.connections", "query"), row, convert), ANSWERED),
        ((execute, (cursors, "_do_get_result"), convert), ANSWERED),  # a cursor class that builds its rows
        ((("MySQLdb.cursors", "execute"), ("MySQLdb.cursors", "_post_get_result"), fetch, convert), ANSWERED),
        ((execute, (cursors, "nextset"), (cursors, "_nextset"), row, convert), INCOMPLETE),
        (((cursors, "executemany"), execute, row, convert), INCOMPLETE),
        ((("MySQLdb.cursors", "executemany"), ("MySQLdb.cursors", "_post_get_result"), convert), INCOMPLETE),
        ((("MySQLdb.cursors", "nextset"), ("MySQLdb.cursors", "fetchall"), fetch, convert), INCOMPLETE),
        ((row, ("pymysql.protocol", "read")), None),  # a broken packet
        ((("app", "_read_row_from_packet"),), None),
        ((execute, ("pymysql.cursors", "_mogrify"), convert), None),  # a parameter
    ):
        assert rejected_row_value(_raised_through(*frames)) == expected, frames
    fetchall = ("psycopg.cursor_async", "fetchall")
    assert rejected_row_value(_raised_through(fetchall, error=LoaderError(SECRET))) == ANSWERED
    assert rejected_row_value(_raised_through(fetchall, error=ServerError("cancelled"))) is None
    assert rejected_row_value(_raised_through(fetch, error=OperationalError(2013, "lost"))) is None
    asyncmy, qualified = "asyncmy.cursors", "asyncmy.connection.MySQLResult._read_row_from_packet"
    decode = ("asyncpg.protocol.protocol", "decode")
    for frames, expected in (
        ((("aiomysql.connection", "_read_row_from_packet"), convert), ANSWERED),
        ((("aiomysql.cursors", "_do_get_result"), convert), ANSWERED),
        ((("aiomysql.cursors", "nextset"), ("aiomysql.connection", "_read_row_from_packet")), INCOMPLETE),
        ((("aiomysql.cursors", "_do_get_result"), ("aiomysql.cursors", "_show_warnings")), None),
        (((asyncmy, "execute"), ("asyncmy.protocol", "_parse_row"), convert), ANSWERED),
        (((asyncmy, "executemany"), ("asyncmy.protocol", "_parse_row"), convert), INCOMPLETE),
        (((asyncmy, "_do_get_result"), (asyncmy, "_show_warnings")), None),
        # asyncmy 0.3.0: the compiled row parsers, by Cython's qualified name too.
        (((asyncmy, "execute"), ("asyncmy.connection", "_execute_text_cursor"),
          ("asyncmy.protocol", "asyncmy.protocol.parse_rows_from_buffer"),
          ("asyncmy.protocol", "asyncmy.protocol._parse_row_compiled"), convert), ANSWERED),
        (((asyncmy, "executemany"), (asyncmy, "execute"), ("asyncmy.protocol", "_parse_row_compiled"), convert),
         INCOMPLETE),
        (((asyncmy, "execute"), ("asyncmy.protocol", "_parse_row_compiled_dict"), convert), ANSWERED),
        (((asyncmy, "execute"), ("asyncmy.protocol", "_parse_binary_row_compiled"), convert), ANSWERED),
        (((asyncmy, "execute"), ("asyncmy.protocol", "asyncmy.protocol.parse_rows_from_buffer"), convert), None),
        ((("asyncpg.prepared_stmt", "fetch"), decode), ANSWERED),
        ((("asyncpg.protocol.protocol", "encode"),), None),  # a parameter
    ):
        assert rejected_row_value(_raised_through(*frames)) == expected, frames
    assert rejected_row_value(_raised_through(("asyncmy.connection", qualified), convert)) == ANSWERED, "Cython's name"
    for where in (("aiomysql.cursors", "_do_get_result"), ("asyncmy.protocol", "_parse_row"), decode, fetch,
                  ("asyncmy.protocol", "_parse_row_compiled"), ("asyncmy.protocol", "_parse_binary_row_compiled")):
        for error in (ConnectionResetError(104, "reset"), EOFError(), OperationalError(2013, "lost")):
            assert rejected_row_value(_raised_through(where, error=error)) is None, (where, error)
    assert rejected_row_value(KeyboardInterrupt()) is None and rejected_row_value(None) is None


def test_suppressed_instrumentation_has_no_span_and_no_point(telemetry):
    from opentelemetry.instrumentation.utils import suppress_instrumentation

    raw = FakeCursor()
    with suppress_instrumentation():
        assert _dbapi._CursorProxy(raw, _integration()).execute("SELECT 1") == 1
        result = _dbapi._traced_call_async(_integration(), raw, False, "execute", _async(raw.execute), ("SELECT 1",), {})
        assert asyncio.run(result) == 2
    assert telemetry.spans() == [] and telemetry.count() == 0


def _async(function):
    async def call(*args, **kwargs):
        return function(*args, **kwargs)
    return call


@pytest.mark.parametrize("statement, text", [
    ("SELECT 1", "SELECT 1"),
    (b"SELECT 'value-secret'", None),
    (SimpleNamespace(strings=("SELECT ", " AS a"), interpolations=(SECRET,)), "SELECT ? AS a"),
    (None, None), (object(), None),
])
def test_statement_text(statement, text):
    assert _dbapi._statement_text(statement, None, None) == text


def test_each_loss_has_its_own_warning(clean, caplog, monkeypatch):
    """Keyed on driver, site and exception type, with a bound on the types."""
    monkeypatch.setattr(_dbapi, "_warning_types", set())
    for driver, site, error in (("A", "x", KeyError()), ("A", "x", KeyError()), ("A", "x", ValueError()),
                                ("A", "y", KeyError()), ("B", "x", KeyError())):
        _dbapi._contained(driver, site, "lost", error)
    assert [r.getMessage().split(";")[0] for r in caplog.records] == [
        "[OtelHelper] A: lost (KeyError)", "[OtelHelper] A: lost (ValueError)", "[OtelHelper] A: lost (KeyError)",
        "[OtelHelper] B: lost (KeyError)"]
    caplog.clear()
    for i in range(500):
        _dbapi._contained("A", "z", "lost", type(f"E{i}", (Exception,), {})())
    assert len(caplog.records) == _dbapi._MAX_WARNING_TYPES - 2 + 1


def test_a_merged_statement_is_cut_before_it_is_decoded_and_not_cached(telemetry):
    from staffops_otel_helper import _sql_summary

    _sql_summary._summarize_cached.cache_clear()
    sliced = []

    class Merged(bytes):
        def __getitem__(self, item):
            sliced.append(item)
            return super().__getitem__(item)

        def decode(self, *args):
            raise AssertionError("the whole statement")

    _dbapi._CursorProxy(FakeCursor(), _integration()).execute(Merged(b"INSERT INTO t VALUES ('value-secret')"))
    (span,) = telemetry.spans()
    assert span.name == "INSERT t" and sliced == [slice(None, _sql_summary.MAX_QUERY_CHARS)]
    assert _sql_summary._summarize_cached.cache_info().currsize == 0


@pytest.mark.parametrize("function, text", [("_emit_sql_record", "the log record of a failed database call"),
                                            ("_set_sql_error_type", "a failed database span has no error.type")])
def test_a_lost_record_or_error_type_is_warned_once(function, text, telemetry, monkeypatch, caplog):
    monkeypatch.setattr(_db_status, function, _boom)
    for _ in range(2):
        with pytest.raises(DriverError):
            _dbapi._CursorProxy(FakeCursor(DriverError("failed")), _integration()).execute("SELECT 1")
    found = [r for r in caplog.records if r.levelno == logging.WARNING and r.name.startswith("staffops_otel_helper")]
    assert len(found) == 1 and text in found[0].getMessage() and "(RuntimeError)" in found[0].getMessage()
    assert SECRET not in found[0].getMessage()


class _ChainedError(Exception):
    pass


def _rejected(error=None):
    return _raised_through(("pymysql.connections", "_read_row_from_packet"), error=error)


def test_no_link_of_a_printed_chain_keeps_a_row_value():
    """Cause, context, a group's member, a note, a SyntaxError's source line, a cycle; other links keep their text."""
    from staffops_otel_helper._failure import db_stacktrace

    cause, context = _rejected(), _rejected()
    if hasattr(cause, "add_note"):
        cause.add_note(SECRET)
    middle = _ChainedError("kept text")
    middle.__context__, context.__context__ = context, middle  # a cycle
    for link in (cause, middle, _rejected(SyntaxError("bad", ("<value>", 1, 1, SECRET)))):
        top = _ChainedError("top text")
        top.__cause__ = link
        stack = db_stacktrace(top)
        assert SECRET not in stack and "top text" in stack and type(link).__name__ in stack
        assert ("kept text" in stack) == (link is middle)
    if sys.version_info >= (3, 11):
        top = _ChainedError("top text")
        top.__cause__ = ExceptionGroup("group text", [_rejected(), KeyError("kept member")])  # noqa: F821
        stack = db_stacktrace(top)
        assert SECRET not in stack and "group text" in stack and "kept member" in stack


def test_a_stack_that_cannot_be_built_has_no_text(monkeypatch):
    from staffops_otel_helper import _failure

    monkeypatch.setattr(_failure, "_drop_row_values", _boom)
    stack = _failure.db_stacktrace(_raised_through(("app", "call")))
    assert "in call" in stack and stack.endswith("ValueError") and SECRET not in stack


def test_the_code_of_an_exception_that_may_be_the_applications():
    class Error(Exception):
        """PEP 249."""

    class Application(Exception):
        pass

    caused = Application(1)
    caused.__cause__ = Error(1045, "denied")
    code = _db_status.driver_error_code
    assert [code(e, "mysql") for e in (Error(1062), caused, Application(1062), SystemExit(1))] == [
        "1062", "1045", None, None]
    assert [code(e, "mysql", DriverError) for e in (Error(1062), DriverError(1062))] == [None, "1062"]
    state = Application("x")
    state.sqlstate = "28P01"
    assert code(state, "postgresql") == "28P01", "its attribute and shape say what it is"


def test_lost_sqlalchemy_telemetry_is_warned_once(telemetry, monkeypatch, caplog):
    import sqlalchemy as sa

    from staffops_otel_helper.ext.sql import instrument_sql

    instrument_sql()
    engine = sa.create_engine("sqlite://")

    def run(statement):
        with engine.connect() as c:
            try:
                c.execute(sa.text(statement))
            except sa.exc.DBAPIError:
                pass

    with monkeypatch.context() as patched:
        patched.setattr(_sql_metrics, "_histogram", _boom)
        run("SELECT 1")
        run("SELECT 1")
        run("SELEC")
    with monkeypatch.context() as patched:
        patched.setattr(_db_status, "driver_error_code", _boom)
        patched.setattr(_db_status, "_set_sql_error_type", lambda *a: None)
        run("SELEC")
        run("SELEC")
    messages = [r.getMessage() for r in caplog.records
                if r.levelno == logging.WARNING and r.name.startswith("staffops_otel_helper")]
    for text in ("db.client.operation.duration was not recorded for a SQLAlchemy statement (RuntimeError)",
                 "a failed SQLAlchemy statement was not fully reported (RuntimeError)"):
        assert len([m for m in messages if text in m]) == 1, messages
    assert SECRET not in "".join(messages)


def test_builtin_exceptions_have_no_code():
    for error in (SystemExit(1), KeyError(1146), TimeoutError(30), Exception(1146)):
        assert _db_status.sql_error_code(error, "mysql") is None


# ── connection values ───────────────────────────────────────────────────────


def _mysqlclient(*args, port=3306, **kwargs):
    return _dbapi._read_mysqlclient(SimpleNamespace(port=port), args, kwargs)


def test_mysqlclient_values():
    expected = {"host": "db", "user": "app", "database": "shop", "port": 3306}
    assert _mysqlclient("db", "app", SECRET, "shop", 3306) == expected
    assert _mysqlclient(host="db", user="app", passwd=SECRET, db="shop") == expected
    assert _mysqlclient(host="db", user="app", password=SECRET, database="shop") == expected
    socket = _mysqlclient(user="app", db="shop", unix_socket="/run/mysqld.sock", port=0)
    assert (socket["host"], socket["port"]) == ("/run/mysqld.sock", None)
    assert _mysqlclient(host="db", unix_socket="/run/mysqld.sock")["host"] == "db", "TCP: the client ignores the socket"
    assert _mysqlclient(read_default_file="/etc/my.cnf") == {"host": None, "user": None, "database": None, "port": None}


def test_pymysql_values():
    connection = SimpleNamespace(db=b"shop", user="app", host="localhost", port=3306, unix_socket="/run/mysqld.sock",
                                 password=SECRET)
    integration = _integration()
    integration.driver.read = _dbapi._read_pymysql
    integration.describe(connection, (), {})
    assert integration.metric_attributes == {
        "db.system.name": "mysql", "db.system": "mysql", "db.namespace": "shop", "db.name": "shop",
        "server.address": "/run/mysqld.sock"}


def test_postgres_socket(telemetry):
    info = SimpleNamespace(host="/var/run/postgresql", port=5432, dbname="shop", user="app", password=SECRET,
                           dsn=f"password={SECRET}")
    integration = _integration()
    integration.driver.read = _dbapi._read_postgres
    integration.span_attributes = {}
    integration.connection_props = {}
    integration.describe(SimpleNamespace(info=info), (), {})
    assert integration.metric_attributes["server.address"] == "/var/run/postgresql/.s.PGSQL.5432"
    assert "server.port" not in integration.metric_attributes
    _dbapi._CursorProxy(FakeCursor(), integration).execute("SELECT 1")
    (span,) = telemetry.spans()
    assert span.attributes["server.address"] == "/var/run/postgresql/.s.PGSQL.5432"
    assert "server.port" not in span.attributes and SECRET not in every_value(span)


def test_psycopg2_2_7_has_no_info():
    parameters = {"host": "db", "port": "5432", "dbname": "shop", "user": "app"}
    connection = SimpleNamespace(get_dsn_parameters=lambda: parameters)
    expected = {"host": "db", "port": 5432, "database": "shop", "user": "app"}
    assert _dbapi._read_postgres(connection, (), {}) == expected
    connection.get_dsn_parameters = lambda: {"dbname": "shop", "user": "app"}
    assert _dbapi._read_postgres(connection, (), {})["port"] is None


# ── which drivers ───────────────────────────────────────────────────────────


def _fake_driver(monkeypatch, connect=None, requirement="no-such-driver-sm8 < 2"):
    """A driver module and its contrib package in ``sys.modules``."""
    from importlib.machinery import ModuleSpec

    module = ModuleType("sm8_fake_driver")
    module.__spec__ = ModuleSpec("sm8_fake_driver", None)
    module.Error = DriverError
    module.connect = connect or (lambda **_kwargs: SimpleNamespace())
    contrib = ModuleType("sm8_fake_contrib")

    class Instrumentor(BaseInstrumentor):
        def instrumentation_dependencies(self):
            return (requirement,)

        def _uninstrument(self, **_kwargs):
            raise AssertionError("contrib's own unwrapping")

    contrib.Instrumentor = Instrumentor
    monkeypatch.setitem(sys.modules, "sm8_fake_driver", module)
    monkeypatch.setitem(sys.modules, "sm8_fake_contrib", contrib)
    driver = _dbapi._Driver("Fake", "sm8_fake_driver", "sm8_fake_contrib", "Instrumentor", "mysql",
                            (("", _dbapi._connect_proxied),), FakeDriver.read)
    monkeypatch.setattr(_dbapi, "DRIVERS", (driver,))
    return driver, module


def test_missing_drivers_and_packages_are_silent(clean, monkeypatch, caplog):
    driver, _ = _fake_driver(monkeypatch)
    assert _dbapi.instrument_drivers() == [], "a module whose distribution is not installed"
    monkeypatch.setitem(sys.modules, "sm8_fake_contrib", None)
    assert _dbapi.instrument_drivers() == []
    monkeypatch.delitem(sys.modules, "sm8_fake_driver")
    assert _dbapi.instrument_drivers() == [] and not _dbapi.any_active()
    assert caplog.records == []


def test_a_contrib_package_that_does_not_import_is_warned(clean, monkeypatch, warned):
    """Version skew inside contrib: not the same as a package that is not installed."""
    _, module = _fake_driver(monkeypatch, requirement="pytest")
    real, before = _dbapi.importlib.import_module, module.connect

    def import_module(name):
        if name == "sm8_fake_contrib":
            raise ImportError(SECRET)
        return real(name)

    monkeypatch.setattr(_dbapi.importlib, "import_module", import_module)
    assert _dbapi.instrument_drivers() == [] and module.connect is before
    warned("the driver is not instrumented", "ImportError")


def test_an_unsupported_version_is_warned(clean, monkeypatch, caplog):
    _, module = _fake_driver(monkeypatch, requirement="pytest < 1")
    before = module.connect
    assert _dbapi.instrument_drivers() == [] and module.connect is before
    assert "NOT instrumented" in caplog.text


def test_an_alias_of_another_driver_is_not_wrapped_again(clean, monkeypatch):
    """``pymysql.install_as_MySQLdb()``: ``MySQLdb`` is the PyMySQL module."""
    _, module = _fake_driver(monkeypatch, requirement="pytest")
    module.__name__ = "another_driver"
    assert _dbapi.instrument_drivers() == []


def test_a_supported_driver_and_its_uninstrument(clean, monkeypatch):
    driver, module = _fake_driver(monkeypatch, requirement="pytest")
    before = module.connect
    assert _dbapi.instrument_drivers() == [driver] and _dbapi.any_active()
    assert _dbapi.instrument_drivers() == [], "once"
    driver.uninstrument()
    assert module.connect is before and not _dbapi.any_active()
    driver.uninstrument()  # nothing to undo


def test_the_default_sql_path_warns_for_a_driver_too(clean, monkeypatch, caplog):
    from staffops_otel_helper import instrumentation
    from staffops_otel_helper.config import TelemetryOptions

    driver, _ = _fake_driver(monkeypatch, requirement="pytest")
    monkeypatch.setattr(instrumentation, "_INSTRUMENTORS", ())
    options = TelemetryOptions(service_name="svc", environment="DEV")
    options.resolve_from_env()
    done = instrumentation.configure_instrumentations(options)
    assert done == [driver] and len([r for r in caplog.records if "implicitly" in r.getMessage()]) == 1
    assert instrumentation.uninstrument(done) == [] and not _dbapi.any_active()


def test_uninstrument_under_another_tools_wrapper(clean, monkeypatch):
    import wrapt

    driver, module = _fake_driver(monkeypatch, requirement="pytest", connect=lambda **_kwargs: "raw")
    _dbapi.instrument_drivers()
    wrapt.wrap_function_wrapper(module, "connect", lambda wrapped, _i, a, k: (wrapped(*a, **k), "tool"))
    driver.uninstrument()
    assert module.connect() == ("raw", "tool") and not _dbapi.any_active(), "the tool's wrapper stays, ours is inert"


def test_a_connect_function_that_cannot_be_wrapped(clean, monkeypatch, warned):
    driver, module = _fake_driver(monkeypatch, requirement="pytest")
    before = module.connect
    monkeypatch.setattr(_dbapi.dbapi, "wrap_connect", lambda *_a, **_k: None)  # upstream logs and returns
    assert _dbapi.instrument_drivers() == []
    assert module.connect is before and not driver.active()
    warned("the driver is not instrumented", "TypeError")


def test_without_the_sqlalchemy_events_no_driver_is_instrumented(clean, monkeypatch, warned):
    from sqlalchemy import event

    _fake_driver(monkeypatch, requirement="pytest")
    monkeypatch.setattr(_dbapi, "_listening", [False])
    monkeypatch.setattr(event, "listen", _boom)
    assert _dbapi.instrument_drivers() == []
    warned("database drivers are not instrumented")


def test_instrument_sql_without_sqlalchemy(clean, monkeypatch):
    import builtins

    from staffops_otel_helper.ext.sql import instrument_sql

    _fake_driver(monkeypatch, requirement="pytest")
    real = builtins.__import__

    def without_sqlalchemy(name, *args, **kwargs):
        if name.split(".")[0] == "sqlalchemy" or name == "opentelemetry.instrumentation.sqlalchemy":
            raise ModuleNotFoundError("No module named 'sqlalchemy'", name="sqlalchemy")
        return real(name, *args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(_dbapi, "_listening", [False])
        patched.setattr(builtins, "__import__", without_sqlalchemy)
        assert instrument_sql() is True and _dbapi.any_active()
        with pytest.raises(ImportError, match="'sqlalchemy' is not"):
            instrument_sql(engine=object())
        patched.setattr(_dbapi, "DRIVERS", ())
        with pytest.raises(ImportError, match="'sqlalchemy' is not"):
            instrument_sql()


def test_without_the_dbapi_package(clean, monkeypatch, caplog):
    """An environment with an older set of contrib packages: SQLAlchemy alone, as before, and silent."""
    import staffops_otel_helper
    from staffops_otel_helper.ext.sql import _instrument_drivers, instrument_sql

    with monkeypatch.context() as patched:
        patched.setitem(sys.modules, "opentelemetry.instrumentation.dbapi", None)
        patched.delitem(sys.modules, "staffops_otel_helper._dbapi")
        patched.delattr(staffops_otel_helper, "_dbapi", raising=False)
        assert instrument_sql() is True
        assert _instrument_drivers([]) is False
    assert [r for r in caplog.records if r.name.startswith("staffops_otel_helper")] == []


@pytest.mark.parametrize("error", [ImportError("version skew " + SECRET), RuntimeError(SECRET)], ids=["skew", "other"])
def test_a_driver_module_that_fails_is_warned_and_never_escapes(error, clean, monkeypatch, caplog):
    import builtins

    import staffops_otel_helper
    from staffops_otel_helper.ext.sql import instrument_sql

    real = builtins.__import__

    def broken(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "staffops_otel_helper" and fromlist and "_dbapi" in fromlist:
            raise error
        return real(name, globals, locals, fromlist, level)

    with monkeypatch.context() as patched:
        patched.delattr(staffops_otel_helper, "_dbapi", raising=False)
        patched.setattr(builtins, "__import__", broken)
        assert instrument_sql() is True and instrument_sql() is True
    (message,) = [r.getMessage() for r in caplog.records if "raw database drivers" in r.getMessage()]
    assert f"({type(error).__name__})" in message and SECRET not in caplog.text
