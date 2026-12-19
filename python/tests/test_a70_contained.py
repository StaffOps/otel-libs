"""Contract task A70 (design D16 amendment 2026-12-09, principle 8): a failure of the helper's own
code that it contains (never raised into the application) is reported once per process, site
and exception type, at WARNING, with the type only; the number of reported pairs is bounded,
and the warning path never raises."""

from __future__ import annotations

import logging
import sys
import types

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind, Status, StatusCode

from staffops_otel_helper import _db_status, _diag, _grpc_status, _url_redaction
from staffops_otel_helper._diag import CONTAINED_MAX, warn_contained

SECRET = "a70-secret-text"
log = logging.getLogger("staffops_otel_helper.a70test")


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]


class OneError(Exception):
    pass


class OtherError(Exception):
    pass


def test_once_per_site_and_type(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING)
    for error, site in [(OneError(SECRET), "a"), (OneError(SECRET), "a"), (OtherError(SECRET), "a"),
                        (OneError(SECRET), "b"), (OtherError(), "a")]:
        warn_contained(log, site, error, "lost %s (%s)", site, type(error).__name__)
    assert _warnings(caplog) == ["lost a (OneError)", "lost a (OtherError)", "lost b (OneError)"]
    assert all(SECRET not in m for m in _warnings(caplog))


def test_same_name_in_another_module_is_another_type(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING)
    twin = type("OneError", (Exception,), {"__module__": "elsewhere"})
    warn_contained(log, "a", OneError(), "x")
    warn_contained(log, "a", twin(), "y")
    assert _warnings(caplog) == ["x", "y"]


def test_bounded_with_one_overflow_line(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING)
    for i in range(CONTAINED_MAX + 10):
        warn_contained(log, "bound", type(f"E{i}", (Exception,), {})(), "lost %d", i)
    lines = _warnings(caplog)
    assert len(lines) == CONTAINED_MAX + 1
    assert "further ones in this process are not" in lines[-1]
    assert len(_diag._emitted) <= CONTAINED_MAX + 1


def test_a_raising_log_filter_never_reaches_the_caller(caplog: pytest.LogCaptureFixture) -> None:
    class Boom(logging.Filter):
        def filter(self, record: logging.LogRecord) -> bool:
            raise RuntimeError("filter")

    boom = Boom()
    log.addFilter(boom)
    try:
        warn_contained(log, "filter", OneError(), "x")  # must not raise
    finally:
        log.removeFilter(boom)


def test_reset_forgets_contained(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING)
    warn_contained(log, "r", OneError(), "x")
    _diag._reset()
    warn_contained(log, "r", OneError(), "x")
    assert _warnings(caplog) == ["x", "x"]


# --- sites -----------------------------------------------------------------------------------


def _provider() -> tuple[TracerProvider, InMemorySpanExporter]:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    return provider, exporter


def test_sql_exception_event_failure_warns(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING)
    provider, _ = _provider()
    span = provider.get_tracer("t").start_span("SELECT")
    span.add_event = lambda *a, **k: (_ for _ in ()).throw(OneError(SECRET))  # type: ignore[method-assign]
    span = _db_status._drop_error_description(span)
    span.record_exception(ValueError("x"))
    span.end()
    assert any("its span has no exception event (OneError)" in m for m in _warnings(caplog))
    assert all(SECRET not in m for m in _warnings(caplog))


def test_sql_status_capture_of_a_hostile_application_exception_is_not_reported(
        caplog: pytest.LogCaptureFixture) -> None:
    """Rule 5: an application exception whose ``__str__`` raises is the application's value, not reported."""
    class Hostile(Exception):
        def __str__(self) -> str:
            raise OtherError(SECRET)

    caplog.set_level(logging.WARNING)
    provider, exporter = _provider()
    span = _db_status._drop_error_description(provider.get_tracer("t").start_span("SELECT"))
    try:
        raise Hostile()
    except Hostile:
        span.set_status(Status(StatusCode.ERROR, "failed"))
    span.end()
    assert exporter.get_finished_spans()[0].status.status_code is StatusCode.ERROR
    assert not any("exception detail" in m for m in _warnings(caplog)), _warnings(caplog)


def test_redis_operation_name_failure_warns(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING)
    provider, exporter = _provider()
    span = provider.get_tracer("t").start_span("GET")

    def hostile(*_a: object, **_k: object) -> None:
        raise OneError(SECRET)

    span = _db_status._set_operation_name_at_end(span, "GET")
    span.set_attribute = hostile  # type: ignore[method-assign]
    span.end()
    assert exporter.get_finished_spans(), "the span still ends"
    assert any("its span has no db.operation.name (OneError)" in m for m in _warnings(caplog))


def test_redis_reply_table_of_another_layout_warns(monkeypatch: pytest.MonkeyPatch,
                                                   caplog: pytest.LogCaptureFixture) -> None:
    pytest.importorskip("redis")
    caplog.set_level(logging.WARNING)
    monkeypatch.setitem(sys.modules, "redis._parsers.base", types.ModuleType("redis._parsers.base"))
    monkeypatch.setattr(_db_status, "_CLASS_CODES", None)
    assert _db_status._class_codes() == {}
    assert any("exception table could not be read (ImportError)" in m for m in _warnings(caplog))


def test_redis_missing_is_silent(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING)
    for name in [n for n in sys.modules if n == "redis" or n.startswith("redis.")]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.setitem(sys.modules, "redis", None)  # import redis -> ImportError, "redis" not loaded
    monkeypatch.setattr(_db_status, "_CLASS_CODES", None)
    assert _db_status._class_codes() == {}
    assert _db_status.redis_reply_code(ValueError("x"), "x") is None
    assert _warnings(caplog) == []


def test_redis_response_error_of_another_layout_warns(monkeypatch: pytest.MonkeyPatch,
                                                      caplog: pytest.LogCaptureFixture) -> None:
    pytest.importorskip("redis")
    caplog.set_level(logging.WARNING)
    monkeypatch.setattr(_db_status, "_CLASS_CODES", {})
    monkeypatch.setitem(sys.modules, "redis.exceptions", types.ModuleType("redis.exceptions"))
    assert _db_status.redis_reply_code(ValueError("x"), "x") is None
    assert any("ResponseError could not be imported (ImportError)" in m for m in _warnings(caplog))


def test_grpc_status_names_of_another_layout_warn(monkeypatch: pytest.MonkeyPatch,
                                                  caplog: pytest.LogCaptureFixture) -> None:
    grpc = pytest.importorskip("grpc")
    caplog.set_level(logging.WARNING)
    monkeypatch.setattr(grpc, "StatusCode", None)
    monkeypatch.setattr(_grpc_status, "_NAMES", None)
    assert _grpc_status._names() == {}
    assert any("written as _OTHER" in m and "TypeError" in m for m in _warnings(caplog))


QUERY_SECRET = "Sig-a70-query-secret"


def _fail_redaction(monkeypatch: pytest.MonkeyPatch) -> None:
    def hostile(*_a: object, **_k: object) -> str:
        raise OneError(SECRET)

    monkeypatch.setattr(_url_redaction, "redact_query", hostile)
    monkeypatch.setattr(_url_redaction, "redact_text", hostile)
    monkeypatch.setattr(_url_redaction, "_redact_url", hostile)


@pytest.mark.parametrize(("key", "value", "closed"), [
    ("url.query", f"X-Amz-Signature={QUERY_SECRET}&keep=1", "REDACTED"),
    ("url.full", f"https://user:pw@h.example:8443/a/b?X-Amz-Signature={QUERY_SECRET}&keep=1#frag",
     "https://h.example:8443/a/b?REDACTED"),
    ("url.full", "https://h.example/a#frag", "https://h.example/a"),
    ("http.url", f"http://h:8080/p?sig={QUERY_SECRET}", "http://h:8080/p?REDACTED"),
    ("http.target", f"/p/q?sig={QUERY_SECRET}&keep=1", "/p/q?REDACTED"),
    ("http.target", "/p/q", "/p/q"),
    ("url.full", f"not a url ?sig={QUERY_SECRET}", "REDACTED"),
    ("url.full", 42, "REDACTED"),
])
def test_closed_attribute_keeps_no_part_of_the_query(key: str, value: object, closed: str) -> None:
    assert _url_redaction._closed_attribute(key, value) == closed


def test_failed_redaction_fails_closed_on_every_span_call(monkeypatch: pytest.MonkeyPatch,
                                                          caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING)
    provider, exporter = _provider()
    provider.add_span_processor(_url_redaction.UrlQueryRedactionProcessor())
    _fail_redaction(monkeypatch)
    span = provider.get_tracer("t").start_span("s", kind=SpanKind.SERVER, attributes={
        "url.full": f"https://h/p?sig={QUERY_SECRET}&keep=1", "http.request.method": "GET"})
    span.set_attribute("url.query", f"sig={QUERY_SECRET}&keep=1")
    span.set_attributes({"http.target": f"/p?sig={QUERY_SECRET}&keep=1", "n": 1})
    span.set_status(Status(StatusCode.ERROR, f"failed: /p?sig={QUERY_SECRET}"))
    span.set_status(StatusCode.ERROR, f"failed: /p?sig={QUERY_SECRET}")
    span.record_exception(ValueError(f"GET /p?sig={QUERY_SECRET}"), attributes={"extra": f"?sig={QUERY_SECRET}"})
    span.add_event("e", {"msg": f"&sig={QUERY_SECRET}", "url.full": f"http://h/x?sig={QUERY_SECRET}", "k": 1})
    span.end()
    done = exporter.get_finished_spans()[0]
    blob = repr(done.attributes) + repr(done.status.description) + repr([e.attributes for e in done.events])
    assert QUERY_SECRET not in blob and "keep=1" not in blob, blob
    assert done.attributes["url.full"] == "https://h/p?REDACTED"
    assert done.attributes["url.query"] == "REDACTED"
    assert done.attributes["http.target"] == "/p?REDACTED"
    assert done.attributes["http.request.method"] == "GET" and done.attributes["n"] == 1
    assert done.status.description == "REDACTED"
    exc, event = done.events
    assert exc.attributes["exception.message"] == "REDACTED" and exc.attributes["exception.stacktrace"] == "REDACTED"
    assert exc.attributes["exception.type"] == "ValueError"
    assert dict(event.attributes) == {"msg": "REDACTED", "url.full": "http://h/x?REDACTED", "k": 1}
    lines = _warnings(caplog)
    for site in ("span-start", "attribute", "attributes", "status", "exception-event", "event"):
        assert any(f"({site}, OneError)" in m for m in lines), (site, lines)
    assert all(SECRET not in m and QUERY_SECRET not in m for m in lines)


def test_failed_redaction_of_an_unlistable_mapping_records_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    provider, exporter = _provider()
    span = provider.get_tracer("t").start_span("s", kind=SpanKind.CLIENT)
    _url_redaction._wrap_span(span)

    class Unlistable(dict):
        def keys(self):  # noqa: ANN201
            raise OneError(SECRET)

        def __iter__(self):  # noqa: ANN204
            raise OneError(SECRET)

    span.set_attributes(Unlistable({"url.query": f"sig={QUERY_SECRET}"}))
    span.add_event("e", Unlistable({"msg": f"?sig={QUERY_SECRET}"}))
    span.end()
    done = exporter.get_finished_spans()[0]
    assert "url.query" not in done.attributes
    assert QUERY_SECRET not in repr([e.attributes for e in done.events])


def test_unreadable_start_attributes_are_written_redacted_unread(caplog: pytest.LogCaptureFixture) -> None:
    """Review LOW 3: on_start fails and the attributes cannot be read again: every URL key is REDACTED."""
    caplog.set_level(logging.WARNING)
    written: dict = {}

    class Unreadable:
        kind = SpanKind.SERVER

        @property
        def attributes(self) -> dict:
            raise OtherError(SECRET)

        def set_attribute(self, key: str, value: object) -> None:
            written[key] = value

        def set_status(self, *_a: object) -> None:
            pass

    _url_redaction.UrlQueryRedactionProcessor().on_start(Unreadable())
    assert written == {key: "REDACTED" for key in ("url.full", "http.url", "http.target", "url.query", "url.path")}
    assert any("(span-start-closed, OtherError)" in m for m in _warnings(caplog))


def test_url_redaction_processor_failure_warns(monkeypatch: pytest.MonkeyPatch,
                                               caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING)

    class Hostile:
        @property
        def attributes(self) -> dict:
            raise OtherError(SECRET)

    _url_redaction.UrlQueryRedactionProcessor().on_start(Hostile())  # never raises
    assert any("(span-start, OtherError)" in m for m in _warnings(caplog))


_REAL_FAILURE = """
import staffops_otel_helper._url_redaction as _r
def _hostile(*args, **kwargs):
    raise RuntimeError("forced")
_r.redact_query = _r.redact_text = _r._redact_url = _hostile
"""


def test_real_requests_still_work_and_record_no_query_when_redaction_fails() -> None:
    """The A28 script (requests, httpx, FastAPI) with every redaction step failing (coordinator decision)."""
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    pytest.importorskip("requests")
    import json
    import os
    import subprocess

    from test_a28_url_redaction import _SCRIPT

    secret = "AKIAEXAMPLEFAKEKEY70"
    env = {k: v for k, v in os.environ.items() if not k.startswith("OTEL_")}
    env["OTEL_HELPER_METRICS_PORT"] = "0"
    proc = subprocess.run([sys.executable, "-c", _REAL_FAILURE + _SCRIPT, "auto", secret], env=env,
                          capture_output=True, text=True, check=True, timeout=120)
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    assert set(result["used"]) == {"requests", "httpx", "fastapi"}
    keys = ("url.full", "http.url", "url.query", "http.target")
    urls = []
    for span in result["spans"]:
        text = json.dumps(span)
        assert secret not in text and "keep=1" not in text, (span["name"], text)
        urls += [v for k, v in span["attributes"].items() if k in keys]
    assert urls and all(u == "REDACTED" or u.endswith("?REDACTED") for u in urls if "?" in u or u == "REDACTED"), urls
    statuses = [v for s in result["spans"] for k, v in s["attributes"].items()
                if k in ("http.response.status_code", "http.status_code")]
    assert "200" in statuses, "the requests answered"
    assert "URL redaction failed" in proc.stderr


def test_grpc_span_name_failure_warns(caplog: pytest.LogCaptureFixture) -> None:
    from staffops_otel_helper.processors import GrpcSpanNameProcessor

    caplog.set_level(logging.WARNING)

    class Hostile:
        @property
        def attributes(self) -> dict:
            raise OneError(SECRET)

    GrpcSpanNameProcessor().on_start(Hostile())  # never raises
    assert any("could not be renamed" in m and "OneError" in m for m in _warnings(caplog))


def test_grpc_attributes_failure_warns(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING)
    provider, exporter = _provider()
    span = provider.get_tracer("t").start_span("/pkg.Svc/M", kind=SpanKind.CLIENT)
    span = _grpc_status._set_error_type_at_end(span)

    class Hostile(dict):
        def __iter__(self):  # noqa: ANN204
            raise OneError(SECRET)

        def keys(self):  # noqa: ANN201
            raise OneError(SECRET)

    span.set_attributes(Hostile(a=1))
    span.end()
    assert any("keeps its attributes" in m and "OneError" in m for m in _warnings(caplog))


def test_aws_span_start_failure_warns(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    from staffops_otel_helper import _aws_status

    caplog.set_level(logging.WARNING)

    def hostile(*_a: object, **_k: object) -> None:
        raise OtherError(SECRET)

    monkeypatch.setattr(_aws_status, "aws_call_span", hostile)
    provider, exporter = _provider()
    tracer = _aws_status._AwsTracer(provider.get_tracer("t"))
    tracer.start_span("S3.GetObject", kind=SpanKind.CLIENT, attributes={"rpc.system": "aws-api"}).end()
    assert exporter.get_finished_spans()
    assert any("AWS call span keeps" in m and "OtherError" in m for m in _warnings(caplog))
