"""democommon: environment parsing, the scenario cycle and the ADR-014 failure pattern."""

from __future__ import annotations

import json
import logging
from collections import Counter

import pytest
import staffops_otel_helper
from opentelemetry.trace import StatusCode

import democommon as dc


@pytest.mark.parametrize("value, expected", [
    ("deployment.environment.name=dev,otel_libs.run=20261116t1812", "20261116t1812"),
    ("otel_libs.run=a%2Cb , x=y", "a,b"),
    (" otel_libs.run = r1 ", "r1"),
    ("otel_libs.run=", "local"),
    ("deployment.environment.name=dev", "local"),
    ("", "local"),
    ("broken,otel_libs.run=r2", "r2"),
])
def test_run_id(value, expected):
    assert dc.run_id({"OTEL_RESOURCE_ATTRIBUTES": value}) == expected


def test_run_id_unset():
    assert dc.run_id({}) == "local"


def test_read_secret_file_strips_one_newline(tmp_path):
    f = tmp_path / "pw"
    f.write_text("s3cr3t\n")
    assert dc.read_secret_file(str(f), "DEMO_X_FILE") == "s3cr3t"


def test_read_secret_file_errors_name_the_variable_not_the_content(tmp_path):
    with pytest.raises(RuntimeError, match="DEMO_X_FILE is not set"):
        dc.read_secret_file(None, "DEMO_X_FILE")
    with pytest.raises(RuntimeError, match="DEMO_X_FILE: FileNotFoundError"):
        dc.read_secret_file(str(tmp_path / "missing"), "DEMO_X_FILE")
    empty = tmp_path / "empty"
    empty.write_text("\n")
    with pytest.raises(RuntimeError, match="is empty"):
        dc.read_secret_file(str(empty), "DEMO_X_FILE")


@pytest.mark.parametrize("addr, expected", [
    ("demo-redis:6379", ("demo-redis", 6379)),
    ("demo-redis", ("demo-redis", 1)),
    ("[::1]:7000", ("::1", 7000)),
    ("[::1]", ("::1", 1)),
    ("::1", ("::1", 1)),
    # DE18: a port that is not 1-65535 digits gives the default port (as Go and .NET).
    ("demo-redis:0", ("demo-redis", 1)),
    ("demo-redis:65536", ("demo-redis", 1)),
    ("demo-redis:x", ("demo-redis", 1)),
    ("[::1]:99999", ("::1", 1)),
])
def test_split_host_port(addr, expected):
    assert dc.split_host_port(addr, 1) == expected


def test_split_host_port_rejects_empty_host():
    with pytest.raises(ValueError):
        dc.split_host_port(":80", 1)


# Parity table of the seconds rule (DE-D7 amendment 2026-12-01); Go, Node.js
# and .NET test the same inputs. None = the default; warn = one warning.
ENV_SECONDS_CASES = [
    ("", None, False), ("   ", None, False),
    ("5", 5.0, False), (" 0.5 ", 0.5, False), ("10800", 10800.0, False), ("21600", 21600.0, False),
    (".25", 0.25, False), ("3.", 3.0, False), ("1e3", 1000.0, False), ("0.001", 0.001, False),
    ("2147483", 2147483.0, False),
    ("2147484", 2147483.0, True), ("1e999", 2147483.0, True),
    ("0", None, True), ("0.0009", None, True), ("1e-10", None, True), ("-1", None, True), ("+5", None, True),
    ("NaN", None, True), ("inf", None, True), ("Infinity", None, True), ("0x10", None, True),
    ("1_000", None, True), ("5s", None, True), ("x", None, True), ("1e", None, True),
    # Trimming: ASCII whitespace only (DE-D7 amendment 2026-12-01).
    ("\t5\n", 5.0, False), ("\v5\f\r", 5.0, False),
    ("\x855", None, True), ("\x1c5", None, True), ("\xa05", None, True), ("\ufeff5", None, True),
    ("\u20035", None, True),
]


@pytest.mark.parametrize("raw, want, warn", ENV_SECONDS_CASES)
def test_env_seconds_parity_table(raw, want, warn, caplog, monkeypatch):
    monkeypatch.setattr(dc, "_warned", set())
    with caplog.at_level(logging.WARNING, logger="demo.config"):
        got = dc.env_seconds("DEMO_S", 7.0, {"DEMO_S": raw})
    assert got == (7.0 if want is None else want)
    assert len(caplog.records) == (1 if warn else 0)


@pytest.mark.parametrize("raw, want, warn", [
    ("", 8080, False), ("1", 1, False), (" 9000 ", 9000, False), ("65535", 65535, False),
    ("0", 8080, True), ("65536", 8080, True), ("-1", 8080, True), ("+80", 8080, True),
    ("80.0", 8080, True), ("http", 8080, True), ("99999999999999999999", 8080, True),
])
def test_env_port_parity_table(raw, want, warn, caplog, monkeypatch):
    monkeypatch.setattr(dc, "_warned", set())
    with caplog.at_level(logging.WARNING, logger="demo.config"):
        assert dc.env_port("DEMO_P", 8080, {"DEMO_P": raw}) == want
    assert len(caplog.records) == (1 if warn else 0)


def test_env_numbers_read_the_process_environment(monkeypatch):
    monkeypatch.setenv("DEMO_S", "10800")
    monkeypatch.delenv("DEMO_P", raising=False)
    assert dc.env_seconds("DEMO_S", 5.0) == 10800.0
    assert dc.env_port("DEMO_P", 8080) == 8080


def test_env_numbers_warn_once_per_variable_without_the_value(caplog, monkeypatch):
    monkeypatch.setattr(dc, "_warned", set())
    with caplog.at_level(logging.WARNING, logger="demo.config"):
        assert dc.env_seconds("DEMO_POLL_SECONDS", 2.0, {"DEMO_POLL_SECONDS": "two"}) == 2.0
        assert dc.env_seconds("DEMO_POLL_SECONDS", 2.0, {"DEMO_POLL_SECONDS": "-1"}) == 2.0
        assert dc.env_port("DEMO_HTTP_PORT", 8080, {"DEMO_HTTP_PORT": "0"}) == 8080
        assert dc.env_seconds("DEMO_INTERVAL_SECONDS", 5.0, {"DEMO_INTERVAL_SECONDS": "9e9"}) == 2147483.0
    msgs = [r.getMessage() for r in caplog.records]
    assert msgs == ["invalid value for DEMO_POLL_SECONDS, using the default 2",
                    "invalid value for DEMO_HTTP_PORT, using the default 8080",
                    "DEMO_INTERVAL_SECONDS is above the maximum of 2147483 s, using 2147483"]
    assert not any("two" in m or "9e9" in m for m in msgs)


def test_cycle_matches_de_d7():
    # seq starts at 1 (r3.5); positions 1..10: ok at 1,2,4,5,7,8,10; business_error 3; db_error 6; unhandled 9.
    scenarios = [dc.order_for(i).scenario for i in range(1, 11)]
    assert scenarios == ["ok", "ok", "business_error", "ok", "ok", "db_error", "ok", "ok", "unhandled", "ok"]
    counts = Counter(dc.order_for(i).scenario for i in range(1, 181))  # one 15-minute window
    assert counts == {"ok": 126, "business_error": 18, "db_error": 18, "unhandled": 18}


def test_orders_ids_amounts_and_customers():
    first = dc.order_for(1)
    assert first.to_json() == {"order_id": "ok-1", "customer": "cust-a", "amount": 11.0, "scenario": "ok"}
    assert [dc.order_for(i).customer for i in (1, 2, 3, 4)] == ["cust-a", "cust-b", "cust-c", "cust-a"]
    rejected = dc.order_for(3)
    assert rejected.order_id == "ord-3" and rejected.amount == 5000.0 > dc.AMOUNT_LIMIT
    db = dc.order_for(506)
    assert db.scenario == "db_error" and db.order_id == "ord-6" and db.amount == 10.0 + 506 % 90
    assert dc.order_for(1001).order_id == "ok-1"  # seq mod 500 (DE-D7 r3.4)
    others = [dc.order_for(i) for i in range(1, 500) if dc.order_for(i).scenario != "business_error"]
    assert all(10 <= o.amount < 100 for o in others)  # 10 + seq mod 90
    # No id the worker sends is a run token (DR12): tokens are built where the error is raised.
    assert not any(dc.order_for(i).order_id.startswith(("rej-", "dup-", "unh-")) for i in range(1, 1000))


@pytest.mark.parametrize("exc", [dc.OrderRejectedError("amount over limit rej-r1"),
                                 dc.OrderExistsError("order dup-r1 exists"),
                                 dc.DemoUnhandledError("boom unh-r1")])
def test_traced_uses_the_pinned_literals(otel, exc):
    """The demo's wiring of the A45 API (D15): the helper reads __otel_error_type__."""
    literal = type(exc).__name__
    assert dc.error_type(exc) == literal
    with pytest.raises(type(exc)):
        with staffops_otel_helper.traced("demo.order.process", tracer=otel.tracer):
            raise exc
    (s,) = otel.finished("demo.order.process")
    assert s.status.status_code is StatusCode.ERROR
    assert s.status.description is None
    assert s.attributes["error.type"] == literal
    assert not s.events
    assert not any("-r1" in str(v) for v in s.attributes.values())
    (rec,) = otel.records()
    assert rec.body == str(exc)
    assert rec.severity_number.value >= 17
    assert rec.trace_id == s.context.trace_id and rec.span_id == s.context.span_id
    assert rec.attributes["exception.type"] == literal
    assert rec.attributes["exception.message"] == str(exc)
    assert "Traceback" in rec.attributes["exception.stacktrace"]


@pytest.mark.parametrize("exc", [RuntimeError("x"), TimeoutError(), KeyError("k"),
                                 dc.OrderRejectedError("m"), dc.OrderExistsError("m"),
                                 dc.DemoUnhandledError("m"), json.JSONDecodeError("m", "d", 0)])
def test_error_type_equals_the_helper(exc):
    """The metric value (dc.error_type) is the helper's span value for the same exception."""
    from staffops_otel_helper import _failure

    assert dc.error_type(exc) == _failure.error_type(exc)


def test_error_type_mirrors_the_helper_default():
    assert dc.error_type(RuntimeError("x")) == "RuntimeError"

    class Local(Exception):
        __otel_error_type__ = ""

    assert dc.error_type(Local()) == f"{__name__}.test_error_type_mirrors_the_helper_default.<locals>.Local"
    assert dc.error_type(dc.OrderRejectedError("x")) == "OrderRejectedError"
    assert dc.error_type(TimeoutError()) == "TimeoutError"


_BOTH = {"messaging.system.name": "redis", "messaging.system": "redis"}
_NAME_ONLY = {"messaging.system.name": "redis"}


@pytest.mark.parametrize("opt_in,want", [
    (None, _BOTH), ("", _BOTH), ("http,database", _BOTH), ("messaging/dup", _BOTH),
    ("messaging,messaging/dup", _BOTH), ("messaging", _NAME_ONLY), (" MESSAGING \t", _NAME_ONLY),
    ("http, Messaging ,rpc", _NAME_ONLY), ("messagingx", _BOTH), ("messaging/old", _BOTH),
    ("messaging,,", _NAME_ONLY), (",messaging", _NAME_ONLY), ("messaging,messaging", _NAME_ONLY),
])
def test_messaging_system_follows_the_opt_in(opt_in, want):
    """SV-D4: the old key stays unless the variable holds messaging without messaging/dup."""
    environ = {} if opt_in is None else {"OTEL_SEMCONV_STABILITY_OPT_IN": opt_in}
    assert dc.messaging_system("redis", environ) == want


def test_messaging_system_reads_the_process_environment_once(monkeypatch):
    dc._process_messaging_legacy_kept.cache_clear()
    monkeypatch.setenv("OTEL_SEMCONV_STABILITY_OPT_IN", "messaging")
    assert dc.messaging_system("redis") == _NAME_ONLY
    monkeypatch.delenv("OTEL_SEMCONV_STABILITY_OPT_IN")
    assert dc.messaging_system("redis") == _NAME_ONLY  # read once per process (SV-D3)
    dc._process_messaging_legacy_kept.cache_clear()
    assert dc.messaging_system("redis") == _BOTH
    dc._process_messaging_legacy_kept.cache_clear()  # leave no cached answer for other tests
