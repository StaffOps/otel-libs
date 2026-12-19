"""Raw DB-API drivers of the ``[sql]`` extra: PyMySQL, mysqlclient, psycopg2, psycopg 3 (specs/semconv-v1.45 SV7, SV-D8).

Spans come from contrib's DB-API instrumentation (``wrap_connect``, the cursor
tracers and the proxies of ``opentelemetry.instrumentation.dbapi``) through the
tracer wrapper of :mod:`_db_status`, so a driver span follows every rule of a
SQLAlchemy one. The helper adds what contrib does not do:

- **Metric.** One ``db.client.operation.duration`` point per ``execute`` /
  ``executemany`` / ``callproc``, on the histogram and with the labels of the
  SQLAlchemy path (:mod:`_sql_metrics`). Contrib's own instruments get a no-op
  meter: it counts a cancelled call as a success (``except Exception``).
- **No second span under SQLAlchemy.** The cursor SQLAlchemy executes a traced
  statement with is marked in its ``do_execute*`` events, and a connection is
  marked while it is inside a SQLAlchemy pool (first-connect queries, pre-ping).
  Both marks sit on objects of that one call or connection. A context variable
  misses the pool's own queries and stays set after a listener raises; a mark
  on the connection alone hides ``engine.raw_connection()`` statements.
- **The application's classes stay.** ``cursor_factory`` and
  ``connection_factory`` of the caller keep working; contrib replaces them.
- **Values the driver merges.** ``sql.Literal`` parts are ``?``; a ``bytes``
  statement (what psycopg2's ``mogrify``, ``execute_values`` and ``execute_batch``
  give) has a summary and no text. A ``str`` is written as it is, also when it
  comes from the ``mogrify`` of PyMySQL, mysqlclient or ``psycopg.ClientCursor``
  or from ``Composable.as_string()``: nothing tells it from one the application wrote.
- **A row value the driver's converters reject** is not a database failure
  (:mod:`_row_values`).

A failure of this module or of contrib never reaches the application's call:
the driver call runs exactly once and one warning per process, driver, site and exception
type names them.

Importing this module needs contrib's dbapi package; no driver is imported
before :func:`instrument_drivers`.
"""

from __future__ import annotations

import functools
import importlib
import importlib.util
import logging
import sys
import threading
import time
from contextvars import ContextVar
from types import SimpleNamespace
from typing import Any, Callable

from opentelemetry import metrics, trace
import opentelemetry.instrumentation.dbapi as dbapi  # this form names the missing package when it is not installed
from opentelemetry.instrumentation.dependencies import get_dependency_conflicts
from opentelemetry.instrumentation.utils import is_instrumentation_enabled
from opentelemetry.trace import StatusCode

from staffops_otel_helper import _sql_metrics
from staffops_otel_helper._db_status import (
    _ARM,
    driver_error_code,
    wrapped_instrument_kwargs,
)
from staffops_otel_helper._diag import warn_once_per_process
from staffops_otel_helper._row_values import ANSWERED, rejected_row_value
from staffops_otel_helper._sql_summary import MAX_QUERY_CHARS, query_summary
from staffops_otel_helper._support import warn_if_unsupported

_log = logging.getLogger("staffops_otel_helper.ext.sql")

_INTEGRATION = "_staffops_integration"  # on a psycopg / psycopg2 connection
_TRACED = "_staffops_traced"  # class attribute of the helper's cursor subclasses


_MAX_WARNING_TYPES = 64
_warning_types: set = set()


def _contained(driver: str, site: str, what: str, error: BaseException) -> None:
    """One warning per process, driver, ``site`` and exception type; never the text (it can hold values).

    An application can create exception types without end: above a limit they share one key.
    """
    name = type(error).__name__
    if name not in _warning_types:
        if len(_warning_types) < _MAX_WARNING_TYPES:
            _warning_types.add(name)
        else:
            name = "*"
    warn_once_per_process(_log, f"sql:driver:{driver}:{site}:{name}",
                          "[OtelHelper] %s: %s (%s); the database call is not affected.",
                          driver, what, type(error).__name__)


# ── one call ────────────────────────────────────────────────────────────────


class _Call:
    """State of one traced cursor call. Lives as long as the call."""

    __slots__ = ("integration", "cursor", "method", "statement", "started", "start", "result", "error", "span")

    def __init__(self, integration: "_Integration", cursor: Any, method: str, args: tuple, kwargs: dict) -> None:
        self.integration = integration
        self.cursor = cursor
        self.method = method
        self.statement = args[0] if args else kwargs.get("procname" if method == "callproc" else "query")
        self.started = False
        self.start = 0.0
        self.result: Any = None
        self.error: BaseException | None = None
        self.span: Any = None

    def begin(self) -> None:
        """Inside the driver span, right before the driver call."""
        self.started = True
        try:
            self.span = trace.get_current_span()
            if self.span.is_recording():
                self._describe()
        except Exception as e:  # noqa: BLE001 - never raise into the application's call
            _contained(self.integration.driver.label, "describe", "a driver span has no query summary", e)
        self.start = time.perf_counter()

    def _describe(self) -> None:
        """Summary of the calls whose text is not written: a procedure name, a ``bytes`` statement."""
        statement = self.statement
        merged = isinstance(statement, (bytes, bytearray))
        if merged:
            statement = bytes(statement[:MAX_QUERY_CHARS]).decode("utf-8", "replace")
            text = f"CALL {statement}" if self.method == "callproc" else statement
        elif self.method == "callproc" and isinstance(statement, str):
            text = f"CALL {statement}"
        else:
            return
        if self.method == "callproc":
            self.span.set_attribute("db.stored_procedure.name", statement)
        summary = query_summary(text, self.integration.database_system, cache=not merged)
        if summary:
            self.span.set_attribute("db.query.summary", summary)

    def succeeded(self, result: Any) -> None:
        duration = time.perf_counter() - self.start
        self.result = result
        self._record(duration, False, None)

    def failed(self, error: BaseException) -> bool:
        """Note the driver's exception; True when it must fail the span."""
        duration = time.perf_counter() - self.start
        self.error = error
        driver = self.integration.driver
        try:
            if rejected_row_value(error) == ANSWERED and self.method != "executemany":
                self._record(duration, False, None)
                return False
            system = self.integration.database_system
            code = driver_error_code(error, system, driver.error)
            # The record of an unsampled span needs the system and the code from here.
            arm = getattr(self.span, _ARM, None)
            if callable(arm):
                arm(error, system, code=(code,))
            if not isinstance(error, Exception) and self.span is not None and self.span.is_recording():
                # use_span reports Exception only; a cancelled statement is ERROR, as through SQLAlchemy.
                self.span.set_status(StatusCode.ERROR)
            self._record(duration, True, code)
        except Exception as e:  # noqa: BLE001 - the driver's exception goes on
            _contained(driver.label, "failure", "a failed database call was not fully reported", e)
        return True

    def _record(self, duration: float, failed: bool, code: str | None) -> None:
        try:
            _sql_metrics.record(self.integration.metric_attributes, duration, self.span, failed, code)
        except Exception as e:  # noqa: BLE001 - never raise into the application's call
            _contained(self.integration.driver.label, "metric", "db.client.operation.duration was not recorded for a driver call", e)


#: The call running in this context: gives contrib's tracer the statement, and lets a cursor class
#: that implements one method with another (executemany → self.execute) have one span.
_current: ContextVar[_Call | None] = ContextVar("staffops_otel_helper_dbapi_call", default=None)


def _statement_text(statement: Any, cursor: Any, sql: Any) -> str | None:
    """The query text of a span: as written, or None. Values composed on the client are ``?``."""
    if isinstance(statement, str):
        return statement
    if sql is not None and isinstance(statement, sql.Composable):
        return _composed_text(statement, cursor, sql)
    strings = getattr(statement, "strings", None)
    if isinstance(strings, tuple) and hasattr(statement, "interpolations"):  # a t-string (psycopg 3.3, Python 3.14)
        return "?".join(strings)
    return None


def _composed_text(part: Any, cursor: Any, sql: Any) -> str:
    if isinstance(part, sql.Composed):
        return "".join(_composed_text(p, cursor, sql) for p in part)
    if isinstance(part, (sql.SQL, sql.Identifier, sql.Placeholder)):
        return part.as_string(cursor)
    return "?"  # sql.Literal, or a class of the application


class _CursorTracer(dbapi.CursorTracer):
    """contrib's tracer with the helper's statement text; the name is set when the span ends (:mod:`_db_status`)."""

    def get_operation_name(self, cursor: Any, args: Any) -> str:
        return ""  # contrib's first word raises IndexError for a comment-only statement (0.63b0)

    def get_statement(self, cursor: Any, args: Any) -> Any:
        call = _current.get()
        if call is None or call.method == "callproc":
            return None
        try:
            return _statement_text(call.statement, cursor, call.integration.driver.sql_module())
        except Exception as e:  # noqa: BLE001 - never raise into the application's call
            _contained(call.integration.driver.label, "text", "a driver span has no query text", e)
            return None


def _untraced(integration: Any, cursor: Any, owned: bool) -> bool:
    """SQLAlchemy owns the call, the connection is in its pool, or nothing is to be traced."""
    if integration is None or owned or integration.in_pool or not integration.driver.active():
        return True
    call = _current.get()
    return (call is not None and call.cursor is cursor) or not is_instrumentation_enabled()


def _reset(token: Any) -> None:
    try:
        _current.reset(token)
    except ValueError:  # a coroutine closed in another context: its context is gone anyway
        pass


def _take_error(call: _Call) -> BaseException | None:
    error, call.error = call.error, None  # call ↔ traceback frames would be a reference cycle
    return error


def _traced_call(integration: Any, cursor: Any, owned: bool, name: str, method: Callable, args: tuple,
                 kwargs: dict) -> Any:
    """Run ``method`` once, inside contrib's span when the call is to be traced."""
    if _untraced(integration, cursor, owned):
        return method(*args, **kwargs)
    call = _Call(integration, cursor, name, args, kwargs)

    def invoke(*_args: Any, **_kwargs: Any) -> None:
        call.begin()
        try:
            result = method(*args, **kwargs)
        except BaseException as error:
            if call.failed(error):
                raise
            return
        call.succeeded(result)

    token = _current.set(call)
    try:
        integration.cursor_tracer.traced_execution(cursor, invoke, *args, **kwargs)
    except BaseException as raised:
        if raised is call.error:
            call.error = None
            raise
        if not isinstance(raised, Exception):
            raise
        _contained(integration.driver.label, "span", "a driver span was not recorded", raised)
    finally:
        _reset(token)
    if not call.started:
        return method(*args, **kwargs)
    error = _take_error(call)
    if error is not None:
        try:
            raise error
        finally:
            del error
    return call.result


async def _traced_call_async(integration: Any, cursor: Any, owned: bool, name: str, method: Callable, args: tuple,
                             kwargs: dict) -> Any:
    """:func:`_traced_call` for ``psycopg.AsyncCursor``."""
    if _untraced(integration, cursor, owned):
        return await method(*args, **kwargs)
    call = _Call(integration, cursor, name, args, kwargs)

    async def invoke(*_args: Any, **_kwargs: Any) -> None:
        call.begin()
        try:
            result = await method(*args, **kwargs)
        except BaseException as error:
            if call.failed(error):
                raise
            return
        call.succeeded(result)

    token = _current.set(call)
    try:
        await integration.cursor_tracer.traced_execution_async(cursor, invoke, *args, **kwargs)
    except BaseException as raised:
        if raised is call.error:
            call.error = None
            raise
        if not isinstance(raised, Exception):
            raise
        _contained(integration.driver.label, "span", "a driver span was not recorded", raised)
    finally:
        _reset(token)
    if not call.started:
        return await method(*args, **kwargs)
    error = _take_error(call)
    if error is not None:
        try:
            raise error
        finally:
            del error
    return call.result


# ── connections ─────────────────────────────────────────────────────────────


class _Integration(dbapi.DatabaseApiIntegration):
    """contrib's per-connection object, with the driver's connection values and the metric labels."""

    def __init__(self, driver: "_Driver", connect: Callable, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.driver = driver
        self._connect = connect
        self.in_pool = False  # inside a SQLAlchemy pool: its pings and first-connect queries are not statements
        self.checkouts = 0  # of that pool; StaticPool gives one connection to several users
        self.metric_attributes: dict = {}
        self.cursor_tracer = _CursorTracer(self)
        self.connection_attributes = {k: k for k in ("database", "port", "host", "user")}

    def describe(self, connection: Any, args: tuple, kwargs: dict) -> None:
        """Span and metric attributes from the connection. Never the password or the DSN."""
        values = self.driver.read(connection, args, kwargs)
        values = {k: v.decode("utf-8", "replace") if isinstance(v, bytes) else v for k, v in values.items()}
        self.get_connection_attributes(SimpleNamespace(**values))
        self.metric_attributes = _sql_metrics.server_attributes(
            self.database_system, values["database"], values["host"], values["port"])

    def wrapped_connection(self, connect_method: Callable, args: tuple, kwargs: dict) -> Any:
        if not self.driver.active():  # uninstrumented under another tool's wrapper
            return connect_method(*args, **kwargs)
        return self._connect(self, connect_method, args, kwargs)


class _Untraced:
    """Stands in for an integration that could not be built: the driver's own connect."""

    @staticmethod
    def wrapped_connection(connect_method: Callable, args: tuple, kwargs: dict) -> Any:
        return connect_method(*args, **kwargs)


class _CursorProxy(dbapi.TracedCursorProxy):
    def __init__(self, cursor: Any, integration: _Integration) -> None:
        super().__init__(cursor, integration)
        self._self_integration = integration
        self._self_owned = False  # SQLAlchemy has the span of this cursor's statement

    def execute(self, *args: Any, **kwargs: Any) -> Any:
        return _traced_call(self._self_integration, self.__wrapped__, self._self_owned, "execute",
                            self.__wrapped__.execute, args, kwargs)

    def executemany(self, *args: Any, **kwargs: Any) -> Any:
        return _traced_call(self._self_integration, self.__wrapped__, self._self_owned, "executemany",
                            self.__wrapped__.executemany, args, kwargs)

    def callproc(self, *args: Any, **kwargs: Any) -> Any:
        return _traced_call(self._self_integration, self.__wrapped__, self._self_owned, "callproc",
                            self.__wrapped__.callproc, args, kwargs)

    def __next__(self) -> Any:
        return next(self.__wrapped__)

    def __exit__(self, *args: Any) -> Any:
        return self.__wrapped__.__exit__(*args)  # contrib drops the return value


class _ConnectionProxy(dbapi.TracedConnectionProxy):
    def cursor(self, *args: Any, **kwargs: Any) -> Any:
        cursor = self.__wrapped__.cursor(*args, **kwargs)
        try:
            return _CursorProxy(cursor, self._self_db_api_integration)
        except Exception as e:  # noqa: BLE001 - the driver's own cursor
            _contained(self._self_db_api_integration.driver.label, "cursor", "a cursor is not traced", e)
            return cursor

    def __exit__(self, *args: Any) -> Any:
        return self.__wrapped__.__exit__(*args)


def _same_name(cls: type, base: type) -> type:
    """``cls`` under the name of ``base``: ``repr()`` and logs do not change."""
    cls.__name__, cls.__qualname__, cls.__module__ = base.__name__, base.__qualname__, base.__module__
    cls.__doc__ = base.__doc__
    return cls


def _method(base: type, name: str, is_async: bool) -> Callable:
    original = getattr(base, name)

    @functools.wraps(original, updated=())
    def method(self: Any, *args: Any, **kwargs: Any) -> Any:
        return _traced_call(getattr(self.connection, _INTEGRATION, None), self, self._staffops_owned, name,
                            functools.partial(original, self), args, kwargs)

    @functools.wraps(original, updated=())
    async def async_method(self: Any, *args: Any, **kwargs: Any) -> Any:
        return await _traced_call_async(getattr(self.connection, _INTEGRATION, None), self, self._staffops_owned,
                                        name, functools.partial(original, self), args, kwargs)

    return async_method if is_async else method


@functools.lru_cache(maxsize=64)  # bounded: an application may create cursor classes
def _traced_cursor_class(base: type, is_async: bool) -> type:
    """``base`` with traced ``execute`` / ``executemany`` / ``callproc`` (psycopg 3 has no ``callproc``)."""
    namespace: dict = {_TRACED: True, "_staffops_owned": False}
    for name in ("execute", "executemany", "callproc"):
        if hasattr(base, name):
            namespace[name] = _method(base, name, is_async)
    return _same_name(type(base)(base.__name__, (base,), namespace), base)


def _traced_factory(driver: "_Driver", factory: Any, is_async: bool = False) -> Any:
    """The traced class of a cursor factory, or the factory itself when it is no class or cannot be subclassed."""
    if getattr(factory, _TRACED, False):
        return factory
    try:
        if not isinstance(factory, type):
            raise TypeError("not a class")
        return _traced_cursor_class(factory, is_async)
    except Exception as e:  # noqa: BLE001 - the application's own cursor
        _contained(driver.label, "cursor-factory", "the cursors of a cursor_factory are not traced", e)
        return factory


def _connect_proxied(integration: _Integration, connect_method: Callable, args: tuple, kwargs: dict) -> Any:
    """PyMySQL, mysqlclient: contrib's proxies."""
    connection = connect_method(*args, **kwargs)
    try:
        integration.describe(connection, args, kwargs)
        return _ConnectionProxy(connection, integration)
    except Exception as e:  # noqa: BLE001 - the connection is open: return it as it is
        _contained(integration.driver.label, "connection", "a connection is not traced", e)
        return connection


def _attach_psycopg(integration: _Integration, connection: Any, args: tuple, kwargs: dict, is_async: bool) -> Any:
    """psycopg 3: the connection itself, its two cursor factories traced (contrib leaves named cursors out)."""
    try:
        integration.describe(connection, args, kwargs)
        setattr(connection, _INTEGRATION, integration)
        for name in ("cursor_factory", "server_cursor_factory"):
            setattr(connection, name, _traced_factory(integration.driver, getattr(connection, name), is_async))
    except Exception as e:  # noqa: BLE001 - the connection is open: return it as it is
        _contained(integration.driver.label, "connection", "a connection is not traced", e)
    return connection


def _connect_psycopg(integration: _Integration, connect_method: Callable, args: tuple, kwargs: dict) -> Any:
    return _attach_psycopg(integration, connect_method(*args, **kwargs), args, kwargs, False)


async def _connect_psycopg_async(integration: _Integration, connect_method: Callable, args: tuple,
                                 kwargs: dict) -> Any:
    return _attach_psycopg(integration, await connect_method(*args, **kwargs), args, kwargs, True)


@functools.lru_cache(maxsize=1)
def _psycopg2_base() -> type:
    from psycopg2 import extensions

    class _Connection(extensions.connection):
        """Sits under the application's connection class, so its ``cursor()`` picks the factory first."""

        def cursor(self, *args: Any, **kwargs: Any) -> Any:
            integration = getattr(self, _INTEGRATION, None)
            if integration is not None:
                given = args[1] if len(args) > 1 else kwargs.get("cursor_factory")
                factory = _traced_factory(integration.driver, given or self.cursor_factory or extensions.cursor)
                if len(args) > 1:
                    args = (args[0], factory, *args[2:])
                else:
                    kwargs["cursor_factory"] = factory
            return super().cursor(*args, **kwargs)

    return _Connection


@functools.lru_cache(maxsize=64)
def _psycopg2_connection_class(base: type) -> type:
    from psycopg2 import extensions

    mixin = _psycopg2_base()
    bases = (mixin,) if base is extensions.connection else (base, mixin)
    return _same_name(type(base)(base.__name__, bases, {}), base)


def _connect_psycopg2(integration: _Integration, connect_method: Callable, args: tuple, kwargs: dict) -> Any:
    """psycopg2: a subclass of the connection class asked for, the only place that sees ``cursor(cursor_factory=)``."""
    traced_args, traced_kwargs = args, kwargs
    try:
        from psycopg2 import extensions

        base = (args[1] if len(args) > 1 else kwargs.get("connection_factory")) or extensions.connection
        if not (isinstance(base, type) and issubclass(base, extensions.connection)):
            raise TypeError("not a connection class")
        factory = _psycopg2_connection_class(base)
        if len(args) > 1:
            traced_args = (args[0], factory, *args[2:])
        else:
            traced_kwargs = {**kwargs, "connection_factory": factory}
    except Exception as e:  # noqa: BLE001 - the application's own factory
        _contained(integration.driver.label, "connection-factory", "the connections of a connection_factory are not traced", e)
        return connect_method(*args, **kwargs)
    connection = connect_method(*traced_args, **traced_kwargs)
    try:
        integration.describe(connection, args, kwargs)
        setattr(connection, _INTEGRATION, integration)
    except Exception as e:  # noqa: BLE001 - the connection is open: return it as it is
        _contained(integration.driver.label, "connection", "a connection is not traced", e)
    return connection


# ── connection values ───────────────────────────────────────────────────────


def _read_postgres(connection: Any, args: tuple, kwargs: dict) -> dict:
    """``connection.info`` (psycopg 2 and 3). A socket is ``<dir>/.s.PGSQL.<port>``, as on the SQLAlchemy path."""
    info = getattr(connection, "info", None)
    if info is None:  # psycopg2 2.7: the parameters without the password, as text
        given = connection.get_dsn_parameters()
        port = given.get("port")
        info = SimpleNamespace(host=given.get("host"), port=int(port) if port else None,
                               dbname=given.get("dbname"), user=given.get("user"))
    host, port = _sql_metrics.postgres_address(info)
    return {"database": info.dbname, "user": info.user, "host": host, "port": port}


def _read_pymysql(connection: Any, args: tuple, kwargs: dict) -> dict:
    values = {"database": connection.db, "user": connection.user, "host": connection.host, "port": connection.port}
    socket = getattr(connection, "unix_socket", None)
    if socket:  # PyMySQL then ignores host and port, which keep their defaults
        values.update(host=socket, port=None)
    return values


def _read_mysqlclient(connection: Any, args: tuple, kwargs: dict) -> dict:
    """The ``connect()`` arguments: mysqlclient keeps them on the connection only in late 2.2 releases."""
    positions = {"host": 0, "user": 1, "database": 3, "unix_socket": 5}  # 2 is the password: not read
    given = {name: args[i] for name, i in positions.items() if i < len(args)}
    host = given.get("host") or kwargs.get("host")
    socket = given.get("unix_socket") or kwargs.get("unix_socket")
    values = {
        "database": given.get("database") or kwargs.get("database") or kwargs.get("db"),
        "user": given.get("user") or kwargs.get("user"),
        "host": host,
        "port": getattr(connection, "port", None) if host else None,
    }
    if socket and host in (None, "", "localhost"):
        values.update(host=socket, port=None)
    return values


# ── drivers ─────────────────────────────────────────────────────────────────


class _Driver:
    """One row of the design's driver table."""

    def __init__(self, label: str, module: str, instrumentation: str, instrumentor: str, system: str,
                 targets: tuple, read: Callable) -> None:
        self.label = label
        self.module = module
        self.instrumentation = instrumentation
        self.instrumentor_name = instrumentor
        self.system = system
        self.targets = targets  # (attribute path of the owner in the module, connect function)
        self.read = read
        self.instrumentor: Any = None
        self.error: Any = ()  # the PEP 249 Error of the driver
        self.wrappers: list = []  # the functions wrap_connect put on the targets for the helper
        self.originals: list = []  # (owner, its connect before)

    def active(self) -> bool:
        """False after ``uninstrument()``: open connections stop being traced too."""
        return self.instrumentor is not None and self.instrumentor.is_instrumented_by_opentelemetry

    def restore(self) -> None:
        """Put the original connect functions back, where nobody wrapped on top of the helper.

        Not contrib's ``unwrap_connect``: on a class it leaves a method bound to that class, so a
        subclass of ``psycopg.Connection`` would connect as ``psycopg.Connection``.
        """
        for (owner, original), wrapper in zip(self.originals, self.wrappers):
            if getattr(owner.connect, "_self_wrapper", None) is wrapper:
                setattr(owner, "connect", original)
        self.originals, self.wrappers = [], []
        vars(self.instrumentor).pop("_uninstrument", None)

    def installed(self) -> bool:
        """The helper's wrapper is on a connect function and the driver is instrumented."""
        return self.active() and any(
            w in self.wrappers for owner, _ in self.originals for w in _wrappers(owner.connect))

    def uninstrument(self) -> None:
        if self.installed():
            self.instrumentor.uninstrument()  # restore(), see _instrument

    def sql_module(self) -> Any:
        return sys.modules.get(f"{self.module}.sql")


DRIVERS = (
    _Driver("PyMySQL", "pymysql", "opentelemetry.instrumentation.pymysql", "PyMySQLInstrumentor", "mysql",
            (("", _connect_proxied),), _read_pymysql),
    _Driver("mysqlclient", "MySQLdb", "opentelemetry.instrumentation.mysqlclient", "MySQLClientInstrumentor", "mysql",
            (("", _connect_proxied),), _read_mysqlclient),
    _Driver("psycopg2", "psycopg2", "opentelemetry.instrumentation.psycopg2", "Psycopg2Instrumentor", "postgresql",
            (("", _connect_psycopg2),), _read_postgres),
    _Driver("psycopg", "psycopg", "opentelemetry.instrumentation.psycopg", "PsycopgInstrumentor", "postgresql",
            (("", _connect_psycopg), ("Connection", _connect_psycopg), ("AsyncConnection", _connect_psycopg_async)),
            _read_postgres),
)

_lock = threading.Lock()


def _wrappers(function: Any) -> list:
    """The contrib dbapi wrappers in the ``__wrapped__`` chain (``wrap_connect`` / ``trace_integration``)."""
    found = []
    for _ in range(32):
        wrapper = getattr(function, "_self_wrapper", None)
        if getattr(wrapper, "__module__", None) == dbapi.__name__:
            found.append(wrapper)
        function = getattr(function, "__wrapped__", None)
        if function is None:
            break
    return found


def _factory(driver: _Driver, connect: Callable) -> Callable:
    def build(*args: Any, **kwargs: Any) -> Any:
        try:
            return _Integration(driver, connect, *args, **kwargs)
        except Exception as e:  # noqa: BLE001 - the application's connect goes on
            _contained(driver.label, "integration", "a connection is not traced", e)
            return _Untraced

    return build


def _import(driver: _Driver) -> tuple[Any, Any, str] | None:
    """The driver module, its contrib instrumentor and version; None when one of them is not installed."""
    try:
        if importlib.util.find_spec(driver.module) is None:
            return None
        module = importlib.import_module(driver.module)
    except (ImportError, ValueError):  # a driver without its C library (nobody can use it), a module without a spec
        return None
    if module.__name__ != driver.module:  # pymysql.install_as_MySQLdb()
        return None
    try:
        contrib = importlib.import_module(driver.instrumentation)
    except ModuleNotFoundError:
        return None
    return module, getattr(contrib, driver.instrumentor_name)(), getattr(contrib, "__version__", "")


def _instrument(driver: _Driver) -> Any:
    """Wrap the connect functions of ``driver``; the driver when this call did, else None."""
    found = _import(driver)
    if found is None:
        return None
    module, instrumentor, version = found
    owners = [(getattr(module, path) if path else module, connect) for path, connect in driver.targets]
    present = [w for owner, _ in owners for w in _wrappers(owner.connect)]
    if any(w in driver.wrappers for w in present):
        return None
    if instrumentor.is_instrumented_by_opentelemetry or present:
        warn_once_per_process(
            _log, f"sql:driver:{driver.module}:instrumented-without-wrapper",
            "[OtelHelper] %s is already instrumented without the helper: its spans keep the instrumentation's "
            "own rules (error text in the status, no db.client.operation.duration of the helper, a second span "
            "under SQLAlchemy). Call instrument_sql() (or setup_telemetry()) before instrumenting it elsewhere.",
            driver.label)
        return None
    if get_dependency_conflicts(instrumentor.instrumentation_dependencies()) is not None:
        warn_if_unsupported(instrumentor)
        return None
    kwargs = {"tracer_provider": wrapped_instrument_kwargs()["tracer_provider"],
              "meter_provider": metrics.NoOpMeterProvider()}
    driver.instrumentor, driver.wrappers, driver.originals = instrumentor, [], []
    driver.error = module.Error
    try:
        for owner, connect in owners:
            original = vars(owner)["connect"]
            dbapi.wrap_connect(driver.instrumentation, owner, "connect", driver.system, version=version,
                               db_api_integration_factory=_factory(driver, connect), **kwargs)
            wrappers = _wrappers(owner.connect)
            if not wrappers:  # wrap_connect logs its own failure and returns
                raise TypeError("connect was not wrapped")
            driver.wrappers.append(wrappers[0])
            driver.originals.append((owner, original))
    except Exception:
        driver.restore()
        raise
    # A later instrument() of the application then does nothing (upstream warns), and its uninstrument()
    # runs restore() instead of contrib's unwrapping.
    instrumentor._uninstrument = lambda **_kwargs: driver.restore()
    instrumentor._is_instrumented_by_opentelemetry = True
    return driver


def instrument_drivers(instrumented: list | None = None) -> list:
    """Instrument every installed driver of :data:`DRIVERS`.

    Appends the drivers turned on to ``instrumented`` and returns it; a driver's ``uninstrument()`` undoes it.
    A driver that is not installed is skipped silently, one the application
    instrumented itself with a warning. Never raises.
    """
    instrumented = [] if instrumented is None else instrumented
    with _lock:
        for driver in DRIVERS:
            try:
                if not _install_sqlalchemy_listeners():
                    return instrumented
                done = _instrument(driver)
            except Exception as e:  # noqa: BLE001 - a layout this helper does not know
                _contained(driver.label, "instrument", "the driver is not instrumented", e)
                continue
            if done is not None:
                instrumented.append(done)
    return instrumented


def any_active() -> bool:
    """Whether the helper instruments at least one driver."""
    return any(d.installed() for d in DRIVERS)


# ── SQLAlchemy on top ───────────────────────────────────────────────────────


def _mark_cursor(cursor: Any, context: Any) -> None:
    """The cursor of a statement whose span contrib sqlalchemy started (``context._otel_span``)."""
    try:
        owned = getattr(context, "_otel_span", None) is not None
        for _ in range(3):
            if type(cursor) is _CursorProxy:
                cursor._self_owned = owned
                return
            if getattr(type(cursor), _TRACED, False):
                cursor._staffops_owned = owned
                return
            cursor = getattr(cursor, "_cursor", None)  # SQLAlchemy's asyncio adapters
            if cursor is None:
                return
    except Exception as e:  # noqa: BLE001 - a listener must not change the call
        _contained("SQLAlchemy", "cursor", "a SQLAlchemy statement may have a second span", e)


def _do_execute(cursor: Any, statement: Any, parameters: Any, context: Any) -> None:
    _mark_cursor(cursor, context)


def _do_execute_no_params(cursor: Any, statement: Any, context: Any) -> None:
    _mark_cursor(cursor, context)


_pool_lock = threading.Lock()


def _set_in_pool(dbapi_connection: Any, record: Any, event: str) -> None:
    """The connection is in the pool while nobody has it checked out.

    Counted on ``reset``, which every return fires first; StaticPool fires one ``checkin`` for two
    returns. A connection that ends without one (``invalidate``) is closed by SQLAlchemy.
    """
    try:
        connection = dbapi_connection
        if type(connection) is not _ConnectionProxy:
            connection = getattr(record, "driver_connection", None) or connection  # asyncio: the adapted one
        integration = (connection._self_db_api_integration if type(connection) is _ConnectionProxy
                       else getattr(connection, _INTEGRATION, None))
        if integration is None:
            return
        with _pool_lock:
            if event == "connect":
                integration.checkouts = 0
            elif event == "checkout":
                integration.checkouts += 1
            else:
                integration.checkouts = max(integration.checkouts - 1, 0)
            integration.in_pool = integration.checkouts == 0
    except Exception as e:  # noqa: BLE001 - a listener must not change the call
        _contained("SQLAlchemy", "pool", "a SQLAlchemy pool query may have a span", e)


def _pool_reset(dbapi_connection: Any, *state: Any) -> None:
    """The connection goes back: SQLAlchemy's reset statements run before ``checkin`` (MySQL isolation level).

    ``*state``: the record and, from SQLAlchemy 2.0, the reset state (two named arguments would select
    the deprecated signature there).
    """
    _set_in_pool(dbapi_connection, state[0] if state else None, "reset")


def _pool_connect(dbapi_connection: Any, connection_record: Any) -> None:
    _set_in_pool(dbapi_connection, connection_record, "connect")


def _pool_checkout(dbapi_connection: Any, connection_record: Any, connection_proxy: Any) -> None:
    _set_in_pool(dbapi_connection, connection_record, "checkout")


_listening = [False]


def _install_sqlalchemy_listeners() -> bool:
    """Listen once per process; True when no second span is possible (also without SQLAlchemy)."""
    if _listening[0]:
        return True
    try:
        from sqlalchemy import event
        from sqlalchemy.engine import Engine
        from sqlalchemy.pool import Pool
    except ImportError:
        return True
    try:
        event.listen(Engine, "do_execute", _do_execute)
        event.listen(Engine, "do_executemany", _do_execute)
        event.listen(Engine, "do_execute_no_params", _do_execute_no_params)
        event.listen(Pool, "connect", _pool_connect)
        event.listen(Pool, "checkout", _pool_checkout)
        event.listen(Pool, "reset", _pool_reset)
    except Exception as e:  # noqa: BLE001 - an event this SQLAlchemy does not have
        _contained("SQLAlchemy", "listeners", "database drivers are not instrumented: SQLAlchemy statements "
                   "would have two spans", e)
        return False
    _listening[0] = True
    return True
