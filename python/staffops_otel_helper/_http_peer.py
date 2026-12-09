"""``network.peer.*`` on contrib httpx and requests client spans (specs/semconv-v1.45 SV-D13, SM16).

contrib httpx and requests (0.63b0 to 0.67b1) write ``network.peer.address`` = the
URL's host and ``network.peer.port`` = its explicit port on every client span.
v1.45 defines ``network.peer.address`` as the peer's address (an IP or a socket
path), not a host name (owner ruling 2026-12-09): the tracer handed to those two
instrumentors removes both keys from the start attributes unless the host is an
IP literal. ``server.address`` keeps the host name. Only the helper's
instrumentation goes through it; the application's own spans are left alone.
"""

from __future__ import annotations

import ipaddress
from typing import Any

from opentelemetry import trace

PEER_ADDRESS = "network.peer.address"
PEER_PORT = "network.peer.port"
#: Position of ``attributes`` in ``Tracer.start_span`` / ``start_as_current_span``.
_ATTRIBUTES_ARG = 3


def is_ip_literal(host: Any) -> bool:
    """``host`` is an IPv4 or IPv6 address (brackets and an IPv6 zone allowed)."""
    if not isinstance(host, str) or not host:
        return False
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def peer_attributes(attributes: Any) -> Any:
    """``attributes`` without ``network.peer.*`` when the address is not an IP literal (same object otherwise)."""
    try:
        if not attributes or PEER_ADDRESS not in attributes or is_ip_literal(attributes[PEER_ADDRESS]):
            return attributes
        return {k: v for k, v in attributes.items() if k not in (PEER_ADDRESS, PEER_PORT)}
    except Exception:  # noqa: BLE001 - an odd mapping: the span starts as upstream asked
        return attributes


def _filtered(args: tuple, kwargs: dict) -> tuple[tuple, dict]:
    if "attributes" in kwargs:
        kwargs = {**kwargs, "attributes": peer_attributes(kwargs["attributes"])}
    elif len(args) > _ATTRIBUTES_ARG:
        args = (*args[:_ATTRIBUTES_ARG], peer_attributes(args[_ATTRIBUTES_ARG]), *args[_ATTRIBUTES_ARG + 1:])
    return args, kwargs


class _PeerTracer(trace.Tracer):
    """The real tracer; spans start without a host name in ``network.peer.address``."""

    def __init__(self, tracer: trace.Tracer) -> None:
        self._tracer = tracer

    def __getattr__(self, attribute: str) -> Any:
        return getattr(self._tracer, attribute)

    def start_span(self, *args: Any, **kwargs: Any) -> trace.Span:
        args, kwargs = _filtered(args, kwargs)
        return self._tracer.start_span(*args, **kwargs)

    def start_as_current_span(self, *args: Any, **kwargs: Any) -> Any:  # type: ignore[override]
        args, kwargs = _filtered(args, kwargs)
        return self._tracer.start_as_current_span(*args, **kwargs)


class _PeerTracerProvider(trace.TracerProvider):
    """Wraps the global TracerProvider (the API proxy until the helper's provider is installed)."""

    def __init__(self, provider: trace.TracerProvider) -> None:
        self._provider = provider

    def get_tracer(self, *args: Any, **kwargs: Any) -> trace.Tracer:
        return _PeerTracer(self._provider.get_tracer(*args, **kwargs))


def instrument_kwargs() -> dict:
    """``instrument()`` kwargs of the helper's httpx and requests instrumentors."""
    return {"tracer_provider": _PeerTracerProvider(trace.get_tracer_provider())}
