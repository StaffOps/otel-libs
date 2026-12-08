"""Row values a driver's converters reject (owner ruling of 2026-12-08, specs/semconv-v1.45 SV-D8).

A value the application fails to convert is not a database failure, and row
values never go into telemetry. PyMySQL, mysqlclient, aiomysql, asyncmy and
asyncpg convert rows inside ``execute`` (``fetch``); SQLAlchemy's
``psycopg_async`` adapter fetches all rows inside its ``execute``. An exception
that left one of those functions is known by the function in its traceback.
Checked with PyMySQL 1.0.2 / 1.2.4, mysqlclient 2.1.1 / 2.3.2, psycopg 3.1.18 /
3.3.10, aiomysql 0.2.0 / 0.3.2, asyncmy 0.2.9 / 0.2.18 and asyncpg 0.29.0 /
0.32.0; check them when a driver is raised. The rule is shared by the raw
drivers (:mod:`_dbapi`) and the SQLAlchemy path (:mod:`_db_status`).
"""

from __future__ import annotations

#: The server answered the statement: no failure, no record.
ANSWERED = "answered"
#: The value stopped the call before its statement, or all of its statements, ran: a failure whose
#: record has no exception text.
INCOMPLETE = "incomplete"

# Functions that only convert rows already read from the network. Names are the last segment:
# Cython writes the qualified one (asyncmy.connection.MySQLResult._read_row_from_packet).
_CONVERT = frozenset({
    ("pymysql.connections", "_read_row_from_packet"),
    ("pymysql.cursors", "_do_get_result"),
    ("MySQLdb.cursors", "_post_get_result"),
    ("aiomysql.connection", "_read_row_from_packet"),
})
# Functions that convert rows and also read, or report broken packets: an error of the driver,
# the server or the socket is not a conversion.
_READ_AND_CONVERT = frozenset({
    ("MySQLdb.cursors", "_fetch_row"),
    ("psycopg.cursor_async", "fetchall"),
    ("aiomysql.cursors", "_do_get_result"),
    ("asyncmy.cursors", "_do_get_result"),
    ("asyncmy.connection", "_read_row_from_packet"),
    ("asyncmy.protocol", "_parse_row"),
    ("asyncmy.protocol", "_parse_binary_row"),
    ("asyncpg.protocol.protocol", "decode"),
})
# Not a value although it left one of those: a broken packet, SHOW WARNINGS sent by _do_get_result.
_NOT_A_VALUE = frozenset({("aiomysql.cursors", "_show_warnings"), ("asyncmy.cursors", "_show_warnings")})
# Leftover results are read before the new statement is sent; executemany stops at the first error.
_UNFINISHED = frozenset(
    (module, name) for module in ("pymysql.cursors", "MySQLdb.cursors", "aiomysql.cursors", "asyncmy.cursors")
    for name in ("_nextset", "nextset", "executemany"))
_DRIVER_ERRORS = frozenset({"MySQLError", "OperationalError", "InterfaceError", "InternalError", "InternalClientError"})


def _from_the_driver(error: BaseException) -> bool:
    return (isinstance(error, (OSError, EOFError)) or getattr(error, "sqlstate", None) is not None
            or any(cls.__name__ in _DRIVER_ERRORS for cls in type(error).__mro__))


def rejected_row_value(error: BaseException | None) -> str | None:
    """:data:`ANSWERED`, :data:`INCOMPLETE`, or None when ``error`` is not a rejected row value."""
    if not isinstance(error, Exception):
        return None
    converting = reading = unfinished = False
    tb = error.__traceback__
    while tb is not None:
        module = tb.tb_frame.f_globals.get("__name__")
        frame = (module, tb.tb_frame.f_code.co_name.rpartition(".")[2])
        if frame in _CONVERT:
            converting = True
        elif frame in _READ_AND_CONVERT:
            reading = True
        elif frame in _UNFINISHED:
            unfinished = True
        elif frame in _NOT_A_VALUE or (converting and module == "pymysql.protocol"):
            return None
        tb = tb.tb_next
    if converting or (reading and not _from_the_driver(error)):
        return INCOMPLETE if unfinished else ANSWERED
    return None
