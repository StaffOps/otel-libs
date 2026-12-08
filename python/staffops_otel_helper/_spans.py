"""Which span objects the helper may change.

The helper patches methods on the span of one call. A recording span belongs
to that call. A non-recording one may not: a no-op tracer (traces disabled, an
application's ``NoOpTracerProvider``, ``OTEL_SDK_DISABLED``) returns the
process-wide ``trace.INVALID_SPAN`` or the span that is already current. A
patch there stays, reaches every other user of the object, and is wrapped
again by the next call until the calls fail with ``RecursionError``.
"""

from __future__ import annotations

from typing import Any

from opentelemetry import trace


def is_recording(span: Any) -> bool:
    """``span.is_recording()``; a span without the method counts as recording."""
    method = getattr(span, "is_recording", None)
    return bool(method()) if callable(method) else True


def own_span(span: Any) -> Any:
    """``span`` when it records, else a new non-recording span with the same context.

    For the rules that also apply to an unsampled call (the correlated failure
    records). None for a non-recording span of another type, which must not be
    replaced and may be shared: it is left as it is.
    """
    if is_recording(span):
        return span
    return trace.NonRecordingSpan(span.get_span_context()) if type(span) is trace.NonRecordingSpan else None
