"""Spans and records of the Redis and AWS failure tests (A52, A53)."""

import logging

from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.sampling import ALWAYS_OFF, ALWAYS_ON

KEYS = ("exception.type", "exception.message", "exception.stacktrace", "error.type", "db.system.name",
        "db.response.status_code", "rpc.system", "rpc.system.name", "rpc.service", "rpc.method",
        "http.response.status_code", "aws.request_id")


class Telemetry(logging.Handler):
    """A provider (``sampled`` or not) and the records written on the failure logger."""

    def __init__(self, sampled: bool) -> None:
        super().__init__(logging.NOTSET)
        self.sampled, self.records, self.exporter = sampled, [], InMemorySpanExporter()
        self.provider = TracerProvider(sampler=ALWAYS_ON if sampled else ALWAYS_OFF)
        self.provider.add_span_processor(SimpleSpanProcessor(self.exporter))

    def __enter__(self):
        logging.getLogger("staffops_otel_helper.failure").addHandler(self)
        return self

    def __exit__(self, *exc):
        logging.getLogger("staffops_otel_helper.failure").removeHandler(self)

    def emit(self, record: logging.LogRecord) -> None:
        context = trace.get_current_span().get_span_context()
        self.records.append({"level": record.levelname, "body": record.getMessage(), "context": context,
                             **{k: getattr(record, k) for k in KEYS if hasattr(record, k)}})

    def clear(self) -> None:
        self.records.clear()
        self.exporter.clear()

    def check(self, fails: bool, record: bool, events: int | None = None, nested: bool = False) -> dict | None:
        """The call just made: its span (when sampled; ``nested``: the outer one) and its record, which is returned."""
        assert len(self.records) == int(record), [r["body"] for r in self.records]
        written = self.records[0] if record else None
        if written is not None:
            assert written["level"] == "ERROR" and written["body"] == written["exception.message"]
            assert written["context"].is_valid
            assert written["exception.stacktrace"].startswith("Traceback")
        spans = self.exporter.get_finished_spans()
        if not self.sampled:
            assert not spans
            return written
        span = spans[-1]
        assert nested or len(spans) == 1, spans
        assert span.status.status_code.name == ("ERROR" if fails else "UNSET") and not span.status.description
        assert len(span.events) == (int(fails) if events is None else events)
        assert all(e.name == "exception" and list(e.attributes) == ["exception.type"] for e in span.events), span.events
        if written is not None:
            assert (written["context"].trace_id, written["context"].span_id) == (span.context.trace_id, span.context.span_id)
            assert written["error.type"] == span.attributes["error.type"]
            assert all(e.attributes["exception.type"] == written["exception.type"] for e in span.events)
        return written
