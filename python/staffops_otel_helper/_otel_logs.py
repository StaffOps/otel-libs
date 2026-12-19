"""The OpenTelemetry logs modules under their current or their former name (specs/semconv-v1.45 SM2).

opentelemetry-python 1.46 made the logs modules public (``opentelemetry.logs``,
``opentelemetry.sdk.logs``, ``...otlp.proto.*.log_exporter``) and left the
underscored names behind as aliases that write a ``DeprecationWarning`` and are
removed later. The helper supports 1.42-1.46, so it takes the public name and
falls back to the underscored one. Delete this module when the floor is 1.46.
"""

from __future__ import annotations

import importlib
from types import ModuleType

#: Public name (1.46) -> the only name before it.
RENAMED = {
    "opentelemetry.logs": "opentelemetry._logs",
    "opentelemetry.sdk.logs": "opentelemetry.sdk._logs",
    "opentelemetry.sdk.logs.export": "opentelemetry.sdk._logs.export",
    "opentelemetry.exporter.otlp.proto.grpc.log_exporter": "opentelemetry.exporter.otlp.proto.grpc._log_exporter",
    "opentelemetry.exporter.otlp.proto.http.log_exporter": "opentelemetry.exporter.otlp.proto.http._log_exporter",
}


def import_logs_module(name: str) -> ModuleType:
    """Import the logs module with the public ``name``, or its former name on an older OpenTelemetry."""
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as e:
        # Only "this OpenTelemetry has no such module": a dependency missing inside it is reported.
        if e.name is None or not (name == e.name or name.startswith(e.name + ".")):
            raise
        return importlib.import_module(RENAMED[name])
