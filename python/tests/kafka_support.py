"""Providers, readers and fakes of the Kafka tests (specs/messaging-instrumentation MX7)."""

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

SCOPE = "StaffOps.OtelHelper.Kafka"
RECORD_LOGGER = "staffops_otel_helper.failure.kafka"
DIAG_LOGGER = "staffops_otel_helper.ext.kafka"


def kafka_bootstrap() -> str:
    """The broker of PARITY_KAFKA_BOOTSTRAP; skips without it, fails when PARITY_REQUIRE_KAFKA is set (CI)."""
    bootstrap = os.environ.get("PARITY_KAFKA_BOOTSTRAP")
    if not bootstrap:
        if os.environ.get("PARITY_REQUIRE_KAFKA"):
            pytest.fail("PARITY_REQUIRE_KAFKA is set but PARITY_KAFKA_BOOTSTRAP is not")
        pytest.skip("PARITY_KAFKA_BOOTSTRAP unset (a Kafka broker; see parity/README.md)")
    return bootstrap


class Telemetry:
    """A tracer provider (sampled or not), a meter provider with an in-memory reader, and the records of the
    package's failure channel exported through the helper's own log handler (the package-scope mapping)."""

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

    def providers(self) -> dict:
        return {"tracer_provider": self.tracer_provider, "meter_provider": self.meter_provider}

    def spans(self) -> list:
        return sorted((s for s in self.exporter.get_finished_spans() if s.instrumentation_scope.name == SCOPE),
                      key=lambda s: s.start_time)

    def records(self) -> list:
        return [getattr(r, "log_record", r) for r in self.logs.get_finished_logs()]

    def record_scopes(self) -> list:
        return [(r.instrumentation_scope.name, r.instrumentation_scope.version) for r in self.logs.get_finished_logs()]

    def points(self, name: str) -> list:
        """``(scope, metric, point)`` of instrument ``name`` under the package scope."""
        data = self.reader.get_metrics_data()
        out = []
        for rm in (data.resource_metrics if data else ()):
            for sm in rm.scope_metrics:
                if sm.scope.name != SCOPE:
                    continue
                for metric in sm.metrics:
                    if metric.name == name:
                        out += [(sm.scope, metric, p) for p in metric.data.data_points]
        return out

    def attribute_sets(self, name: str) -> list:
        return [dict(p.attributes) for _, _, p in self.points(name)]


class FakeError:
    """A ``KafkaError`` stand-in: ``code()`` and ``name()``."""

    def __init__(self, code, name: str = "") -> None:  # noqa: ANN001
        self._code, self._name = code, name

    def code(self):  # noqa: ANN201
        return self._code

    def name(self) -> str:
        return self._name

    def __str__(self) -> str:
        return f"KafkaError{{code={self._name}}}"


class FakeMessage:
    """A consumed ``Message`` stand-in."""

    def __init__(self, topic="orders", partition=2, offset=41, value=b"v", key=None, headers=None):  # noqa: ANN001
        self._topic, self._partition, self._offset = topic, partition, offset
        self._value, self._key, self._headers = value, key, headers

    def topic(self):  # noqa: ANN201
        return self._topic

    def partition(self):  # noqa: ANN201
        return self._partition

    def offset(self):  # noqa: ANN201
        return self._offset

    def value(self):  # noqa: ANN201
        return self._value

    def key(self):  # noqa: ANN201
        return self._key

    def headers(self):  # noqa: ANN201
        return self._headers

    def error(self) -> None:
        return None


class FakeProducer:
    """A ``Producer`` stand-in with confluent-kafka's ``produce()`` signature; reports served by ``flush()``."""

    def __init__(self) -> None:
        self.calls: list = []
        self.pending: list = []
        self.raise_on_produce: BaseException | None = None
        self.flushed = 0

    def produce(self, topic, value=None, key=None, partition=-1, callback=None, on_delivery=None,  # noqa: ANN001
                timestamp=0, headers=None):  # noqa: ANN001
        self.calls.append({"topic": topic, "value": value, "key": key, "partition": partition, "headers": headers,
                           "callback": callback, "on_delivery": on_delivery, "timestamp": timestamp})
        if self.raise_on_produce is not None:
            raise self.raise_on_produce
        self.pending.append((callback or on_delivery, topic))

    def deliver(self, error=None, partition=0, offset=7) -> None:  # noqa: ANN001
        callback, topic = self.pending.pop(0)
        if callback is not None:
            callback(error, FakeMessage(topic=topic, partition=partition, offset=offset))

    def flush(self, timeout=None) -> int:  # noqa: ANN001,ARG002
        self.flushed += 1
        while self.pending:
            self.deliver()
        return 0

    def __len__(self) -> int:
        return len(self.pending)
