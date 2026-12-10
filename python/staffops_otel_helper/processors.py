"""Custom span processors: the debug marker (R9, ADR-006), gRPC span names (A30) and server.address (B85)."""

import logging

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


class ServerAddressProcessor(SpanProcessor):
    """``server.address`` of a SERVER span is the host only (specs/semconv-v1.45 B85, SM10 follow-up).

    contrib ASGI (FastAPI, Starlette; 0.63b0 to 0.67b1) writes ``server.address``
    = the socket's ``server[0]:port`` when the port is not 80
    (``get_host_port_url_tuple``, ``_set_http_host_server``), next to
    ``server.port``; semantic conventions v1.45 define ``server.address`` as a
    host name, IP address or socket path, and ``server.port`` apart. At span
    start a ``host:port`` value is split: ``server.address`` gets the host
    (an IPv6 address without its brackets) and ``server.port`` the port, as an
    int, only when it is absent. Start attributes only (where contrib writes
    them); CLIENT and other spans are left alone. The contrib HTTP server
    metrics carry no ``server.address`` (``_server_duration_attrs_new``,
    ``_server_active_requests_count_attrs_new``), so they need no change.
    """

    def on_start(self, span: Span, parent_context=None) -> None:
        try:
            if getattr(span, "kind", None) is not SpanKind.SERVER:
                return
            attributes = span.attributes or {}
            split = split_server_address(attributes.get("server.address"))
            if split is None:
                return
            host, port = split
            span.set_attribute("server.address", host)
            if port is not None and attributes.get("server.port") is None:
                span.set_attribute("server.port", port)
        except Exception as e:  # noqa: BLE001 - a span processor never raises into the instrumented call
            warn_contained(_log, "server-address", e,
                           "[OtelHelper] a server span's server.address could not be split into host and port (%s); "
                           "it keeps the instrumentation's value.", type(e).__name__)

    def on_end(self, span: ReadableSpan) -> None:
        pass

    def shutdown(self) -> None:
        pass

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True
