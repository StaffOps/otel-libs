"""Providers, readers and server helpers of the MongoDB tests (specs/mongodb-instrumentation MT5)."""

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

SCOPE = "StaffOps.OtelHelper.Mongo"
RECORD_LOGGER = "staffops_otel_helper.failure.mongo"
DB = "parity_mt5"


def mongo_uri() -> str:
    """The replica set of PARITY_MONGO_URI; skips without it, fails when PARITY_REQUIRE_MONGO is set (CI)."""
    uri = os.environ.get("PARITY_MONGO_URI")
    if not uri:
        if os.environ.get("PARITY_REQUIRE_MONGO"):
            pytest.fail("PARITY_REQUIRE_MONGO is set but PARITY_MONGO_URI is not")
        pytest.skip("PARITY_MONGO_URI unset (a MongoDB replica set; see parity/README.md)")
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
        return sorted(self.exporter.get_finished_spans(), key=lambda s: s.start_time)

    def mongo_spans(self) -> list:
        return [s for s in self.spans() if s.instrumentation_scope.name == SCOPE]

    def records(self) -> list:
        return [getattr(r, "log_record", r) for r in self.logs.get_finished_logs()]

    def record_scopes(self) -> list:
        return [(r.instrumentation_scope.name, r.instrumentation_scope.version)
                for r in self.logs.get_finished_logs()]

    def points(self) -> list:
        """The data points of db.client.operation.duration under the package scope, with the scope."""
        data = self.reader.get_metrics_data()
        out = []
        for rm in (data.resource_metrics if data else ()):
            for sm in rm.scope_metrics:
                for metric in sm.metrics:
                    if metric.name == "db.client.operation.duration":
                        out += [(sm.scope, metric, p) for p in metric.data.data_points]
        return out


def failpoint(admin, app_name: str, commands: list, mode=None, **data) -> None:
    """``failCommand`` for the client named ``app_name`` (the server's single failpoint)."""
    admin.admin.command({"configureFailPoint": "failCommand", "mode": mode or {"times": 1},
                         "data": {"failCommands": commands, "appName": app_name, **data}})


def failpoint_off(admin) -> None:
    admin.admin.command({"configureFailPoint": "failCommand", "mode": "off"})


def without_helper_listener(factory):
    """A client built as if instrument_mongo() had not run yet: pymongo copies the registered listeners into a
    client at construction, and the helper's stays registered for the process once instrument_mongo() ran."""
    from pymongo import monitoring

    listeners = monitoring._LISTENERS.command_listeners
    helper = [entry for entry in listeners if type(entry).__module__ == "staffops_otel_helper.ext.mongo"]
    for entry in helper:
        listeners.remove(entry)
    try:
        return factory()
    finally:
        listeners.extend(helper)
