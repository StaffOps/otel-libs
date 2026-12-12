"""Query summary and span name of SQL query spans (contract design D16, amendment of 2026-12-01, task A57).

Semantic conventions v1.45 database spans: a query span is named
``{db.query.summary}``; instrumentations that parse the query SHOULD generate
the summary — its operations and targets in order, as written, at most 255
characters, never cut inside a part. Without a summary the name is the
target, else ``db.system.name``. The helper never derives ``db.operation.name``
or ``db.collection.name`` from the text (semconv: SHOULD NOT for systems with
multi-operation queries).

The same rules (rule QS) run in Go (``ext/otelsql/summary.go``), Node.js
(``-sql``) and .NET (``DbSpanRules``); ``parity/sql-query-summary.json`` holds the
shared vectors every language's tests read. Only the first 65 536 characters
of a text are read, and results for texts up to 4 096 characters are cached
(512 entries): the parse runs on the application thread when a span ends. The
cached texts stay in process memory and are never exported.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Any, Mapping

MAX_SUMMARY = 255
MAX_QUERY_CHARS = 65536
_CACHE_MAX_CHARS = 4096

_OTHER, _POSTGRESQL, _MYSQL = 0, 1, 2
_WORD, _QUOTED, _PUNCT, _NUMBER = 0, 1, 2, 3

# Word characters: ASCII letters, "_", and every non-ASCII character but U+00A0
# (whitespace here, as the ASCII set).
_W = "A-Za-z_\x80-\x9f\xa1-\U0010ffff"
_SPACE_RUN = re.compile("[ \t\n\r\x0b\x0c\xa0]+")
_ASCII_SPACE = frozenset(" \t\n\r\x0b\x0c")
_WORD_RUN = re.compile(f"[{_W}][{_W}0-9$]*")
_NUMBER_RUN = re.compile(f"[0-9][{_W}0-9$.]*")
_PARAM_RUN = re.compile(r"\$[0-9]+")
_DOLLAR_TAG = re.compile(f"\\$(?:[{_W}][{_W}0-9]*)?\\$")


def _dialect(system: Any) -> int:
    if system == "postgresql":
        return _POSTGRESQL
    if system in ("mysql", "mariadb"):
        return _MYSQL
    return _OTHER


def _word_part(c: str) -> bool:
    return _WORD_RUN.match(c) is not None or c == "$" or "0" <= c <= "9"


def _skip_block_comment(text: str, i: int, nested: bool) -> int:
    """Index after the comment at ``i`` (``/*``); PostgreSQL comments nest. -1: unterminated."""
    if not nested:
        end = text.find("*/", i + 2)
        return -1 if end < 0 else end + 2
    depth, j = 0, i
    while True:
        open_at = text.find("/*", j)
        close_at = text.find("*/", j)
        if close_at < 0:
            return -1
        if 0 <= open_at < close_at:
            depth += 1
            j = open_at + 2
        else:
            depth -= 1
            j = close_at + 2
            if depth == 0:
                return j


_STOP_BACKSLASH = {c: re.compile("[\\\\" + re.escape(c) + "]") for c in ("'", '"', "`", "]")}


def _skip_quoted(text: str, i: int, closer: str, backslash: bool) -> int:
    """Index after the quoted text at ``i`` (a doubled closer is text). -1: unterminated.

    Linear: each search resumes where the previous one stopped.
    """
    j, n = i + 1, len(text)
    stop = _STOP_BACKSLASH[closer] if backslash else None
    while j < n:
        if stop is not None:
            m = stop.search(text, j)
            if m is None:
                return -1
            k = m.start()
            if text[k] == "\\":
                j = k + 2
                continue
        else:
            k = text.find(closer, j)
            if k < 0:
                return -1
        if k + 1 < n and text[k + 1] == closer:
            j = k + 2
            continue
        return k + 1
    return -1


def _lex(text: str, dialect: int) -> list[tuple[int, str]]:
    """Tokens of ``text``; comments and literals are dropped, an unterminated one ends the stream.

    So does a ``'...'`` string (or a MySQL ``"..."`` string) holding a backslash,
    in every dialect: whether it escapes the quote depends on server settings
    (``standard_conforming_strings``, ``NO_BACKSLASH_ESCAPES``), so nothing after
    it is read (fail closed).
    """
    toks: list[tuple[int, str]] = []
    append = toks.append
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        m = _SPACE_RUN.match(text, i)
        if m:
            i = m.end()
        elif (c == "-" and nxt == "-" and (dialect != _MYSQL or i + 2 >= n or text[i + 2] in _ASCII_SPACE)) or (
                c == "#" and dialect == _MYSQL):
            nl = text.find("\n", i)
            if nl < 0:
                return toks
            i = nl + 1
        elif c == "/" and nxt == "*":
            i = _skip_block_comment(text, i, dialect == _POSTGRESQL)
            if i < 0:
                return toks
        elif c == "'" or (c == '"' and dialect == _MYSQL):
            end = _skip_quoted(text, i, c, False)
            if end < 0 or text.find("\\", i, end) >= 0:
                return toks
            i = end
        elif c in ('"', "`") or (c == "[" and dialect == _OTHER):
            end = _skip_quoted(text, i, "]" if c == "[" else c, False)
            if end < 0:
                return toks
            append((_QUOTED, text[i:end]))
            i = end
        elif c == "$" and dialect == _POSTGRESQL and "0" <= nxt <= "9":
            m = _PARAM_RUN.match(text, i)
            append((_NUMBER, m.group()))  # type: ignore[union-attr]
            i = m.end()  # type: ignore[union-attr]
        elif c == "$" and dialect == _POSTGRESQL and (m := _DOLLAR_TAG.match(text, i)):
            tag = m.group()
            end = text.find(tag, m.end())
            if end < 0:
                return toks
            i = end + len(tag)
        elif c in ("E", "e") and nxt == "'" and dialect == _POSTGRESQL and (i == 0 or not _word_part(text[i - 1])):
            i = _skip_quoted(text, i + 1, "'", True)
            if i < 0:
                return toks
        elif (m := _WORD_RUN.match(text, i)):
            append((_WORD, m.group()))
            i = m.end()
        elif "0" <= c <= "9":
            m = _NUMBER_RUN.match(text, i)
            append((_NUMBER, m.group()))  # type: ignore[union-attr]
            i = m.end()  # type: ignore[union-attr]
        else:
            append((_PUNCT, c))
            i += 1
    return toks


def _words(*words: str) -> frozenset[str]:
    return frozenset(words)


_DDL = _words("CREATE", "ALTER", "DROP", "TRUNCATE")
_ROUTINES = _words("CALL", "EXEC", "EXECUTE")
_COMMANDS = _words(
    "BEGIN", "START", "COMMIT", "END", "ROLLBACK", "SAVEPOINT", "RELEASE", "SET", "SHOW", "RESET", "USE",
    "EXPLAIN", "ANALYZE", "VACUUM", "GRANT", "REVOKE", "LOCK", "COPY", "PREPARE", "DEALLOCATE", "DECLARE",
    "FETCH", "CLOSE", "LISTEN", "NOTIFY", "UNLISTEN", "DISCARD", "COMMENT", "REFRESH", "CLUSTER", "REINDEX",
    "CHECKPOINT", "DO", "PRAGMA", "ATTACH", "DETACH",
)
_DML = _words("SELECT", "INSERT", "UPDATE", "DELETE", "MERGE", "REPLACE")
_SET_OPS = _words("UNION", "INTERSECT", "EXCEPT", "MINUS")
_SET_QUANTS = _words("ALL", "DISTINCT")
_NOT_OP_AFTER = _words("DO", "KEY", "FOR", "ON", "THEN", "AS", "SELECT", "WHERE", "AND", "OR", "BY")
_NOT_OP_BEFORE = _words("FROM", "AS")
_DDL_MODS = _words("OR", "REPLACE", "TEMP", "TEMPORARY", "UNIQUE", "UNLOGGED", "GLOBAL", "LOCAL")
_DDL_SKIP = _words("IF", "NOT", "EXISTS", "CONCURRENTLY", "ONLY", "ON")
_PRINCIPALS = _words("USER", "ROLE", "LOGIN", "GROUP")
_INSERT_SKIP = _words("INTO", "IGNORE", "LOW_PRIORITY", "DELAYED", "HIGH_PRIORITY", "OR", "REPLACE", "ROLLBACK",
                      "ABORT", "FAIL")
_UPDATE_SKIP = _words("ONLY", "LOW_PRIORITY", "IGNORE", "OR", "REPLACE", "ROLLBACK", "ABORT", "FAIL")
_DELETE_SKIP = _words("LOW_PRIORITY", "QUICK", "IGNORE", "FROM", "ONLY")
_FROM_SKIP = _words("ONLY", "LATERAL")
_QUERY_STARTS = _words("SELECT", "WITH")
_CTE_BODIES = _words("INSERT", "UPDATE", "DELETE", "MERGE")
_AS = _words("AS")
_TABLE = _words("TABLE")
_INTO = _words("INTO")
_NOT_AN_ALIAS = _words(
    "WHERE", "JOIN", "INNER", "LEFT", "RIGHT", "FULL", "CROSS", "OUTER", "NATURAL", "ON", "USING", "GROUP",
    "ORDER", "HAVING", "LIMIT", "OFFSET", "UNION", "INTERSECT", "EXCEPT", "MINUS", "SET", "VALUES", "RETURNING",
    "FOR", "WINDOW", "FETCH", "SELECT", "INSERT", "UPDATE", "DELETE", "MERGE", "WITH", "LATERAL", "TABLESAMPLE",
    "STRAIGHT_JOIN", "PARTITION", "USE", "FORCE", "IGNORE", "INTO", "WHEN", "THEN", "ELSE", "END", "AND", "OR",
    "NOT", "DO", "CONNECT", "START", "QUALIFY", "PIVOT", "UNPIVOT", "OUTPUT", "OPTION", "LOCK", "AS", "FROM", "TABLE",
)
_LOWER = re.compile("[a-z]+")


def _upper(s: str) -> str:
    """ASCII upper case (str.upper() maps non-ASCII letters too)."""
    return s.upper() if s.isascii() else _LOWER.sub(lambda m: m.group().upper(), s)


class _Summarizer:
    def __init__(self, toks: list[tuple[int, str]]) -> None:
        self.toks = toks
        self.pos = 0
        self.parts: list[str] = []
        self.size = 0
        self.full = False

    def peek(self, off: int = 0) -> tuple[int, str] | None:
        p = self.pos + off
        return self.toks[p] if 0 <= p < len(self.toks) else None

    def word(self, off: int, words: frozenset[str]) -> bool:
        t = self.peek(off)
        return t is not None and t[0] == _WORD and _upper(t[1]) in words

    def punct(self, off: int, p: str) -> bool:
        t = self.peek(off)
        return t is not None and t[0] == _PUNCT and t[1] == p

    def skip_words(self, words: frozenset[str]) -> None:
        while self.word(0, words):
            self.pos += 1

    def name(self) -> str:
        t = self.peek()
        if t is None or t[0] not in (_WORD, _QUOTED) or (t[0] == _WORD and _upper(t[1]) in _NOT_AN_ALIAS):
            return ""  # a clause keyword is never a name (an unquoted reserved word)
        parts = [t[1]]
        self.pos += 1
        while self.punct(0, "."):
            nxt = self.peek(1)
            if nxt is None or nxt[0] not in (_WORD, _QUOTED):
                break
            parts.append(nxt[1])
            self.pos += 2
        return ".".join(parts)

    def table_name(self) -> str:
        """A FROM / JOIN / USING target; a name followed by ``(`` (a table function) is none."""
        name = self.name()
        return "" if name and self.punct(0, "(") else name

    def parenthesized_name(self) -> str:
        """A name, or ``(name)`` (``UPDATE (orders) SET ...``)."""
        if not self.punct(0, "("):
            return self.name()
        start = self.pos
        self.pos += 1
        name = self.name()
        if name and self.punct(0, ")"):
            self.pos += 1
            return name
        self.pos = start
        return ""

    def skip_alias(self) -> None:
        if self.word(0, _AS):
            self.pos += 1
            t = self.peek()
            if t is not None and t[0] in (_WORD, _QUOTED):
                self.pos += 1
            return
        t = self.peek()
        if t is not None and (t[0] == _QUOTED or (t[0] == _WORD and _upper(t[1]) not in _NOT_AN_ALIAS)):
            self.pos += 1

    def skip_statement(self) -> None:
        toks, n = self.toks, len(self.toks)
        while self.pos < n and toks[self.pos] != (_PUNCT, ";"):
            self.pos += 1

    def emit(self, part: str) -> None:
        if not part or self.full:
            return
        n = len(part) + (1 if self.parts else 0)
        if self.size + n > MAX_SUMMARY:
            self.full = True
            return
        self.parts.append(part)
        self.size += n

    def at_query_start(self, stmt_start: bool) -> bool:
        if stmt_start or self.punct(-2, "(") or self.word(-2, _SET_OPS):
            return True
        return self.word(-2, _SET_QUANTS) and self.word(-3, _SET_OPS)

    def is_operation(self, kw: str, dialect: int, stmt_start: bool) -> bool:
        if self.at_query_start(stmt_start):
            return True
        if (kw == "REPLACE" or (kw == "INSERT" and dialect == _MYSQL)) and self.punct(0, "("):
            return False  # the REPLACE(...) / MySQL INSERT(...) string functions
        prev = self.peek(-2)
        if prev is not None:
            if prev[0] == _WORD and _upper(prev[1]) in _NOT_OP_AFTER:
                return False
            if prev[0] == _PUNCT and prev[1] != ")":
                return False
        nxt = self.peek()
        if nxt is not None:
            if nxt[0] == _PUNCT and nxt[1] in (",", ")", "=", ";"):
                return False
            if nxt[0] == _WORD and _upper(nxt[1]) in _NOT_OP_BEFORE:
                return False
        return True

    def ddl(self) -> None:
        op = self.toks[self.pos][1]
        kw = _upper(op)
        typ = ""
        self.pos += 1
        if kw == "TRUNCATE":
            if self.word(0, _TABLE):
                op += " " + self.toks[self.pos][1]
                self.pos += 1
        else:
            self.skip_words(_DDL_MODS)
            t = self.peek()
            if t is not None and t[0] == _WORD:
                op += " " + t[1]
                typ = _upper(t[1])
                self.pos += 1
                if typ == "MATERIALIZED":
                    nxt = self.peek()
                    if nxt is not None and nxt[0] == _WORD:
                        op += " " + nxt[1]
                        self.pos += 1
        self.emit(op)
        self.skip_words(_DDL_SKIP)
        if typ in _PRINCIPALS:
            return  # CREATE USER alice: a principal's name can be personal data, never a target
        self.emit(self.name())


def _summarize(text: str, system: Any) -> str:
    dialect = _dialect(system)
    if text.startswith("\ufeff"):
        text = text[1:]
    s = _Summarizer(_lex(text[:MAX_QUERY_CHARS], dialect))
    toks = s.toks
    parens: list[bool] = []  # one per open parenthesis: True when it opens a query
    start = True
    while s.pos < len(toks) and not s.full:
        kind, value = toks[s.pos]
        if kind == _PUNCT:
            if value == ";":
                start = True
                parens.clear()
            else:
                if value == "(":
                    parens.append(s.word(1, _QUERY_STARTS) or (s.word(1, _CTE_BODIES) and s.word(-1, _AS)))
                elif value == ")" and parens:
                    parens.pop()
                start = False
            s.pos += 1
            continue
        if kind != _WORD:
            start = False
            s.pos += 1
            continue
        kw = _upper(value)
        stmt_start = start
        if start:
            start = False
            if kw in _DDL:
                s.ddl()
                s.skip_statement()
                continue
            if kw in _ROUTINES or kw == "TABLE":
                s.pos += 1
                s.emit(value)
                s.emit(s.name())
                s.skip_statement()
                continue
            if kw in _COMMANDS:
                s.emit(value)
                s.skip_statement()
                continue
            if kw != "WITH" and kw not in _DML:
                s.skip_statement()
                continue
        s.pos += 1
        if parens and not parens[-1]:
            continue
        if kw in _DML:
            if not s.is_operation(kw, dialect, stmt_start):
                continue
            s.emit(value)
            if kw in ("INSERT", "REPLACE"):
                s.skip_words(_INSERT_SKIP)
                s.emit(s.name())
            elif kw == "UPDATE":
                s.skip_words(_UPDATE_SKIP)
                s.emit(s.parenthesized_name())
            elif kw == "DELETE":
                s.skip_words(_DELETE_SKIP)
                s.emit(s.name())
            elif kw == "MERGE":
                s.skip_words(_INTO)
                s.emit(s.name())
        elif kw == "FROM":
            while True:
                s.skip_words(_FROM_SKIP)
                target = s.table_name()
                if not target:
                    break
                s.emit(target)
                s.skip_alias()
                if not s.punct(0, ","):
                    break
                s.pos += 1
        elif kw in ("JOIN", "USING"):
            s.skip_words(_FROM_SKIP)
            target = s.table_name()
            if target:
                s.emit(target)
                s.skip_alias()
    return " ".join(s.parts)


_summarize_cached = lru_cache(maxsize=512)(_summarize)


def query_summary(text: Any, system: Any, cache: bool = True) -> str:
    """The helper's ``db.query.summary`` of a SQL text ("" when it finds none); ``system`` is ``db.system.name``.

    ``cache=False`` for a text that holds values: it is not kept in memory.
    """
    if not isinstance(text, str):
        return ""
    if not cache or len(text) > _CACHE_MAX_CHARS or not isinstance(system, (str, type(None))):
        return _summarize(text, system)
    return _summarize_cached(text, system)


def _text(value: Any) -> str:
    if value is None or isinstance(value, bool):
        return ""
    return value if isinstance(value, str) else str(value)


def query_span_name(attributes: Mapping[str, Any]) -> str:
    """The span name of a SQL query span without a summary: the target, else ``db.system.name``.

    Target: ``db.collection.name``, ``db.stored_procedure.name``, ``db.namespace``
    (not for SQLite, whose value is a file path in contrib), then
    ``server.address`` with ``:server.port`` when known; the system is
    ``db.system.name``, else the legacy ``db.system``. ``db.operation.name`` is
    never read (contrib sqlalchemy derives it from the text; the helper drops it).
    """
    for key in ("db.collection.name", "db.stored_procedure.name"):
        value = _text(attributes.get(key))
        if value:
            return value
    system = _text(attributes.get("db.system.name")) or _text(attributes.get("db.system"))
    namespace = _text(attributes.get("db.namespace"))
    if namespace and system != "sqlite":
        return namespace
    address = _text(attributes.get("server.address"))
    if address:
        port = _text(attributes.get("server.port"))
        return f"{address}:{port}" if port else address
    return system
