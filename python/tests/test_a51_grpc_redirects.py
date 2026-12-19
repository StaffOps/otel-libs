"""Contract task A51 (design D1 row "OTLP export redirects", amendments (2), (8), (12) and (13)):
an OTLP/gRPC export answered with an HTTP/2 3xx is already a failed export (grpcio reports
UNKNOWN, "Received http2 header with status: <code>"); the helper adds its redirect ERROR,
once per process, signal and status, never the Location. The parity fixture covers the wire
side (export.grpc_redirect_status_warned, fakeotlp answers :status 307); these tests drive the
SDK exporter with a stub that raises the error grpcio raises."""

from __future__ import annotations

import logging
import re

import grpc
import pytest

from staffops_otel_helper import _exporters
from staffops_otel_helper._exporters import (
    _RedirectReportingStub,
    _grpc_redirect_status,
    _report_grpc_redirects,
    build_otlp_exporter,
)
from staffops_otel_helper.config import TelemetryOptions

TOKEN = "a51-redirect-token"
LINE = re.compile(r"redirects are not followed[^\n]*signal=(\w+)[^\n]*status=(\d+)")


class _RpcError(grpc.RpcError):
    """The shape grpcio raises for a failed unary call (code() and details())."""

    def __init__(self, code: grpc.StatusCode, details: str) -> None:
        super().__init__(details)
        self._code = code
        self._details = details

    def code(self) -> grpc.StatusCode:
        return self._code

    def details(self) -> str:
        return self._details

    def trailing_metadata(self) -> tuple:
        return ()

    def initial_metadata(self) -> tuple:
        return ()


def _redirect(status: int = 307) -> _RpcError:
    return _RpcError(grpc.StatusCode.UNKNOWN, f"Received http2 header with status: {status}")


class _Stub:
    def __init__(self, error: BaseException | None = None) -> None:
        self.error = error
        self.calls = 0
        self.other = "kept"

    def Export(self, *args: object, **kwargs: object) -> str:  # noqa: N802 - generated stub name
        self.calls += 1
        if self.error is not None:
            raise self.error
        return "ok"


def _lines(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str]]:
    return [m.groups() for r in caplog.records if (m := LINE.search(r.getMessage()))]


def _plan(monkeypatch: pytest.MonkeyPatch, signal: str):
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:4317")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_PROTOCOL", "grpc")
    opts = TelemetryOptions(service_name="a51")
    opts.resolve_from_env()
    plan = opts.otlp_export(signal)
    assert plan is not None
    return plan


@pytest.mark.parametrize(("error", "expected"), [
    (_redirect(307), 307),
    (_redirect(300), 300),
    (_redirect(399), 399),
    (_RpcError(grpc.StatusCode.UNAVAILABLE, "Received http2 header with status: 503"), None),
    (_RpcError(grpc.StatusCode.UNAVAILABLE, "failed to connect to all addresses"), None),
    (_RpcError(grpc.StatusCode.UNKNOWN, "Received http2 header with status: 200"), None),
    (_RpcError(grpc.StatusCode.UNKNOWN, "Received http2 header with status: 3070"), None),
    (_RpcError(grpc.StatusCode.UNKNOWN, "app said: Received http2 header with status: 307"), None),
    (_RpcError(grpc.StatusCode.INTERNAL, "Received http2 header with status: 400"), None),
    (ValueError("Received http2 header with status: 307"), None),
])
def test_redirect_status_only_for_an_http2_3xx(error: BaseException, expected: int | None) -> None:
    assert _grpc_redirect_status(error) == expected


def test_redirect_status_never_raises() -> None:
    class Hostile(grpc.RpcError):
        def code(self):  # noqa: ANN202
            raise RuntimeError("hostile")

    assert _grpc_redirect_status(Hostile()) is None


@pytest.mark.parametrize("signal", ["traces", "metrics", "logs"])
def test_built_grpc_exporter_reports_a_redirect_and_still_fails(
        monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, signal: str) -> None:
    exporter = build_otlp_exporter(_plan(monkeypatch, signal))
    try:
        assert isinstance(exporter._client, _RedirectReportingStub)
        exporter._client._inner = _Stub(_redirect(307))
        caplog.set_level(logging.ERROR, logger="staffops_otel_helper.export")
        with pytest.raises(grpc.RpcError):
            exporter._client.Export(request=None, metadata=(), timeout=1)
        with pytest.raises(grpc.RpcError):
            exporter._client.Export(request=None, metadata=(), timeout=1)
        assert _lines(caplog) == [(signal, "307")]
        assert all(TOKEN not in r.getMessage() for r in caplog.records)
    finally:
        exporter.shutdown()


def test_export_result_is_failure_with_the_line(monkeypatch: pytest.MonkeyPatch,
                                                 caplog: pytest.LogCaptureFixture) -> None:
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExportResult
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = build_otlp_exporter(_plan(monkeypatch, "traces"))
    try:
        stub = _Stub(_redirect(308))
        exporter._client._inner = stub
        mem = InMemorySpanExporter()
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(mem))
        provider.get_tracer("a51").start_span("a51").end()
        caplog.set_level(logging.ERROR, logger="staffops_otel_helper.export")
        assert exporter.export(mem.get_finished_spans()) == SpanExportResult.FAILURE
        assert stub.calls == 1  # UNKNOWN is not retried
        assert ("traces", "308") in _lines(caplog)
    finally:
        exporter.shutdown()


def test_once_per_signal_and_status(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.ERROR, logger="staffops_otel_helper.export")
    for signal, status in [("traces", 307), ("traces", 307), ("traces", 308), ("logs", 307), ("logs", 307)]:
        with pytest.raises(grpc.RpcError):
            _RedirectReportingStub(_Stub(_redirect(status)), signal).Export()
    assert _lines(caplog) == [("traces", "307"), ("traces", "308"), ("logs", "307")]


def test_unavailable_and_success_write_no_line(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, logger="staffops_otel_helper")
    with pytest.raises(grpc.RpcError):
        _RedirectReportingStub(_Stub(_RpcError(grpc.StatusCode.UNAVAILABLE, "connection refused")), "traces").Export()
    stub = _Stub()
    wrapped = _RedirectReportingStub(stub, "traces")
    assert wrapped.Export() == "ok"
    assert wrapped.other == "kept"  # other attributes pass through
    assert _lines(caplog) == []
    assert caplog.records == []


def test_a_raising_log_handler_does_not_replace_the_export_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_args: object) -> None:
        raise RuntimeError("handler")

    monkeypatch.setattr(_exporters, "_report_redirect", boom)
    with pytest.raises(grpc.RpcError):
        _RedirectReportingStub(_Stub(_redirect()), "traces").Export()


def test_reconnect_builds_a_reporting_stub() -> None:
    class Exporter:
        def __init__(self) -> None:
            self._stub = _Stub
            self._client = None

    exporter = Exporter()
    _report_grpc_redirects(exporter, "metrics")
    assert exporter._client is None
    rebuilt = exporter._stub(object())
    assert isinstance(rebuilt, _RedirectReportingStub)


def test_another_exporter_layout_warns_once_and_keeps_the_exporter(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING, logger="staffops_otel_helper.export")

    class NoStub:
        pass

    for _ in range(2):
        _report_grpc_redirects(NoStub(), "traces")
    warned = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warned) == 1
    assert "traces" in warned[0].getMessage() and "AttributeError" in warned[0].getMessage()
