"""A57 (2026-12-01): SQL query span names per semconv v1.45 (contract design D16 amendment).

- ``query_summary`` / ``query_span_name`` against the shared vectors
  (``parity/sql-query-summary.json``, read by every language's tests).
- The end hook of the SQLAlchemy tracer wrapper names a query span by its
  ``db.query.summary`` (else the fallback) and leaves ``connect`` alone.
- Real SQLAlchemy + SQLite through ``instrument_sql()``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind

from staffops_otel_helper._db_status import _drop_error_description, _name_query_span
from staffops_otel_helper._sql_summary import query_span_name, query_summary


def _vectors() -> dict:
    cases = os.environ.get("PARITY_CASES")
    path = (Path(cases).parent if cases else Path(__file__).resolve().parents[2] / "parity") / "sql-query-summary.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["summaries"] and data["names"]
    return data


_VECTORS = _vectors()


def _query(case: dict) -> str:
    if "repeat" in case:
        return "".join(text * count for text, count in case["repeat"])
    return case["query"]


@pytest.mark.parametrize("case", _VECTORS["summaries"], ids=[c["id"] for c in _VECTORS["summaries"]])
def test_query_summary_shared_vectors(case):
    assert query_summary(_query(case), case["system"]) == (case["summary"] or "")


@pytest.mark.parametrize("case", _VECTORS["names"], ids=[c["id"] for c in _VECTORS["names"]])
def test_query_span_name_shared_vectors(case):
    assert query_span_name(case["attributes"]) == case["name"]


def test_skip_quoted_is_linear_with_many_backslashes():
    """Review HIGH: an E'...' string full of backslash escapes is scanned once (64K characters).

    A generous bound only: the quadratic scan took about 0.3 s per call, a linear one milliseconds.
    """
    import time

    text = "SELECT E'\U0001F600" + "\\x" * 32000 + "' FROM t"
    start = time.perf_counter()
    for _ in range(5):
        assert query_summary(text, "postgresql") == "SELECT t"
    assert time.perf_counter() - start < 1.0


def test_query_summary_and_name_non_string_inputs():
    assert query_summary(None, "postgresql") == ""
    assert query_summary(b"SELECT 1", "postgresql") == ""
    # server.port is an int on contrib spans; bool and None are absent
    assert query_span_name({"db.system.name": "postgresql", "server.address": "db", "server.port": 5432}) == "db:5432"
    assert query_span_name({"db.system.name": "postgresql", "server.address": "db", "server.port": True}) == "db"
    assert query_span_name({"db.system.name": None}) == ""
    assert query_span_name({"db.system": "mysql"}) == "mysql"  # the legacy key when the new one is absent
    assert query_span_name({"db.system": "sqlite", "db.namespace": "/data/a.db"}) == "sqlite"


def _tracer():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    return provider.get_tracer("t"), exporter



def test_end_hook_names_query_spans():
    tracer, exporter = _tracer()
    base = {"db.system.name": "postgresql", "db.namespace": "demo_python", "db.operation.name": "INSERT demo_python"}
    cases = [
        ({**base, "db.query.text": "INSERT INTO orders (id) VALUES (%(id)s)"}, "INSERT orders", "INSERT orders"),
        ({**base, "db.statement": "SELECT * FROM orders"}, "SELECT orders", "SELECT orders"),  # legacy key only
        ({**base, "db.query.text": "VALUES (1)"}, "demo_python", None),  # no summary: db.namespace
        ({"db.system": "mysql", "db.query.text": "SELECT * FROM `t`"}, "SELECT `t`", "SELECT `t`"),  # legacy system
        ({**base, "db.query.text": "SELECT 1", "db.query.summary": "app summary"}, "app summary", "app summary"),
        ({"db.system.name": "sqlite"}, "connect", None),  # no text: name kept
        ({"db.query.text": "VALUES (1)"}, "INSERT demo_python", None),  # no summary, no target, no system: kept
    ]
    for attributes, name, summary in cases:
        span = _drop_error_description(tracer.start_span("connect" if "connect" == name else "INSERT demo_python",
                                                         kind=SpanKind.CLIENT, attributes=attributes))
        span.end()
        ended = exporter.get_finished_spans()[-1]
        assert ended.name == name, attributes
        assert ended.attributes.get("db.query.summary") == summary, attributes


def test_name_query_span_skips_non_recording_and_foreign_spans():
    from opentelemetry.trace import INVALID_SPAN

    _name_query_span(INVALID_SPAN)  # not recording: nothing

    class NoAttributes:
        def is_recording(self):
            return True

    _name_query_span(NoAttributes())  # no attributes: nothing

    class TextNotString(NoAttributes):
        attributes = {"db.query.text": 42}

        def update_name(self, name):  # pragma: no cover - must not be called
            raise AssertionError(name)

    _name_query_span(TextNotString())


def test_sql_spans_drop_contrib_operation_name():
    tracer, exporter = _tracer()
    span = _drop_error_description(tracer.start_span("INSERT demo_python"))
    span.set_attribute("db.operation.name", "INSERT demo_python")
    span.set_attributes({"db.operation.name": "INSERT demo_python", "db.system.name": "postgresql"})
    span.set_attribute("db.operation", "INSERT demo_python")  # the legacy key is kept
    span.end()
    attrs = exporter.get_finished_spans()[-1].attributes
    assert "db.operation.name" not in attrs and attrs["db.system.name"] == "postgresql"
    assert attrs["db.operation"] == "INSERT demo_python"

    class Pairs:  # not a mapping: passed as given
        def __iter__(self):
            raise TypeError("no")

    seen = []

    class Span:
        def set_attribute(self, key, value):
            seen.append(key)

        def set_attributes(self, attributes):
            seen.append(attributes)

    from staffops_otel_helper._db_status import _drop_sql_operation_name

    fake = Span()
    _drop_sql_operation_name(fake)
    pairs = Pairs()
    fake.set_attributes(pairs)
    assert seen == [pairs]

    class NoSetters:
        pass

    _drop_sql_operation_name(NoSetters())  # nothing to wrap


def test_query_summary_cache_and_long_texts():
    from staffops_otel_helper import _sql_summary

    _sql_summary._summarize_cached.cache_clear()
    assert query_summary("SELECT * FROM a", "postgresql") == "SELECT a"
    assert query_summary("SELECT * FROM a", "postgresql") == "SELECT a"
    info = _sql_summary._summarize_cached.cache_info()
    assert info.hits == 1 and info.misses == 1
    long = "SELECT * FROM t " + " " * _sql_summary._CACHE_MAX_CHARS
    assert query_summary(long, "postgresql") == "SELECT t"
    assert query_summary("SELECT * FROM a", 7) == "SELECT a"  # an unhashable-safe, odd system: not cached
    assert _sql_summary._summarize_cached.cache_info().currsize == 1


def test_end_hook_never_raises(monkeypatch, caplog):
    from staffops_otel_helper import _db_status

    def boom(span):
        raise RuntimeError("boom")

    monkeypatch.setattr(_db_status, "_name_query_span", boom)
    tracer, exporter = _tracer()
    from staffops_otel_helper import _diag

    monkeypatch.setattr(_diag, "_emitted", set())
    span = _drop_error_description(tracer.start_span("q", attributes={"db.query.text": "SELECT 1"}))
    with caplog.at_level("WARNING", logger="staffops_otel_helper"):
        span.end()
    assert exporter.get_finished_spans()[-1].name == "q"
    assert any("could not be named" in r.getMessage() and "RuntimeError" in r.getMessage() for r in caplog.records)


_SCRIPT = textwrap.dedent("""
    import json, os, tempfile
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    ex = InMemorySpanExporter(); tp = TracerProvider(); tp.add_span_processor(SimpleSpanProcessor(ex))
    trace.set_tracer_provider(tp)
    from staffops_otel_helper.ext.sql import instrument_sql
    import sqlalchemy
    assert instrument_sql()
    path = os.path.join(tempfile.mkdtemp(), "a57.db")
    engine = sqlalchemy.create_engine("sqlite:///" + path)
    with engine.connect() as c:
        c.execute(sqlalchemy.text("CREATE TABLE orders (id INTEGER, customer TEXT)"))
        c.execute(sqlalchemy.text("INSERT INTO orders (id, customer) VALUES (:id, :c)"), {"id": 1, "c": "x"})
        c.execute(sqlalchemy.text("SELECT o.id FROM orders o JOIN orders p ON o.id = p.id WHERE o.id = :id"), {"id": 1})
        c.execute(sqlalchemy.text("PRAGMA user_version"))
        c.execute(sqlalchemy.text("VALUES (1)"))
    print(json.dumps({"path": path, "spans": [
        {"name": s.name, "summary": s.attributes.get("db.query.summary"), "op": s.attributes.get("db.operation.name"),
         "text": s.attributes.get("db.query.text", s.attributes.get("db.statement"))}
        for s in ex.get_finished_spans()]}))
""")


def test_sqlalchemy_sqlite_span_names_end_to_end():
    pytest.importorskip("sqlalchemy")
    pytest.importorskip("opentelemetry.instrumentation.sqlalchemy")
    env = {k: v for k, v in os.environ.items() if not k.startswith("OTEL_")}
    out = subprocess.run([sys.executable, "-c", _SCRIPT], env=env, capture_output=True, text=True, check=True)
    result = json.loads(out.stdout.strip().splitlines()[-1])
    by_text = {s["text"]: s for s in result["spans"] if s["text"]}
    assert by_text["CREATE TABLE orders (id INTEGER, customer TEXT)"]["name"] == "CREATE TABLE orders"
    insert = next(s for t, s in by_text.items() if t.startswith("INSERT"))
    assert insert["name"] == insert["summary"] == "INSERT orders", insert
    select = next(s for t, s in by_text.items() if t.startswith("SELECT"))
    assert select["name"] == select["summary"] == "SELECT orders orders", select
    assert by_text["PRAGMA user_version"]["name"] == "PRAGMA"  # ruling R2
    values = by_text["VALUES (1)"]
    assert values["name"] == "sqlite" and values["summary"] is None, values  # SQLite: never the file path
    assert all(s["op"] is None for s in result["spans"]), result  # ruling R1: contrib's value dropped
    assert all(result["path"] not in s["name"] for s in result["spans"]), result
