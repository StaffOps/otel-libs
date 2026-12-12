"""Providers, readers and broker helpers of the RabbitMQ tests (specs/messaging-instrumentation MX8)."""

from __future__ import annotations

import logging
import os

import pytest
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.sampling import ALWAYS_OFF, ALWAYS_ON

from staffops_otel_helper._otel_logs import import_logs_module
from staffops_otel_helper.logging_setup import HelperLogHandler

SCOPE = "StaffOps.OtelHelper.RabbitMQ"
RECORD_LOGGER = "staffops_otel_helper.failure.rabbitmq"
DIAG_LOGGER = "staffops_otel_helper.ext.rabbitmq"


def rabbitmq_uri() -> str:
    """The broker of PARITY_RABBITMQ_URI; skips without it, fails when PARITY_REQUIRE_RABBITMQ is set (CI)."""
    uri = os.environ.get("PARITY_RABBITMQ_URI")
    if not uri:
        if os.environ.get("PARITY_REQUIRE_RABBITMQ"):
            pytest.fail("PARITY_REQUIRE_RABBITMQ is set but PARITY_RABBITMQ_URI is not")
        pytest.skip("PARITY_RABBITMQ_URI unset (a RabbitMQ broker; see parity/README.md)")
    return uri


class Telemetry:
    """A tracer provider (``sampled`` or not), an SDK meter provider with an in-memory reader and the records
    of the package's failure channel, exported through the helper's own log handler (the scope mapping)."""

    def __init__(self, sampled: bool = True) -> None:
        self.exporter = InMemorySpanExporter()
        self.tracer_provider = TracerProvider(sampler=ALWAYS_ON if sampled else ALWAYS_OFF)
        self.tracer_provider.add_span_processor(SimpleSpanProcessor(self.exporter))
        self.reader = InMemoryMetricReader()
        self.meter_provider = MeterProvider(metric_readers=[self.reader])
        sdk_logs = import_logs_module("opentelemetry.sdk.logs")
        log_export = import_logs_module("opentelemetry.sdk.logs.export")
        self.logs = (getattr(log_export, "InMemoryLogRecordExporter", None) or log_export.InMemoryLogExporter)()
        self.logger_provider = sdk_logs.LoggerProvider()
        self.logger_provider.add_log_record_processor(log_export.SimpleLogRecordProcessor(self.logs))
        self.handler = HelperLogHandler(logging.NOTSET, self.logger_provider, False)

    def __enter__(self) -> "Telemetry":
        logging.getLogger(RECORD_LOGGER).addHandler(self.handler)
        return self

    def __exit__(self, *exc) -> None:
        logging.getLogger(RECORD_LOGGER).removeHandler(self.handler)

    def spans(self) -> list:
        return sorted((s for s in self.exporter.get_finished_spans() if s.instrumentation_scope.name == SCOPE),
                      key=lambda s: s.start_time)

    def records(self) -> list:
        return [getattr(r, "log_record", r) for r in self.logs.get_finished_logs()]

    def record_scopes(self) -> list:
        return [(r.instrumentation_scope.name, r.instrumentation_scope.version)
                for r in self.logs.get_finished_logs()]

    def metrics(self) -> dict:
        """name -> (scope, metric, [points]) of the package's scope, collected once."""
        data = self.reader.get_metrics_data()
        out = {}
        for rm in (data.resource_metrics if data else ()):
            for sm in rm.scope_metrics:
                if sm.scope.name != SCOPE:
                    continue
                for metric in sm.metrics:
                    out[metric.name] = (sm.scope, metric, list(metric.data.data_points))
        return out


def diag_lines(caplog) -> list:
    """The package's diagnostics lines captured by ``caplog``."""
    return [r.getMessage() for r in caplog.records if r.name == DIAG_LOGGER]
