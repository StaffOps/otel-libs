"""specs/semconv-v1.45 SV13, SM16, design SV-D13 (owner rulings of 2026-12-09).

Python system metrics under the v1.45 names, units, attribute keys and values;
no ``process.runtime.*``; disabled-metric patterns on the old and the new names;
``network.peer.*`` on httpx and requests client spans only for IP literals. The
suite runs on both contrib ends (python/ci/lower.txt and the latest pins).
"""

from __future__ import annotations

import collections
import json
import os
import subprocess
import sys
import textwrap
import importlib
import logging
import re
import socket

import pytest
from opentelemetry import metrics, trace
from opentelemetry.metrics import Observation
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader

from staffops_otel_helper import TelemetryOptions, setup_telemetry, shutdown_telemetry
from staffops_otel_helper import _http_peer, _system_metrics
from staffops_otel_helper.metrics import _REGISTRY

sm = pytest.importorskip("opentelemetry.instrumentation.system_metrics")
SystemMetricsInstrumentor = sm.SystemMetricsInstrumentor

#: Every pre-v1.45 key upstream writes on the metrics the helper rewrites.
OLD_KEYS = {"state", "device", "direction", "protocol", "family", "cpu", "generation"}
NEW_NAMES = {"system.network.packet.count", "system.network.packet.dropped", "system.disk.operation_time",
             "system.paging.usage", "system.paging.utilization", "process.unix.file_descriptor.count"}
OLD_NAMES = {"system.network.connections", "system.network.packets", "system.network.dropped_packets",
             "system.disk.time", "system.swap.usage", "system.swap.utilization",
             "process.open_file_descriptor.count"}


# ── the attribute rewrite ──


def test_cpu_mode_interrupt_and_zero_based_logical_number():
    """SM16 ruling 2: ``state`` -> ``cpu.mode`` (``irq`` -> ``interrupt``), ``cpu`` (1-based) -> ``cpu.logical_number``."""
    rw = _system_metrics.rewrite_attributes
    assert rw("system.cpu.time", {"state": "irq", "cpu": 1}) == {"cpu.mode": "interrupt", "cpu.logical_number": 0}
    assert rw("system.cpu.utilization", {"state": "idle", "cpu": 4}) == {"cpu.mode": "idle", "cpu.logical_number": 3}
    # Anything but a positive int keeps upstream's key; a cpu.logical_number upstream wrote wins.
    assert rw("system.cpu.time", {"state": "user", "cpu": "1"}) == {"cpu.mode": "user", "cpu": "1"}
    assert rw("system.cpu.time", {"state": "user", "cpu": 0}) == {"cpu.mode": "user", "cpu": 0}
    assert rw("system.cpu.time", {"state": "user", "cpu": True}) == {"cpu.mode": "user", "cpu": True}
    assert rw("system.cpu.time", {"cpu": 2, "cpu.logical_number": 1}) == {"cpu": 2, "cpu.logical_number": 1}
    # irq only on the renamed key of the CPU metrics.
    assert rw("process.cpu.time", {"type": "system"}) == {"cpu.mode": "system"}


@pytest.mark.parametrize("name,given,expected", [
    ("system.memory.usage", {"state": "cached"}, {"system.memory.state": "cached"}),  # Q12: values kept
    ("system.memory.utilization", {"state": "free"}, {"system.memory.state": "free"}),
    ("system.swap.usage", {"state": "used"}, {"system.paging.state": "used"}),
    ("system.swap.utilization", {"state": "free"}, {"system.paging.state": "free"}),
    ("system.disk.io", {"device": "sda", "direction": "read"}, {"system.device.name": "sda", "disk.io.direction": "read"}),
    ("system.disk.operations", {"device": "sda", "direction": "write"},
     {"system.device.name": "sda", "disk.io.direction": "write"}),
    ("system.disk.time", {"device": "sda", "direction": "read"}, {"system.device.name": "sda", "disk.io.direction": "read"}),
    # v1.45: packet.count has system.device.name, the other network metrics network.interface.name.
    ("system.network.packets", {"device": "eth0", "direction": "receive"},
     {"system.device.name": "eth0", "network.io.direction": "receive"}),
    ("system.network.dropped_packets", {"device": "eth0", "direction": "transmit"},
     {"network.interface.name": "eth0", "network.io.direction": "transmit"}),
    ("system.network.errors", {"device": "lo", "direction": "receive"},
     {"network.interface.name": "lo", "network.io.direction": "receive"}),
    ("system.network.io", {"device": "lo", "direction": "receive"},
     {"network.interface.name": "lo", "network.io.direction": "receive"}),
    ("process.context_switches", {"type": "voluntary"}, {"process.context_switch.type": "voluntary"}),
    ("process.disk.io", {"direction": "write"}, {"disk.io.direction": "write"}),
    ("system.network.connections", {"protocol": "udp", "state": "NONE", "family": 2, "type": 2},
     {"network.transport": "udp"}),  # r12.1: psutil's NONE is no TCP state, the key is left out
])
def test_keys_follow_v1_45(name, given, expected):
    """SM16 ruling 2: the SV-D13 key table, one row per metric."""
    assert _system_metrics.rewrite_attributes(name, given) == expected


@pytest.mark.parametrize("psutil_state,value", [
    ("ESTABLISHED", "established"), ("SYN_SENT", "syn_sent"), ("SYN_RECV", "syn_received"),
    ("FIN_WAIT1", "fin_wait_1"), ("FIN_WAIT2", "fin_wait_2"), ("TIME_WAIT", "time_wait"), ("CLOSE", "closed"),
    ("CLOSE_WAIT", "close_wait"), ("LAST_ACK", "last_ack"), ("LISTEN", "listen"), ("CLOSING", "closing"),
    ("DELETE_TCB", "DELETE_TCB"), ("BOUND", "BOUND"),
])
def test_connection_states_map_one_to_one(psutil_state, value):
    """SM16 ruling 2: the eleven TCP states -> v1.45 values; states without one stay as psutil gives them."""
    out = _system_metrics.rewrite_attributes("system.network.connections", {"state": psutil_state, "protocol": "tcp"})
    assert out == {"network.connection.state": value, "network.transport": "tcp"}


def test_untouched_names_and_keys_pass_through():
    """SV-D13: a metric without rules keeps its attributes object; an unknown key passes; a v1.45 key upstream wrote wins."""
    attributes = {"cpython.gc.generation": 0}
    assert _system_metrics.rewrite_attributes("cpython.gc.collections", attributes) is not attributes
    assert _system_metrics.rewrite_attributes("process.memory.usage", attributes) is attributes  # no rule
    assert _system_metrics.rewrite_attributes("system.disk.io", {}) == {}
    assert _system_metrics.rewrite_attributes("system.disk.io", {"device": "a", "x": 1}) == {
        "system.device.name": "a", "x": 1}
    assert _system_metrics.rewrite_attributes("system.disk.io", {"device": "a", "system.device.name": "b"}) == {
        "system.device.name": "b"}


def test_rewrite_failure_keeps_the_observation_and_warns_per_metric_and_type(monkeypatch, caplog):
    """SM16: the helper's failure never reaches the collection; each metric and exception type is warned once."""
    calls = iter([KeyError("x"), KeyError("y"), TypeError("z")])

    def broken(name, attributes):
        raise next(calls)

    monkeypatch.setattr(_system_metrics, "rewrite_attributes", broken)
    observation = Observation(1, {"device": "sda"})
    with caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
        for _ in range(3):
            assert _system_metrics._rewritten("system.disk.io", observation) is observation
    messages = [r.getMessage() for r in caplog.records]
    assert sum("KeyError" in m for m in messages) == 1, messages
    assert sum("TypeError" in m for m in messages) == 1, messages


def test_summed_observations_with_unhashable_values_pass_through():
    """SV-D13 decision 2: the sum keeps an observation whose attributes cannot be keyed."""
    observations = [Observation(1, {"protocol": "tcp", "state": "LISTEN", "x": [1]}),
                    Observation(2, {"protocol": "tcp", "state": "LISTEN", "family": 2}),
                    Observation(3, {"protocol": "tcp", "state": "LISTEN", "family": 10})]
    out = list(_system_metrics._summed("system.network.connections", observations))
    assert [o.value for o in out] == [1, 5]
    assert out[1].attributes == {"network.transport": "tcp", "network.connection.state": "listen"}


# ── the real instrumentor through the wrapper ──


def _collect(config=None, provider_kwargs=None):
    """Instrument upstream with the helper's wrapper on a private provider; the metrics by name."""
    reader = InMemoryMetricReader()
    provider = MeterProvider(metric_readers=[reader], **(provider_kwargs or {}))
    instrumentor = SystemMetricsInstrumentor(config=_system_metrics.helper_config(sm) if config is None else config)
    instrumentor.instrument(meter_provider=_system_metrics.RenamingMeterProvider(provider))
    try:
        data = reader.get_metrics_data()
    finally:
        instrumentor.uninstrument()
        provider.shutdown()
    found = {}
    for rm in data.resource_metrics if data else ():
        for scope_metrics in rm.scope_metrics:
            for metric in scope_metrics.metrics:
                found[metric.name] = (metric, scope_metrics.scope)
    return found


def test_real_instrumentor_has_v1_45_names_units_and_keys():
    """SV13, SM16 rulings 1-3 against the installed contrib: names, units, keys, scope, no process.runtime.*."""
    found = _collect()
    assert NEW_NAMES <= set(found), sorted(found)
    assert not OLD_NAMES & set(found), sorted(found)
    assert not [n for n in found if n.startswith("process.runtime.")], sorted(found)
    units = {n: m.unit for n, (m, _) in found.items()}
    assert units["system.paging.usage"] == "By"
    assert units["system.network.packet.count"] == "{packet}"
    assert units["system.network.packet.dropped"] == "{packet}"
    assert units["process.unix.file_descriptor.count"] == "{file_descriptor}"
    assert units["system.disk.operation_time"] == "s"
    for name, (metric, scope) in found.items():
        assert scope.name == _system_metrics.SCOPE  # the scope stays upstream's (SM14 owns it)
        for point in metric.data.data_points:
            assert not OLD_KEYS & set(point.attributes or {}), (name, dict(point.attributes))
    cpu_numbers = {p.attributes.get("cpu.logical_number") for p in found["system.cpu.time"][0].data.data_points}
    assert 0 in cpu_numbers, cpu_numbers  # 0-based
    assert found["process.cpu.time"][0].data.data_points[0].attributes.get("cpu.mode") in ("user", "system")


_Conn = collections.namedtuple("_Conn", "fd family type laddr raddr status pid")


def test_connection_counts_that_differ_only_by_family_are_summed(monkeypatch):
    """SV-D13 decision 2: `family` and `type` dropped, so IPv4 and IPv6 counts add up (an async instrument keeps one value)."""
    conns = [_Conn(1, socket.AF_INET, socket.SOCK_STREAM, (), (), "LISTEN", 1),
             _Conn(2, socket.AF_INET6, socket.SOCK_STREAM, (), (), "LISTEN", 1),
             _Conn(3, socket.AF_INET6, socket.SOCK_STREAM, (), (), "ESTABLISHED", 1),
             _Conn(4, socket.AF_INET, socket.SOCK_DGRAM, (), (), "NONE", 1)]
    monkeypatch.setattr(sm.psutil, "net_connections", lambda *a, **k: conns)
    found = _collect(config={"system.network.connections": ["family", "type"]})
    metric, _ = found["system.network.connection.count"]
    assert metric.unit == "{connection}"
    points = {tuple(sorted(p.attributes.items())): p.value for p in metric.data.data_points}
    assert points == {
        (("network.connection.state", "listen"), ("network.transport", "tcp")): 2,
        (("network.connection.state", "established"), ("network.transport", "tcp")): 1,
        (("network.transport", "udp"),): 1,
    }


def test_cpu_irq_is_interrupt_on_real_callbacks(monkeypatch):
    """SM16 ruling 2 on upstream's own callback: every CPU, 0-based, `irq` as `interrupt`."""
    times = collections.namedtuple("times", "user system idle irq")
    monkeypatch.setattr(sm.psutil, "cpu_times", lambda percpu=False: [times(1.0, 2.0, 3.0, 4.0), times(5.0, 6.0, 7.0, 8.0)])
    found = _collect(config={"system.cpu.time": ["idle", "user", "system", "irq"]})
    points = {(p.attributes["cpu.logical_number"], p.attributes["cpu.mode"]): p.value
              for p in found["system.cpu.time"][0].data.data_points}
    assert points[(0, "interrupt")] == 4.0 and points[(1, "interrupt")] == 8.0 and points[(1, "idle")] == 7.0
    assert len(points) == 8


def test_helper_config_drops_process_runtime_and_matches_every_name(monkeypatch):
    """SM16 ruling 3 and OTEL_PYTHON_SYSTEM_METRICS_EXCLUDED_METRICS on the key, upstream's name or the v1.45 name."""
    config = _system_metrics.helper_config(sm)
    assert not [k for k in config if k.startswith("process.runtime.")]
    assert "process.open_file_descriptor.count" in config and "cpython.gc.collections" in config
    assert config is not sm._DEFAULT_CONFIG and config["system.cpu.time"] is not sm._DEFAULT_CONFIG["system.cpu.time"]
    monkeypatch.setenv("OTEL_PYTHON_SYSTEM_METRICS_EXCLUDED_METRICS",
                       " process.unix.file_descriptor.count , system.network.dropped_packets,system.paging.*,"
                       "system.cpu.time")
    config = _system_metrics.helper_config(sm)
    for gone in ("process.open_file_descriptor.count", "system.network.dropped.packets", "system.swap.usage",
                 "system.swap.utilization", "system.cpu.time"):
        assert gone not in config, gone
    assert "system.cpu.utilization" in config and "system.network.packets" in config
    monkeypatch.setenv("OTEL_PYTHON_SYSTEM_METRICS_EXCLUDED_METRICS", "system.network.dropped.packets")
    assert "system.network.dropped.packets" not in _system_metrics.helper_config(sm)  # upstream's key form


def test_platform_without_connections(monkeypatch):
    """SV-D13: on macOS upstream has no connection metric (psutil issue 1219); the helper's config inherits that."""
    default = {k: v for k, v in sm._DEFAULT_CONFIG.items() if k != "system.network.connections"}
    monkeypatch.setattr(sm, "_DEFAULT_CONFIG", default)
    config = _system_metrics.helper_config(sm)
    assert "system.network.connections" not in config
    found = _collect(config=config)
    assert "system.network.connection.count" not in found and "system.cpu.time" in found


def test_module_without_default_config_warns(caplog):
    """SV-D13: no `_DEFAULT_CONFIG` -> upstream builds its own configuration, warned once."""
    class Bare:
        pass

    with caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
        assert _system_metrics.helper_config(Bare()) is None
        assert _system_metrics.helper_config(Bare()) is None
    assert sum("_DEFAULT_CONFIG" in r.getMessage() for r in caplog.records) == 1


def test_wrapper_passes_other_meter_calls_and_uncallable_callbacks():
    """SV-D13: the wrapper is the real meter for everything it does not rewrite."""
    reader = InMemoryMetricReader()
    provider = MeterProvider(metric_readers=[reader])
    try:
        meter = _system_metrics.RenamingMeterProvider(provider).get_meter("own", "1")
        meter.create_counter("own.counter").add(2)
        meter.create_observable_gauge("plain", callbacks=[lambda o: [Observation(1, {"state": "x"})]])
        assert _system_metrics._wrap_callback("own.metric", None) is None
        data = reader.get_metrics_data()
    finally:
        provider.shutdown()
    names = {m.name: m for rm in data.resource_metrics for s in rm.scope_metrics for m in s.metrics}
    assert names["plain"].data.data_points[0].attributes == {"state": "x"}  # no rule for this name
    assert names["own.counter"].data.data_points[0].value == 2


# ── through setup_telemetry() ──


def _scrape() -> str:
    from prometheus_client import generate_latest

    return generate_latest(_REGISTRY).decode()


def _setup(**kwargs):
    return setup_telemetry(TelemetryOptions(service_name="sm16", prometheus_metrics_port=0, **kwargs))


def test_setup_exports_v1_45_names_and_no_process_runtime():
    """SM16 end to end: the /metrics names the soak readers use (process_unix_file_descriptor_count, process_thread_count)."""
    # A connection of our own: upstream writes no connection point on a machine without sockets.
    with socket.socket() as listening:
        listening.bind(("127.0.0.1", 0))
        listening.listen()
        _setup()
        body = _scrape()
    assert "# TYPE system_paging_usage_bytes gauge" in body  # an UpDownCounter (r12.1): same name and type
    assert 'network_connection_state="listen"' in body and 'network_connection_state="NONE"' not in body
    for present in ("process_unix_file_descriptor_count", "process_thread_count", "system_paging_usage_bytes",
                    "system_network_packet_count_total", "system_disk_operation_time_seconds_total",
                    "system_network_connection_count", 'cpu_mode="idle"', 'cpu_logical_number="0"'):
        assert present in body, present
    for absent in ("process_open_file_descriptor_count", "process_runtime_cpython", "system_swap_usage_pages"):
        assert absent not in body, absent
    for label in ("state", "device", "direction", "family", "protocol", "cpu", "type"):
        assert not re.search(rf'[{{,]{label}="', body), label


@pytest.mark.parametrize("pattern", ["process.open_file_descriptor.count", "process.unix.file_descriptor.count",
                                     "process.open_file_*", "process.unix.*"])
def test_disabled_metrics_match_the_old_and_the_new_name(pattern):
    """SM16 ruling 1: OTEL_HELPER_DISABLED_METRICS on either name removes the metric; an app metric of the new name in its own scope stays."""
    _setup(disabled_metrics=[pattern])
    own = metrics.get_meter("my.app").create_observable_gauge(
        "process.unix.file_descriptor.count", callbacks=[lambda o: [Observation(7, {"mine": "1"})]])
    assert own is not None
    body = _scrape()
    lines = [line for line in body.splitlines() if line.startswith("process_unix_file_descriptor_count")]
    assert all('mine="1"' in line for line in lines), lines  # only the app's own series
    if pattern.startswith("process.open_file"):  # only the upstream name matched: the app's own metric stays
        assert lines, body
    assert "process_open_file_descriptor_count" not in body


def test_disabled_metrics_star_drops_every_system_metric():
    """SM16: a `*` pattern drops the renamed metrics too; nothing brings them back."""
    _setup(disabled_metrics=["system.*", "process.*"])
    body = _scrape()
    assert not re.search(r"^(system|process)_", body, re.M), body
    assert "cpython_gc_collections_total" in body


def test_application_instrumentor_before_setup_is_left_alone(caplog):
    """SV-D13: the app's instance is not built again (its config and labels survive), warned once."""
    reader = InMemoryMetricReader()
    private = MeterProvider(metric_readers=[reader])
    mine = SystemMetricsInstrumentor(config={"system.cpu.time": ["idle"]}, labels={"app": "mine"})
    mine.instrument(meter_provider=private)
    try:
        with caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
            _setup()
        assert mine._config == {"system.cpu.time": ["idle"]} and mine._labels == {"app": "mine"}
        assert any("SystemMetricsInstrumentor was instrumented before" in r.getMessage() for r in caplog.records)
        points = [(m.name, dict(p.attributes)) for rm in reader.get_metrics_data().resource_metrics
                  for s in rm.scope_metrics for m in s.metrics for p in m.data.data_points]
        assert points and all(name == "system.cpu.time" for name, _ in points)  # upstream's config
        assert all(a["app"] == "mine" and "state" in a and "cpu" in a for _, a in points)  # upstream's keys
    finally:
        shutdown_telemetry()
        mine.uninstrument()
        private.shutdown()


def test_setup_twice_and_after_shutdown():
    """SM16: a second setup changes nothing; after shutdown the helper instruments again with its wrapper."""
    _setup()
    instrumentor = SystemMetricsInstrumentor._instance
    config = instrumentor._config
    _setup()
    assert SystemMetricsInstrumentor._instance._config is config
    assert _scrape().count("# TYPE process_unix_file_descriptor_count gauge") == 1
    shutdown_telemetry()
    assert not instrumentor.is_instrumented_by_opentelemetry
    _setup()  # metrics stay off (the globals are set once), but the instrumentor is the helper's again
    assert instrumentor.is_instrumented_by_opentelemetry
    assert not [k for k in instrumentor._config if k.startswith("process.runtime.")]


def test_metrics_disabled_still_sets_up(monkeypatch):
    """SM16: metrics off -> no exporter, the instrumentor is harmless (proxy meter), no error."""
    monkeypatch.setenv("OTEL_METRICS_EXPORTER", "none")
    _setup()
    assert SystemMetricsInstrumentor._instance.is_instrumented_by_opentelemetry
    assert "process_" not in _scrape()


# ── httpx and requests client spans ──


@pytest.mark.parametrize("host,kept", [
    ("127.0.0.1", True), ("::1", True), ("[::1]", True), ("fe80::1%eth0", True), ("10.0.0.1", True),
    ("localhost", False), ("api.example", False), ("127.1", False), ("", False), (None, False), (3, False),
])
def test_ip_literal(host, kept):
    """SM16 ruling 4: only an IPv4 / IPv6 literal is a peer address."""
    assert _http_peer.is_ip_literal(host) is kept


def test_peer_attributes():
    """SM16 ruling 4: a host name removes network.peer.address and network.peer.port; server.address stays."""
    named = {"server.address": "api.example", "network.peer.address": "api.example", "network.peer.port": 8080}
    assert _http_peer.peer_attributes(named) == {"server.address": "api.example"}
    literal = {"network.peer.address": "10.0.0.1", "network.peer.port": 8080}
    assert _http_peer.peer_attributes(literal) is literal
    assert _http_peer.peer_attributes(None) is None
    assert _http_peer.peer_attributes({"server.address": "x"}) == {"server.address": "x"}


_CLIENT_SCRIPT = textwrap.dedent("""
    import json, sys
    from opentelemetry import trace
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from staffops_otel_helper import TelemetryOptions, setup_telemetry
    setup_telemetry(TelemetryOptions(service_name="sm16"))
    exporter = InMemorySpanExporter()
    trace.get_tracer_provider().add_span_processor(SimpleSpanProcessor(exporter))
    client = __import__(sys.argv[1])
    for url in ("http://localhost:1/x", "http://127.0.0.1:1/x", "http://[::1]:1/x"):
        try:
            client.get(url, timeout=2)
        except Exception:  # refused: the span keeps its start attributes
            pass
    # An application's own span keeps what it wrote: the rule is on the helper's instrumentation only.
    with trace.get_tracer("my.app").start_as_current_span("own", attributes={"network.peer.address": "db.local"}):
        pass
    print(json.dumps([[s.instrumentation_scope.name, dict(s.attributes)] for s in exporter.get_finished_spans()]))
""")


@pytest.mark.parametrize("library", ["httpx", "requests"])
def test_client_spans_write_peer_only_for_ip_literals(library):
    """SM16 ruling 4 on the real contrib instrumentations (both contrib ends), in a fresh process."""
    pytest.importorskip(library)
    env = {k: v for k, v in os.environ.items() if not k.startswith("OTEL_")}
    env["OTEL_HELPER_METRICS_PORT"] = "0"
    proc = subprocess.run([sys.executable, "-c", _CLIENT_SCRIPT, library], env=env, capture_output=True, text=True,
                          check=True, timeout=120)
    spans = json.loads(proc.stdout.strip().splitlines()[-1])
    scope = f"opentelemetry.instrumentation.{library}"
    by_host = {attrs.get("server.address"): attrs for sc, attrs in spans if sc == scope}
    assert set(by_host) == {"localhost", "127.0.0.1", "::1"}, spans
    assert "network.peer.address" not in by_host["localhost"] and "network.peer.port" not in by_host["localhost"]
    assert by_host["localhost"]["server.port"] == 1
    assert by_host["127.0.0.1"]["network.peer.address"] == "127.0.0.1"
    assert by_host["127.0.0.1"]["network.peer.port"] == 1
    assert by_host["::1"]["network.peer.address"] == "::1" and by_host["::1"]["network.peer.port"] == 1
    assert [attrs for sc, attrs in spans if sc == "my.app"] == [{"network.peer.address": "db.local"}]

def test_peer_tracer_filters_positional_attributes():
    """SM16 ruling 4: attributes passed by position are filtered too; other tracer calls pass through."""
    from opentelemetry.sdk.trace import TracerProvider

    provider = TracerProvider()
    tracer = _http_peer._PeerTracerProvider(provider).get_tracer("t")
    span = tracer.start_span("a", None, trace.SpanKind.CLIENT, {"network.peer.address": "h", "network.peer.port": 1})
    assert dict(span.attributes) == {}
    span.end()
    with tracer.start_as_current_span("b", None, trace.SpanKind.CLIENT, {"network.peer.address": "::1"}) as s:
        assert dict(s.attributes) == {"network.peer.address": "::1"}
    provider.shutdown()


def test_instrumentation_module_wires_both_wrappers():
    """SM16: configure_instrumentations passes the meter and tracer wrappers (the reversal is one branch each)."""
    instrumentation = importlib.import_module("staffops_otel_helper.instrumentation")
    assert instrumentation._http_peer is _http_peer and instrumentation._system_metrics is _system_metrics


def test_gc_generation_label_is_gone_and_cpython_gc_generation_stays():
    """SM16 r12.1: upstream's `generation` text label next to `cpython.gc.generation` is left out."""
    rw = _system_metrics.rewrite_attributes
    assert rw("cpython.gc.collections", {"cpython.gc.generation": 1, "generation": "1"}) == {"cpython.gc.generation": 1}
    assert rw("cpython.gc.collected_objects", {"generation": "2"}) == {"cpython.gc.generation": "2"}
    found = _collect()
    for name in ("cpython.gc.collections", "cpython.gc.collected_objects", "cpython.gc.uncollectable_objects"):
        points = found[name][0].data.data_points
        assert points and all(set(p.attributes) == {"cpython.gc.generation"} for p in points), name


def test_none_state_is_no_key():
    """SM16 r12.1: v1.45 connection states are TCP states; psutil's NONE writes no network.connection.state."""
    out = _system_metrics.rewrite_attributes("system.network.connections", {"protocol": "udp", "state": "NONE"})
    assert out == {"network.transport": "udp"}


def test_paging_usage_is_an_up_down_counter():
    """SM16 r12.1: system.paging.usage is created as the observable UpDownCounter v1.45 defines."""
    from opentelemetry.sdk.metrics.export import Sum

    metric, _ = _collect()["system.paging.usage"]
    assert isinstance(metric.data, Sum) and not metric.data.is_monotonic, type(metric.data)
    assert metric.unit == "By"


def test_uncallable_callback_is_warned_once(caplog):
    """SM16 r12.1: a generator object as callback passes unrewritten, warned once per metric."""
    def gen():
        yield [Observation(1, {"device": "sda"})]

    generator = gen()
    with caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
        assert _system_metrics._wrap_callback("system.disk.io", generator) is generator
        assert _system_metrics._wrap_callback("system.disk.io", generator) is generator
        assert _system_metrics._wrap_callback("system.disk.operations", generator) is generator
    messages = [r.getMessage() for r in caplog.records if "not a function" in r.getMessage()]
    assert len(messages) == 2 and "system.disk.io" in messages[0] and "system.disk.operations" in messages[1]
