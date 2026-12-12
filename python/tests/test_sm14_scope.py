"""specs/semconv-v1.45 SV11, design SV-D11 r13 (task SM14): opt-in scope names, versions and schema URLs.

Every tracer and meter the SQL, Redis and AWS opt-ins hand contrib is
``StaffOps.OtelHelper.<Package>`` with the distribution version; spans and
untouched instruments keep contrib's schema URL, the helper's own histogram and
the rewritten system metrics declare 1.45.0, and no metric name has two schema
URLs under one scope name (M3).
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from opentelemetry import metrics as metrics_api
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from staffops_otel_helper import _scope

SCHEMA_145 = "https://opentelemetry.io/schemas/1.45.0"


def _pyproject_version() -> str:
    text = (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text()
    return re.search(r'(?m)^version = "([^"]+)"', text).group(1)


# ── version source ──────────────────────────────────────────────────────────

def test_version_is_the_installed_distribution_version(monkeypatch):
    """SV11 (SV-D11 r13)."""
    monkeypatch.setattr(_scope, "_version", [])
    assert _scope.version() == _pyproject_version()
    assert _scope.version() is _scope._version[0], "read once per process"


def test_missing_distribution_metadata_gives_no_version_and_one_warning(monkeypatch, caplog):
    """SV11 (SV-D11 r13)."""
    import importlib.metadata

    from staffops_otel_helper import _diag

    def missing(name):
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(importlib.metadata, "version", missing)
    monkeypatch.setattr(_scope, "_version", [])
    monkeypatch.setattr(_diag, "_emitted", set())
    caplog.set_level(logging.WARNING, logger="staffops_otel_helper")
    assert _scope.version() == ""
    assert _scope.version() == ""
    lines = [r.getMessage() for r in caplog.records if "distribution metadata" in r.getMessage()]
    assert len(lines) == 1 and "PackageNotFoundError" in lines[0]



@pytest.mark.parametrize("returned", [None, ""])
def test_empty_distribution_version_gives_no_version_and_one_warning(monkeypatch, caplog, returned):
    """SV11 (SV-D11 r13): metadata without a version is treated like missing metadata."""
    import importlib.metadata

    from staffops_otel_helper import _diag

    monkeypatch.setattr(importlib.metadata, "version", lambda name: returned)
    monkeypatch.setattr(_scope, "_version", [])
    monkeypatch.setattr(_diag, "_emitted", set())
    caplog.set_level(logging.WARNING, logger="staffops_otel_helper")
    assert _scope.version() == "" and _scope.version() == ""
    lines = [r.getMessage() for r in caplog.records if "distribution metadata" in r.getMessage()]
    assert len(lines) == 1 and "ValueError" in lines[0]

# ── wrappers ────────────────────────────────────────────────────────────────

def _tracer_provider():
    tp = TracerProvider()
    exporter = InMemorySpanExporter()
    tp.add_span_processor(SimpleSpanProcessor(exporter))
    return tp, exporter


@pytest.mark.parametrize("call", [
    lambda p: _scope.get_tracer(p, _scope.SQL, "upstream", "9", "https://example.com/s", {"k": "v"}),
    lambda p: _scope.get_tracer(p, _scope.SQL, instrumenting_module_name="upstream",
                                instrumenting_library_version="9", schema_url="https://example.com/s",
                                attributes={"k": "v"}),
])
def test_get_tracer_replaces_name_and_version_only(call):
    """SV11 (SV-D11 r13)."""
    tp, exporter = _tracer_provider()
    call(tp).start_span("s").end()
    scope = exporter.get_finished_spans()[0].instrumentation_scope
    assert (scope.name, scope.version, scope.schema_url) == (_scope.SQL, _scope.version(), "https://example.com/s")
    assert dict(scope.attributes) == {"k": "v"}


def test_get_meter_and_rescoped_meter_provider_keep_schema_and_follow_the_global(monkeypatch):
    """SV11 (SV-D11 r13)."""
    reader = InMemoryMetricReader()
    mp = MeterProvider(metric_readers=[reader])
    monkeypatch.setattr(metrics_api, "get_meter_provider", lambda: mp)
    rescoped = _scope.RescopedMeterProvider(_scope.AWS)
    assert isinstance(rescoped, metrics_api.MeterProvider)
    rescoped.get_meter("upstream", "", schema_url="https://example.com/s").create_counter("c").add(1)
    _scope.RescopedMeterProvider(_scope.REDIS, mp).get_meter(name="upstream", version="1").create_counter("d").add(1)
    assert rescoped.force_flush() is True, "other members are the provider's"
    with pytest.raises(AttributeError):
        rescoped._no_such_member  # its own state is never forwarded
    got = {(sm.scope.name, sm.scope.version, sm.scope.schema_url or None, m.name)
           for rm in reader.get_metrics_data().resource_metrics for sm in rm.scope_metrics for m in sm.metrics}
    assert got == {(_scope.AWS, _scope.version(), "https://example.com/s", "c"),
                   (_scope.REDIS, _scope.version(), None, "d")}


def test_tracer_wrappers_use_the_package_scope():
    """SV11 (SV-D11 r13)."""
    from staffops_otel_helper._aws_status import _AwsTracerProvider, aws_instrument_kwargs
    from staffops_otel_helper._db_status import _ErrorDescriptionDroppingTracerProvider, wrapped_instrument_kwargs

    tp, exporter = _tracer_provider()
    for provider, name in ((_ErrorDescriptionDroppingTracerProvider(tp), "opentelemetry.instrumentation.sqlalchemy"),
                           (_ErrorDescriptionDroppingTracerProvider(tp, redis=True), "opentelemetry.instrumentation.redis"),
                           (_AwsTracerProvider(tp), "opentelemetry.instrumentation.botocore.sqs")):
        provider.get_tracer(name, "0.67b1", schema_url="https://opentelemetry.io/schemas/1.30.0").start_span(name).end()
    assert [(s.name, s.instrumentation_scope.name, s.instrumentation_scope.version, s.instrumentation_scope.schema_url)
            for s in exporter.get_finished_spans()] == [
        ("opentelemetry.instrumentation.sqlalchemy", _scope.SQL, _scope.version(), "https://opentelemetry.io/schemas/1.30.0"),
        ("opentelemetry.instrumentation.redis", _scope.REDIS, _scope.version(), "https://opentelemetry.io/schemas/1.30.0"),
        ("opentelemetry.instrumentation.botocore.sqs", _scope.AWS, _scope.version(), "https://opentelemetry.io/schemas/1.30.0"),
    ]
    assert wrapped_instrument_kwargs()["meter_provider"]._scope == _scope.SQL
    assert wrapped_instrument_kwargs(redis=True)["meter_provider"]._scope == _scope.REDIS
    assert aws_instrument_kwargs()["meter_provider"]._scope == _scope.AWS


# ── scope-keyed rules ───────────────────────────────────────────────────────

def test_renamed_pool_metric_rule_keys_on_the_helper_and_contrib_scopes():
    """SV11 (SV-D11 r13)."""
    from staffops_otel_helper.metrics import _build_drop_views

    reader = InMemoryMetricReader()
    mp = MeterProvider(metric_readers=[reader], views=_build_drop_views(["db.client.connections.usage"]))
    for scope in (_scope.SQL, "opentelemetry.instrumentation.sqlalchemy", "app"):
        mp.get_meter(scope).create_up_down_counter("db.client.connection.count").add(1)
    left = {(sm.scope.name, m.name) for rm in reader.get_metrics_data().resource_metrics
            for sm in rm.scope_metrics for m in sm.metrics}
    # Without the SM14 key the helper's pool metric would stay; an application's own metric of that name stays.
    assert left == {("app", "db.client.connection.count")}


def test_system_metrics_meter_declares_1_45_and_keeps_upstream_name():
    """SV11 (SV-D11 r13)."""
    from staffops_otel_helper._system_metrics import SCOPE, RenamingMeterProvider

    reader = InMemoryMetricReader()
    mp = MeterProvider(metric_readers=[reader])
    meter = RenamingMeterProvider(mp).get_meter(SCOPE, "0.67b1", "https://opentelemetry.io/schemas/1.11.0")
    meter.create_up_down_counter("system.network.connections").add(1, {"state": "ESTABLISHED"})
    sm = reader.get_metrics_data().resource_metrics[0].scope_metrics[0]
    assert (sm.scope.name, sm.scope.version, sm.scope.schema_url) == (SCOPE, "0.67b1", SCHEMA_145)


# ── real SQLAlchemy + SQLite through instrument_sql(), and a botocore client ─

_SQL = """
import json, sqlalchemy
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
early = sqlalchemy.create_engine("sqlite://")  # before instrument_sql(): attached through _attach_engine
from staffops_otel_helper.ext.sql import instrument_sql
assert instrument_sql() and instrument_sql(early)
for engine in (sqlalchemy.create_engine("sqlite://"), early):
    with engine.connect() as c:
        c.execute(sqlalchemy.text("SELECT 1")).fetchall()
        try:
            c.execute(sqlalchemy.text("SELECT * FROM missing"))
        except Exception:
            pass
spans = [[s.instrumentation_scope.name, s.instrumentation_scope.version, s.instrumentation_scope.schema_url]
         for s in ex.get_finished_spans()]
scopes = [[sm.scope.name, sm.scope.version, sm.scope.schema_url, m.name]
          for rm in reader.get_metrics_data().resource_metrics for sm in rm.scope_metrics for m in sm.metrics]
print("OUT " + json.dumps({"spans": spans, "scopes": scopes}), flush=True)
"""


def _run(script: str) -> dict:
    env = {k: v for k, v in os.environ.items() if not (k.startswith("OTEL_") or k in ("SERVICE_NAME", "ENVIRONMENT"))}
    proc = subprocess.run([sys.executable, "-c", textwrap.dedent(script)], env=env, capture_output=True, text=True,
                          timeout=120)
    assert proc.returncode == 0, proc.stderr
    return json.loads(next(x for x in proc.stdout.splitlines() if x.startswith("OUT "))[4:])


def _one_url_per_metric(scopes: list) -> dict:
    """``(scope, metric) -> {schema URL}``; fails when a metric has two under one scope name (M3)."""
    urls: dict = {}
    for name, _version, url, metric in scopes:
        urls.setdefault((name, metric), set()).add(url)
    assert all(len(u) == 1 for u in urls.values()), urls
    return urls


def test_sqlalchemy_spans_pool_metric_and_duration_are_under_the_sql_scope():
    """SV11 (SV-D11 r13)."""
    pytest.importorskip("sqlalchemy")
    pytest.importorskip("opentelemetry.instrumentation.sqlalchemy")
    out = _run(_SQL)
    version = _pyproject_version()
    assert out["spans"] and {(n, v) for n, v, _ in out["spans"]} == {(_scope.SQL, version)}
    assert {(n, v) for n, v, _, _ in out["scopes"]} == {(_scope.SQL, version)}
    urls = _one_url_per_metric(out["scopes"])
    assert urls[(_scope.SQL, "db.client.operation.duration")] == {SCHEMA_145}
    pool = [k for k in urls if k[1] in ("db.client.connections.usage", "db.client.connection.count")]
    assert len(pool) == 1, urls
    span_urls = {url for _, _, url in out["spans"]}
    assert urls[pool[0]] == span_urls, "the pool metric keeps contrib's URL, the one of its spans"


_BOTO = """
import json
import botocore.session
from botocore.stub import Stubber
from opentelemetry import metrics, trace
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
tp = TracerProvider(); ex = InMemorySpanExporter(); tp.add_span_processor(SimpleSpanProcessor(ex))
trace.set_tracer_provider(tp)
metrics.set_meter_provider(MeterProvider(metric_readers=[InMemoryMetricReader()]))
from staffops_otel_helper.ext.aws import instrument_aws
instrument_aws()
client = botocore.session.get_session().create_client("sqs", region_name="us-east-1",
                                                      aws_access_key_id="x", aws_secret_access_key="y")
with Stubber(client) as stub:
    stub.add_response("list_queues", {"QueueUrls": []})
    client.list_queues()
print("OUT " + json.dumps([[s.name, s.instrumentation_scope.name, s.instrumentation_scope.version]
                           for s in ex.get_finished_spans()]), flush=True)
"""


def test_botocore_spans_are_under_the_aws_scope():
    """SV11 (SV-D11 r13)."""
    pytest.importorskip("botocore")
    pytest.importorskip("opentelemetry.instrumentation.botocore")
    out = _run(_BOTO)
    assert out == [["SQS.ListQueues", _scope.AWS, _pyproject_version()]]
