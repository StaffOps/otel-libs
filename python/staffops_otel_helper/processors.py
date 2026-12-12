"""Custom span processors: the debug marker (R9, ADR-006), gRPC span names (A30) and server.address (B85)."""

import logging
from collections.abc import Mapping
from typing import Any

from opentelemetry.sdk.trace import SpanProcessor, ReadableSpan
from opentelemetry.trace import Span, SpanKind

from staffops_otel_helper._diag import warn_contained

_log = logging.getLogger("staffops_otel_helper.tracing")


class DebugProcessor(SpanProcessor):
    """Sets span attribute ``debug=true`` on the service's entry spans (R9, ADR-006).

    Entry spans are spans with no parent or a **remote** parent; spans with a
    local parent are left alone. Installed only when debug mode is on in local
    config (``OTEL_HELPER_DEBUG_LEVEL`` / ``debug_level``): the marker is never
    derived from inbound tracestate or baggage, and tracestate is never written.

    The Collector tail_sampling policy 'debug-forced-attribute' uses:
        type: string_attribute
        string_attribute:
            key: debug
            values: ["true"]

    This ensures 100% sampling for debug traces regardless of language.
    """

    def on_start(self, span: Span, parent_context=None) -> None:
        parent = span.parent
        if parent is None or parent.is_remote:
            span.set_attribute("debug", "true")

    def on_end(self, span: ReadableSpan) -> None:
        pass

    def shutdown(self) -> None:
        pass

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True


class GrpcSpanNameProcessor(SpanProcessor):
    """Names contrib gRPC spans ``<package.Service>/<Method>`` (contract D1 "gRPC span names", A30).

    semconv v1.45 names an RPC span ``{rpc.method}``, the fully-qualified
    method without a leading ``/`` (``docs/rpc/rpc-spans.md``), as Go's
    otelgrpc and the Node.js helper do. contrib grpc 0.63b0–0.67b1 names its
    CLIENT and SERVER spans by the full method (``/pkg.Svc/Method``) and passes
    ``rpc.system=grpc``, ``rpc.service`` and ``rpc.method`` (the bare method)
    as span-start attributes, from which the helper's wrapper makes
    ``rpc.system.name`` and, with ``rpc`` or ``rpc/dup``, a fully-qualified
    ``rpc.method`` (``_grpc_status.start_attributes``); a span whose name is
    exactly ``/<rpc.service>/<rpc.method>``, or ``/<rpc.method>`` with the
    qualified method, is renamed at start, before any exporter
    sees it. Any other span (an app's own, or a contrib release that already
    uses the semconv name) is left alone. The health-check sampler decides
    before this rename and matches both forms.
    """

    def on_start(self, span: Span, parent_context=None) -> None:
        try:
            attributes = span.attributes or {}
            if "grpc" not in (attributes.get("rpc.system.name"), attributes.get("rpc.system")):
                return
            service, method = attributes.get("rpc.service"), attributes.get("rpc.method")
            if not isinstance(method, str):
                return
            full = f"{service}/{method}" if isinstance(service, str) else None
            name = next((n for n in (full, method if "/" in method else None) if n and span.name == f"/{n}"), None)
            if name is not None:
                span.update_name(name)
        except Exception as e:  # noqa: BLE001 - a span processor never raises into the instrumented call
            warn_contained(_log, "grpc-span-name", e,
                           "[OtelHelper] a gRPC span could not be renamed to its semantic-conventions name (%s); "
                           "it keeps the instrumentation's name.", type(e).__name__)

    def on_end(self, span: ReadableSpan) -> None:
        pass

    def shutdown(self) -> None:
        pass

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True


#: The largest TCP port.
_MAX_PORT = 65535


def split_server_address(value: object) -> tuple[str, int | None] | None:
    """``(host, port)`` of a ``server.address`` written as ``host:port``, or None to leave it.

    ``host:8080`` gives ``("host", 8080)``; ``[::1]:8080`` gives ``("::1", 8080)``;
    ``[::1]`` gives ``("::1", None)`` (the brackets only). A value with no port
    (``host``), a bare IPv6 address (``::1``: its last group is no port), an
    empty host or a port that is not a decimal 1-65535 is left as it is (None).
    """
    if not isinstance(value, str) or not value:
        return None
    if value.startswith("["):
        end = value.find("]")
        if end <= 1:
            return None
        host, rest = value[1:end], value[end + 1:]
        if rest == "":
            return host, None
        if not rest.startswith(":"):
            return None
        port_text = rest[1:]
    else:
        host, sep, port_text = value.rpartition(":")
        if not sep or not host or ":" in host:
            return None  # no port, or a bare IPv6 address
    if not (port_text.isascii() and port_text.isdigit()) or len(port_text) > 5:
        return None
    port = int(port_text)
    if not 1 <= port <= _MAX_PORT:
        return None
    return host, port


def _split_attributes(attributes: Mapping[str, Any], current: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The B85 rewrite of an attribute batch, or None when it needs none.

    ``server.address`` = ``host:port`` becomes the host; ``server.port`` gets
    the port only when neither the batch nor ``current`` (the span's attributes)
    holds one. Every other key is copied as it is.
    """
    split = split_server_address(attributes.get("server.address"))
    if split is None:
        return None
    host, port = split
    out = dict(attributes)
    out["server.address"] = host
    if port is not None and out.get("server.port") is None and (current or {}).get("server.port") is None:
        out["server.port"] = port
    return out


def _report_split_failure(error: BaseException) -> None:
    warn_contained(_log, "server-address", error,
                   "[OtelHelper] a server span's server.address could not be split into host and port (%s); "
                   "it keeps the instrumentation's value.", type(error).__name__)


class ServerAddressProcessor(SpanProcessor):
    """``server.address`` of a SERVER span is the host only (specs/semconv-v1.45 B85, SM10 follow-up).

    contrib ASGI (FastAPI, Starlette; 0.63b0 to 0.67b1) writes ``server.address``
    = the socket's ``server[0]:port`` when the port is not 80
    (``get_host_port_url_tuple``, ``_set_http_host_server``), next to
    ``server.port``; semantic conventions v1.45 define ``server.address`` as a
    host name, IP address or socket path, and ``server.port`` apart. A
    ``host:port`` value is split: ``server.address`` gets the host (an IPv6
    address without its brackets) and ``server.port`` the port, as an int, only
    when it is absent.

    contrib passes the attributes at span start and then writes the same dict
    again on the live span (``OpenTelemetryMiddleware.__call__``: one
    ``set_attribute`` per key in 0.63b0, ``set_attributes`` in 0.67b1), which
    would put ``host:port`` back. So ``on_start`` splits the start attributes
    and patches the live SERVER span's ``set_attribute`` / ``set_attributes``
    (as the A28 URL redaction does): a later ``host:port`` write is split
    the same way; every other write passes through unchanged. CLIENT and other
    spans are left alone. The contrib HTTP server metrics carry no
    ``server.address`` (``_server_duration_attrs_new``,
    ``_server_active_requests_count_attrs_new``), so they need no change.
    """

    def on_start(self, span: Span, parent_context=None) -> None:
        try:
            if getattr(span, "kind", None) is not SpanKind.SERVER:
                return
            attributes = span.attributes or {}
            rewritten = _split_attributes({"server.address": attributes.get("server.address")}, attributes)
            if rewritten is not None:
                span.set_attribute("server.address", rewritten["server.address"])
                if "server.port" in rewritten:
                    span.set_attribute("server.port", rewritten["server.port"])
            self._wrap(span)
        except Exception as e:  # noqa: BLE001 - a span processor never raises into the instrumented call
            _report_split_failure(e)

    @staticmethod
    def _wrap(span: Span) -> None:
        """Patch the live span so a later ``host:port`` ``server.address`` write is split too."""
        original_attribute = span.set_attribute
        original_attributes = getattr(span, "set_attributes", None)

        def current() -> Mapping[str, Any] | None:
            try:
                return span.attributes
            except Exception:  # noqa: BLE001 - unreadable: the port is not added
                return {"server.port": True}

        def set_attribute(key: str, value: Any) -> Any:
            if key == "server.address":
                try:
                    rewritten = _split_attributes({"server.address": value}, current())
                except Exception as e:  # noqa: BLE001 - never raise into the instrumented call
                    _report_split_failure(e)
                    rewritten = None
                if rewritten is not None:
                    result = original_attribute("server.address", rewritten["server.address"])
                    if "server.port" in rewritten:
                        original_attribute("server.port", rewritten["server.port"])
                    return result
            return original_attribute(key, value)

        def set_attributes(attributes: Any) -> Any:
            try:
                if isinstance(attributes, Mapping) and "server.address" in attributes:
                    rewritten = _split_attributes(attributes, current())
                    if rewritten is not None:
                        attributes = rewritten
            except Exception as e:  # noqa: BLE001 - passed on as given
                _report_split_failure(e)
            return original_attributes(attributes)

        try:
            span.set_attribute = set_attribute  # type: ignore[method-assign]
            if original_attributes is not None:
                span.set_attributes = set_attributes  # type: ignore[method-assign]
        except AttributeError:  # a span type with __slots__: start attributes only
            pass

    def on_end(self, span: ReadableSpan) -> None:
        pass

    def shutdown(self) -> None:
        pass

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True
