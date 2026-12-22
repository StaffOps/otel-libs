"""Disabled tracers (specs/scope-filter SF1-SF7, SF10; design SF-D4, SF-D6.b, SF-D9, SF-D11; task SFT5).

``TelemetryOptions.disabled_tracers`` lists tracer-name patterns. The helper's
``HelperTracerProvider.get_tracer`` asks :class:`TracerMatcher` before anything
else and hands a :class:`DisabledTracer` to a matching name: its spans record
nothing and carry the parent's span context, so a span started under one keeps
the original parent, and so do an injected ``traceparent``, log records and
metric exemplars (SF3).

Matching is the contract glob (``*`` any run of characters, ``/`` and ``.``
included; ``?`` exactly one character; everything else literal; anchored;
case-sensitive) on the tracer name only. Not :mod:`fnmatch`, which reads
``[...]`` as a class and folds case on some platforms. A name starting with
:data:`PROTECTED_PREFIX` is never disabled (SF10).
"""

from __future__ import annotations

import json
import logging
from typing import Any, Iterable, Iterator

from opentelemetry import trace
from opentelemetry.trace import Span, SpanKind

from staffops_otel_helper._spans import parent_context_span
from staffops_otel_helper.config import TRIM_CHARS

try:  # the API's own decorator: also wraps an `async def` when used as `@tracer.start_as_current_span(...)`
    from opentelemetry.util._decorator import _agnosticcontextmanager as _span_context_manager
except ImportError:  # pragma: no cover - present in every supported API version (1.42 to 1.46)
    from contextlib import contextmanager as _span_context_manager

#: The helper's own instrumentation scopes (ADR-018 R9, semconv SM14): never disabled (SF10, SF-D11).
PROTECTED_PREFIX = "StaffOps.OtelHelper."
PROTECTED_PATTERN = PROTECTED_PREFIX + "*"

_diag = logging.getLogger("staffops_otel_helper.tracing")


def normalize_patterns(patterns: Iterable[str] | None) -> tuple[str, ...]:
    """The usable patterns: trimmed with the contract set, blank items dropped, duplicates collapsed (SF5)."""
    out: list[str] = []
    for item in patterns or ():
        item = item.strip(TRIM_CHARS)
        if item and item not in out:
            out.append(item)
    return tuple(out)


def glob_match(pattern: str, name: str) -> bool:
    """The contract glob, anchored and case-sensitive, on code points (SF2, design SF-D4).

    Greedy with one backtrack point: linear in practice, ``O(len(pattern) * len(name))`` at worst.
    """
    pi = ni = 0
    star, mark = -1, 0
    while ni < len(name):
        if pi < len(pattern) and pattern[pi] == "*":
            star, mark = pi, ni
            pi += 1
        elif pi < len(pattern) and (pattern[pi] == "?" or pattern[pi] == name[ni]):
            pi += 1
            ni += 1
        elif star >= 0:
            pi = star + 1
            mark += 1
            ni = mark
        else:
            return False
    while pi < len(pattern) and pattern[pi] == "*":
        pi += 1
    return pi == len(pattern)


def glob_intersect(a: str, b: str) -> bool:
    """Whether some name matches both patterns (design SF-D4): a walk over the product of their automata.

    A state is a position in each pattern; a step consumes one character both
    sides accept, and a ``*`` may also be skipped. At most
    ``(len(a) + 1) * (len(b) + 1)`` states are visited.
    """
    width = len(b) + 1
    seen = {0}
    stack = [0]

    def push(i: int, j: int) -> None:
        key = i * width + j
        if key not in seen:
            seen.add(key)
            stack.append(key)

    while stack:
        i, j = divmod(stack.pop(), width)
        if i == len(a) and j == len(b):
            return True
        if i < len(a) and a[i] == "*":
            push(i + 1, j)
        if j < len(b) and b[j] == "*":
            push(i, j + 1)
        if i == len(a) or j == len(b):
            continue
        if a[i] not in "*?" and b[j] not in "*?" and a[i] != b[j]:
            continue  # two different literals: no common character
        push(i if a[i] == "*" else i + 1, j if b[j] == "*" else j + 1)
    return False


class TracerMatcher:
    """Which tracer names are disabled. Immutable; no per-name state.

    The answer is computed at each call: libraries such as Kiota ask for a
    tracer at each span start, and a cache keyed by the names they choose
    would grow without bound.
    """

    __slots__ = ("patterns",)

    def __init__(self, patterns: tuple[str, ...]) -> None:
        self.patterns = patterns

    def disabled(self, name: Any) -> bool:
        """A pattern matches ``name`` and ``name`` is not protected (SF2, SF10). A non-str name never matches."""
        if not isinstance(name, str) or name.startswith(PROTECTED_PREFIX):
            return False
        return any(glob_match(p, name) for p in self.patterns)


def build_matcher(patterns: Iterable[str] | None) -> TracerMatcher | None:
    """The matcher of ``patterns``; None when no usable item is left (SF1: nothing changes then)."""
    usable = normalize_patterns(patterns)
    return TracerMatcher(usable) if usable else None


def report(matcher: TracerMatcher | None) -> None:
    """The INFO line and the setup-time warnings of SF7 (design SF-D9; fixed substrings of SF-D8).

    Called once per setup that installed the helper's TracerProvider. The
    patterns come from code and are not secrets.
    """
    if matcher is None:
        return
    quoted = [json.dumps(p, ensure_ascii=False) for p in matcher.patterns]
    _diag.info("[OtelHelper] disabled tracers: %s", ", ".join(quoted))
    for pattern, text in zip(matcher.patterns, quoted):
        if not pattern.strip("*"):
            _diag.warning("[OtelHelper] tracer pattern %s disables every tracer except the helper's own %s scopes",
                          text, PROTECTED_PATTERN)
        if glob_intersect(pattern, PROTECTED_PATTERN):
            _diag.warning("[OtelHelper] tracer pattern %s can match a %s name; that helper scope stays enabled",
                          text, PROTECTED_PATTERN)


class DisabledTracer(trace.Tracer):
    """The tracer of a disabled name: every span is a new non-recording span with the parent's context (SF3).

    Not the API's ``NoOpTracer``, which returns a non-recording parent span
    itself: the helper's wrappers patch methods on the span they receive, and
    would patch the parent's object (design SF-D6.b). The signatures are the
    API's, so ``ProxyTracer`` (which forwards ``*args, **kwargs`` as given)
    works with positional arguments. Stateless: one instance serves every name.
    """

    def start_span(  # type: ignore[override]
        self,
        name: str,
        context: Any = None,
        kind: SpanKind = SpanKind.INTERNAL,
        attributes: Any = None,
        links: Any = None,
        start_time: int | None = None,
        record_exception: bool = True,
        set_status_on_exception: bool = True,
    ) -> Span:
        return parent_context_span(context)

    @_span_context_manager
    def start_as_current_span(  # type: ignore[override]
        self,
        name: str,
        context: Any = None,
        kind: SpanKind = SpanKind.INTERNAL,
        attributes: Any = None,
        links: Any = None,
        start_time: int | None = None,
        record_exception: bool = True,
        set_status_on_exception: bool = True,
        end_on_exit: bool = True,
    ) -> Iterator[Span]:
        span = self.start_span(name, context, kind, attributes, links, start_time, record_exception,
                               set_status_on_exception)
        with trace.use_span(span, end_on_exit=end_on_exit, record_exception=record_exception,
                            set_status_on_exception=set_status_on_exception) as current:
            yield current


#: The one tracer handed to every disabled name without a server failure rule.
DISABLED_TRACER = DisabledTracer()
