"""Instrumentation scope of the opt-in packages (specs/semconv-v1.45 SV11, design SV-D11).

Every tracer and meter the SQL, Redis and AWS opt-ins hand to contrib asks the
provider for ``StaffOps.OtelHelper.<Package>`` and the helper's version instead
of the name and version contrib requests; the schema URL and the attributes
contrib passes are kept (spans and untouched instruments keep upstream's URL).
The helper's own instruments use :data:`SCHEMA_URL`. The same names are used in
Go, Python and Node.js.

A wrapper replaces the name; it never stacks on itself in a way that changes the
result: re-scoping twice gives the same scope.
"""

from __future__ import annotations

import logging
from typing import Any

from opentelemetry import metrics

from staffops_otel_helper._diag import warn_once_per_process

_log = logging.getLogger("staffops_otel_helper.instrumentation")

SQL = "StaffOps.OtelHelper.Sql"
REDIS = "StaffOps.OtelHelper.Redis"
AWS = "StaffOps.OtelHelper.AWS"
#: The MongoDB opt-in (specs/mongodb-instrumentation MG-D9): its spans, metric and records (owner Q14).
MONGO = "StaffOps.OtelHelper.Mongo"
#: The Kafka opt-in (specs/messaging-instrumentation MQ16, MQ-D16): its spans, metrics and records.
KAFKA = "StaffOps.OtelHelper.Kafka"
#: The RabbitMQ opt-in (specs/messaging-instrumentation MQ16, MQ-D16): its spans, metrics and records.
RABBITMQ = "StaffOps.OtelHelper.RabbitMQ"
#: Child loggers of the failure channel whose records are exported under a package scope with the
#: helper's version (MG-D9, owner Q14, 2026-12-07): logging_setup.HelperLogHandler and the stdout fallback.
RECORD_LOGGERS = {"staffops_otel_helper.failure.mongo": MONGO}
RECORD_LOGGERS["staffops_otel_helper.failure.kafka"] = KAFKA  # MQ16 (MX7)
RECORD_LOGGERS["staffops_otel_helper.failure.rabbitmq"] = RABBITMQ  # MQ16 (MX8)
#: The semantic-conventions version of every instrument the helper owns or rewrites (M3).
SCHEMA_URL = "https://opentelemetry.io/schemas/1.45.0"
#: The distribution whose version is the scope version.
DISTRIBUTION = "staffops-otel-helper"

_version: list = []


def version() -> str:
    """The installed distribution's version (PEP 440 spelling, ``0.3.0rc3``), read once per process.

    A copy without distribution metadata (vendored) gives ``""``, warned once:
    the scope then has no version, nothing else changes.
    """
    if not _version:
        try:
            from importlib.metadata import version as _dist_version

            value = _dist_version(DISTRIBUTION)
            if not isinstance(value, str) or not value:
                raise ValueError("no version in the distribution metadata")  # some importlib versions give None
            _version.append(value)
        except Exception as e:  # noqa: BLE001 - PackageNotFoundError, or broken metadata
            warn_once_per_process(
                _log, "scope:version",
                "[OtelHelper] the %s distribution metadata could not be read (%s); the instrumentation "
                "scopes StaffOps.OtelHelper.* have no version.", DISTRIBUTION, type(e).__name__)
            _version.append("")
    return _version[0]


def _rescoped(scope: str, name_key: str, version_key: str, args: tuple, kwargs: dict) -> tuple[tuple, dict]:
    """``(args, kwargs)`` of a ``get_tracer`` / ``get_meter`` call with ``scope`` and :func:`version`.

    The name and the version are the first two parameters of both calls in every
    supported API version; the schema URL and attributes stay where the caller put them.
    """
    rest = args[2:]
    kwargs = {k: v for k, v in kwargs.items() if k not in (name_key, version_key)}
    return (scope, version() or None, *rest), kwargs


def get_tracer(provider: Any, scope: str, *args: Any, **kwargs: Any) -> Any:
    """``provider.get_tracer`` with ``scope`` as the name and the helper's version (SV-D11)."""
    args, kwargs = _rescoped(scope, "instrumenting_module_name", "instrumenting_library_version", args, kwargs)
    return provider.get_tracer(*args, **kwargs)


def get_meter(provider: Any, scope: str, *args: Any, **kwargs: Any) -> Any:
    """``provider.get_meter`` with ``scope`` as the name and the helper's version (SV-D11)."""
    args, kwargs = _rescoped(scope, "name", "version", args, kwargs)
    return provider.get_meter(*args, **kwargs)


class RescopedMeterProvider(metrics.MeterProvider):
    """The meter provider an opt-in passes contrib (``meter_provider=``): its meters are under ``scope``.

    Resolves the global provider at each ``get_meter`` when built without one,
    so a meter requested before ``setup_telemetry()`` follows the helper's
    provider through the API proxy. Every other attribute is the provider's.
    """

    def __init__(self, scope: str, provider: Any = None) -> None:
        self._scope = scope
        self._provider = provider

    def _target(self) -> Any:
        return self._provider if self._provider is not None else metrics.get_meter_provider()

    def get_meter(self, *args: Any, **kwargs: Any) -> Any:
        return get_meter(self._target(), self._scope, *args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):  # never forwards its own state (copy, pickle: no recursion)
            raise AttributeError(name)
        return getattr(self._target(), name)
