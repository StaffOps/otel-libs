"""Semantic conventions v1.45 for contrib's system metrics (specs/semconv-v1.45 SV-D13, task SM16).

contrib ``SystemMetricsInstrumentor`` (0.63b0 to 0.67b1) creates several metrics
under names v1.45 renamed or never had, with units that give a wrong Prometheus
suffix (``system.swap.usage`` in ``pages``, its values are bytes) and attribute
keys from before v1.45 (``state``, ``device``, ``direction``, ``type``,
``protocol``). A view cannot change a unit, so the helper hands the instrumentor
a meter-provider wrapper instead: each instrument it creates through the wrapper
gets the v1.45 name and unit, and a callback that rewrites every observation's
attributes. Nothing else goes through the wrapper, so an application's own
instrument of the same name is left alone. The scope name and version stay
upstream's; the schema URL is 1.45.0, because every instrument is rewritten
(SV-D11, task SM14).

The rewrite never raises into the SDK's collection: an observation it cannot
rewrite is passed on unchanged, warned once per metric and exception type.
"""

from __future__ import annotations

import fnmatch
import logging
import os
from collections.abc import Callable, Iterable
from typing import Any

from opentelemetry import metrics
from opentelemetry.metrics import CallbackOptions, Observation

from staffops_otel_helper._diag import warn_once_per_process
from staffops_otel_helper._scope import SCHEMA_URL as _SCHEMA_URL

_log = logging.getLogger("staffops_otel_helper.instrumentation")

#: The instrumentation scope of contrib's system metrics (its ``__name__``).
SCOPE = "opentelemetry.instrumentation.system_metrics"
#: Upstream's own variable: globs over its configuration keys (the helper also matches the names).
ENV_EXCLUDED = "OTEL_PYTHON_SYSTEM_METRICS_EXCLUDED_METRICS"

#: Upstream instrument name -> (v1.45 name, v1.45 unit). The first three are v1.45 renames;
#: the others were never in semconv under the upstream name and the v1.45 metric is the same
#: measurement (owner ruling 2026-12-09).
RENAMED: dict[str, tuple[str, str]] = {
    "system.network.connections": ("system.network.connection.count", "{connection}"),
    "system.network.packets": ("system.network.packet.count", "{packet}"),
    "process.open_file_descriptor.count": ("process.unix.file_descriptor.count", "{file_descriptor}"),
    "system.network.dropped_packets": ("system.network.packet.dropped", "{packet}"),
    "system.disk.time": ("system.disk.operation_time", "s"),
    "system.swap.utilization": ("system.paging.utilization", "1"),
    # psutil swap_memory(): "used swap memory in bytes"; upstream's unit says pages.
    "system.swap.usage": ("system.paging.usage", "By"),
}

#: Upstream configuration keys whose instrument has another name.
_KEY_NAMES = {"system.network.dropped.packets": "system.network.dropped_packets"}
#: Configuration keys of the ``process.runtime.<implementation>.*`` metrics, not created (ruling 3).
_RUNTIME_PREFIX = "process.runtime."

_CPU = {"state": "cpu.mode"}
_DISK = {"device": "system.device.name", "direction": "disk.io.direction"}
_NET = {"device": "network.interface.name", "direction": "network.io.direction"}
#: Upstream instrument name -> {upstream attribute key: v1.45 key} (SV-D13 table).
_KEYS: dict[str, dict[str, str]] = {
    "system.cpu.time": _CPU,
    "system.cpu.utilization": _CPU,
    "system.memory.usage": {"state": "system.memory.state"},
    "system.memory.utilization": {"state": "system.memory.state"},
    "system.swap.usage": {"state": "system.paging.state"},
    "system.swap.utilization": {"state": "system.paging.state"},
    "system.disk.io": _DISK,
    "system.disk.operations": _DISK,
    "system.disk.time": _DISK,
    # v1.45 gives system.network.packet.count system.device.name, the other network metrics
    # network.interface.name.
    "system.network.packets": {"device": "system.device.name", "direction": "network.io.direction"},
    "system.network.dropped_packets": _NET,
    "system.network.errors": _NET,
    "system.network.io": _NET,
    "system.network.connections": {"protocol": "network.transport", "state": "network.connection.state"},
    "process.cpu.time": {"type": "cpu.mode"},
    "process.context_switches": {"type": "process.context_switch.type"},
    "process.disk.io": {"direction": "disk.io.direction"},
    # Upstream writes `generation` (text) next to `cpython.gc.generation` ("remove this a few releases
    # after 1.40.0"): the older key goes (r12.1), as any older key next to its v1.45 one.
    "cpython.gc.collections": {"generation": "cpython.gc.generation"},
    "cpython.gc.collected_objects": {"generation": "cpython.gc.generation"},
    "cpython.gc.uncollectable_objects": {"generation": "cpython.gc.generation"},
}
#: Values of a renamed key that v1.45 spells differently; other values pass through.
_VALUES: dict[str, dict[str, str]] = {
    "cpu.mode": {"irq": "interrupt"},
    # psutil's TCP states with a v1.45 value; platform states stay as psutil gives them. NONE (every UDP
    # socket) is no state: the key is left out (_NO_VALUE).
    "network.connection.state": {
        "ESTABLISHED": "established", "SYN_SENT": "syn_sent", "SYN_RECV": "syn_received",
        "FIN_WAIT1": "fin_wait_1", "FIN_WAIT2": "fin_wait_2", "TIME_WAIT": "time_wait",
        "CLOSE": "closed", "CLOSE_WAIT": "close_wait", "LAST_ACK": "last_ack",
        "LISTEN": "listen", "CLOSING": "closing",
    },
}
#: (v1.45 key, upstream value) written as no key at all: v1.45 connection states are TCP states (r12.1).
_NO_VALUE = frozenset({("network.connection.state", "NONE")})
#: Keys with no v1.45 equivalent on that metric: dropped.
_DROPPED = {"system.network.connections": frozenset({"family", "type"})}
#: Metrics whose observations can become equal once keys are dropped: their values are summed.
_SUMMED = frozenset({"system.network.connections"})
#: Upstream instrument -> the v1.45 instrument kind, where they differ (upstream: a Gauge; r12.1).
_KIND = {"system.swap.usage": "create_observable_up_down_counter"}
#: Upstream writes ``cpu`` = psutil index + 1; v1.45 ``cpu.logical_number`` is 0-based.
_LOGICAL_CPU = frozenset({"system.cpu.time", "system.cpu.utilization"})


def rewrite_attributes(name: str, attributes: Any) -> Any:
    """``attributes`` of upstream instrument ``name`` with the v1.45 keys and values (SV-D13).

    Returns the same object when nothing applies. A v1.45 key upstream already wrote keeps its
    value and the older key is dropped.
    """
    keys = _KEYS.get(name)
    if not attributes or keys is None:
        return attributes
    dropped = _DROPPED.get(name, ())
    out = {}
    for key, value in attributes.items():
        if key in dropped:
            continue
        new = keys.get(key, key)
        if new != key:
            if new in attributes:
                continue
            values = _VALUES.get(new)
            if values is not None and isinstance(value, str):
                value = values.get(value, value)
            if (new, value) in _NO_VALUE:
                continue
        out[new] = value
    if name in _LOGICAL_CPU and "cpu.logical_number" not in attributes:
        cpu = out.get("cpu")
        if isinstance(cpu, int) and not isinstance(cpu, bool) and cpu >= 1:
            del out["cpu"]
            out["cpu.logical_number"] = cpu - 1
    return out


def _rewritten(name: str, observation: Observation) -> Observation:
    """One observation with v1.45 attributes; on an internal failure, the observation as given."""
    try:
        attributes = rewrite_attributes(name, observation.attributes)
        if attributes is observation.attributes:
            return observation
        return Observation(observation.value, attributes, getattr(observation, "context", None))
    except Exception as e:  # noqa: BLE001 - never into the SDK's collection
        warn_once_per_process(
            _log, f"system-metrics:rewrite:{name}:{type(e).__name__}",
            "[OtelHelper] %s: an observation was exported with upstream's attribute keys (%s).",
            name, type(e).__name__)
        return observation


def _each(name: str, observations: Iterable[Observation]) -> Iterable[Observation]:
    for observation in observations:
        yield _rewritten(name, observation)


def _summed(name: str, observations: Iterable[Observation]) -> Iterable[Observation]:
    """Rewritten observations, the values of equal attribute sets added (one value per set)."""
    totals: dict = {}
    for observation in observations:
        observation = _rewritten(name, observation)
        try:
            key = tuple(sorted((observation.attributes or {}).items()))
            previous = totals.get(key)
        except TypeError:  # an unhashable value: passed on as it is
            yield observation
            continue
        totals[key] = observation if previous is None else Observation(
            previous.value + observation.value, previous.attributes, getattr(previous, "context", None))
    yield from totals.values()


def _wrap_callback(name: str, callback: Any) -> Any:
    """``callback`` whose observations get the v1.45 attributes of upstream instrument ``name``."""
    if name not in _KEYS:
        return callback
    if not callable(callback):  # a generator object: the SDK sends it options; not rewritten
        warn_once_per_process(
            _log, f"system-metrics:uncallable:{name}",
            "[OtelHelper] %s: its observations keep upstream's attribute keys (its callback is not a function).",
            name)
        return callback
    each = _summed if name in _SUMMED else _each

    def observe(options: CallbackOptions) -> Iterable[Observation]:
        return each(name, callback(options))

    return observe


class _RenamingMeter:
    """The real meter, with v1.45 names, units and attributes on the observable instruments."""

    def __init__(self, meter: metrics.Meter) -> None:
        self._meter = meter

    def __getattr__(self, attribute: str) -> Any:
        return getattr(self._meter, attribute)

    def _create(self, create: Callable[..., Any], name: str, callbacks: Any, unit: str,
                description: str, kwargs: dict) -> Any:
        new_name, new_unit = RENAMED.get(name, (name, unit))
        kind = _KIND.get(name)
        if kind is not None:
            create = getattr(self._meter, kind)
        if callbacks:
            callbacks = [_wrap_callback(name, callback) for callback in callbacks]
        return create(name=new_name, callbacks=callbacks, unit=new_unit, description=description, **kwargs)

    def create_observable_counter(self, name: str, callbacks: Any = None, unit: str = "",
                                  description: str = "", **kwargs: Any) -> Any:
        return self._create(self._meter.create_observable_counter, name, callbacks, unit, description, kwargs)

    def create_observable_up_down_counter(self, name: str, callbacks: Any = None, unit: str = "",
                                          description: str = "", **kwargs: Any) -> Any:
        return self._create(self._meter.create_observable_up_down_counter, name, callbacks, unit,
                            description, kwargs)

    def create_observable_gauge(self, name: str, callbacks: Any = None, unit: str = "",
                                description: str = "", **kwargs: Any) -> Any:
        return self._create(self._meter.create_observable_gauge, name, callbacks, unit, description, kwargs)


class RenamingMeterProvider(metrics.MeterProvider):
    """Meter provider for ``SystemMetricsInstrumentor.instrument(meter_provider=...)`` (SV-D13).

    ``provider`` None: the global one when upstream asks for its meter, which is what upstream
    does without a ``meter_provider`` (during setup: the API proxy, bound to the helper's provider
    once installed).
    """

    def __init__(self, provider: metrics.MeterProvider | None = None) -> None:
        self._provider = provider

    def get_meter(self, name: str, version: str | None = None, schema_url: str | None = None,
                  attributes: Any = None) -> Any:
        provider = self._provider if self._provider is not None else metrics.get_meter_provider()
        # Every instrument of this meter is rewritten to v1.45, so it declares 1.45.0 (SV-D11 M3; SM14),
        # not upstream's 1.11.0. The name and the version stay upstream's.
        return _RenamingMeter(provider.get_meter(name, version, _SCHEMA_URL, attributes))


def _names(key: str) -> tuple[str, ...]:
    """A configuration key, the name upstream creates for it and its v1.45 name."""
    name = _KEY_NAMES.get(key, key)
    renamed = RENAMED.get(name)
    return (key, name) + ((renamed[0],) if renamed else ())


def helper_config(module: Any) -> dict | None:
    """The instrumentor's ``config``: upstream's default without ``process.runtime.*`` (ruling 3).

    ``OTEL_PYTHON_SYSTEM_METRICS_EXCLUDED_METRICS`` globs (upstream's ``fnmatch``) drop a key
    when they match the key, the name upstream creates for it or its v1.45 name; upstream only
    matches the key. None (upstream builds its own, warned once) when the module has no
    ``_DEFAULT_CONFIG`` dictionary.
    """
    default = getattr(module, "_DEFAULT_CONFIG", None)
    if not isinstance(default, dict):
        warn_once_per_process(
            _log, "system-metrics:no-default-config",
            "[OtelHelper] opentelemetry-instrumentation-system-metrics has no _DEFAULT_CONFIG: its own "
            "configuration is used, so the process.runtime.* metrics may be exported.")
        return None
    patterns = [p.strip() for p in os.environ.get(ENV_EXCLUDED, "").split(",") if p.strip()]
    config = {}
    for key, value in default.items():
        if key.startswith(_RUNTIME_PREFIX):
            continue
        if any(fnmatch.fnmatch(name, pattern) for name in _names(key) for pattern in patterns):
            continue
        config[key] = list(value) if isinstance(value, (list, tuple)) else value
    return config


def disabled_metric_pairs() -> tuple[tuple[str, str], ...]:
    """(upstream name, v1.45 name) of every renamed instrument, for the disabled-metric views."""
    return tuple((old, new) for old, (new, _unit) in RENAMED.items())
