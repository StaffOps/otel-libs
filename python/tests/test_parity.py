"""Parity fixture runner (ADR-008, specs/config-contract-v0.3/design.md D2).

Each case in ``parity/cases.json`` is one test id. Status ``pass`` must pass;
``xfail:<task>`` must fail on a behavior mismatch (strict: an unexpected pass
fails the suite, so the task that fixes the behavior flips the status);
``skip:<reason>`` is skipped. Fixture or adapter errors (unknown kind, expect
key outside the snapshot schema, unsupported code key, driver crash) fail hard
whatever the status. A key ``python@sdk>=X.Y`` overrides ``python`` when the
installed ``opentelemetry-sdk`` is at least X.Y (highest matching key wins).

Every case runs in its own interpreter (``parity_driver.py``): OTel globals are
set-once per process. Only the selected ids run (``-k`` works); non-export
cases run concurrently, then export cases one at a time (they share the fake
receiver's request log). Format and run instructions: ``parity/README.md``.
"""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import version
from pathlib import Path

import pytest

_HERE = Path(__file__).resolve().parent
_DRIVER = _HERE / "parity_driver.py"
_CASES_PATH = Path(os.environ.get("PARITY_CASES") or _HERE.parents[1] / "parity" / "cases.json")
_CHILD_TIMEOUT_S = 120  # export cases may wait up to 75 s for a long-timeout export

# Snapshot schema per kind (mirrors go/parity_match_test.go).
_COMMON_EXPECT = {"error", "warning", "warning_count", "log", "diagnostics", "helper_log", "console"}
_CASE_KEYS = {"id", "kind", "requirement", "note", "env", "code", "input", "expect", "status"}
_REQUIRED_KEYS = {"id", "kind", "env", "code", "expect", "status"}  # same set as go/parity_match_test.go
_OVERRIDE_RE = re.compile(r"^python@sdk>=[\d.]+$")
_SCHEMA = {
    "resolve": {"resource", "metric_exporters", "metric_export_interval_ms", "log_level", "prometheus_metrics_port",
                "prometheus_metrics_host", "http_opt_in_metrics", "exemplar_filter"},
    "export": {"received"},
    "sampler": {"sampled", "attributes"},
    "propagation": {"headers", "traceparent", "tracestate"},
    "http_server": {"server_spans", "server_continues_inbound", "response_statuses", "requests_counted", "handler_child_spans", "scrape",
                    "server_span_error_type", "server_span_attrs", "resource_schema_url"},
    "grpc_server": {"server_spans", "rpcs_counted", "call_ok", "server_span_status", "server_span_name", "client_span_name",
                    "server_span_error_type", "client_span_error_type", "server_span_attrs", "client_span_attrs"},
    "logging": set(),
    "metrics_scrape": {"scrape", "scrape_status"},
    "metrics_listener": {"listener_statuses"},
    "fork": {"instance_ids", "instance_ids_distinct"},
    # scope_filter: design SF-D8 of specs/scope-filter (SFT3, 2026-12-10).
    "scope_filter": {"span_names", "child_parent", "injected_parent", "metric_names"},
    # mongo_command: design MG-D8 of specs/mongodb-instrumentation (MT3, 2026-12-10).
    "mongo_command": {"span_names", "spans", "app_span_attribute_keys", "records", "record_count", "metric",
                      "operation_names"},
    # kafka_message / amqp_message: design MQ-D21 of specs/messaging-instrumentation (MX4, 2026-12-12).
    "kafka_message": {"span_names", "spans", "records", "record_count", "metrics", "message_headers",
                      "handler_baggage", "dump"},
    "amqp_message": {"span_names", "spans", "records", "record_count", "metrics", "message_headers",
                     "handler_baggage", "dump"},
}
# Input keys of both messaging kinds; each kind adds its own below (MQ-D21).
_MQ_INPUT = {"scenario", "parent", "process_parent", "link_only", "extra_links", "template", "error_type",
             "handler_error", "stored_context", "preset_traceparent", "sentinels"}
_INPUT_SCHEMA = {
    "sampler": {"scenario"},
    "propagation": {"traceparent", "tracestate"},
    "http_server": {"requests", "traceparent", "child_span", "allow_server_error", "response_status"},
    "grpc_server": {"method"},
    "metrics_listener": {"requests", "connect_host"},
    "logging": {"attributes", "in_span"},
    "scope_filter": {"scope", "obtain", "parent", "explicit_context", "subscribe", "library_meter"},
    "mongo_command": {"scenario", "failpoint", "client_timeout_ms", "retry_reads", "metric_target", "parent"},
    "kafka_message": _MQ_INPUT | {"duplicate_traceparent", "message_key", "key_option", "oversize", "no_ack", "tombstone"},
    "amqp_message": _MQ_INPUT | {"queue", "exchange", "settlement", "requeue", "missing_queue"},
}
# scope_filter value sets (SF-D8). An expectation outside them, or an unsorted list, could never match the
# sorted snapshot and would satisfy an xfail silently, so it is a fixture error (same rules in the four runners).
_SF_SPAN_NAMES = ("parity-child", "parity-library", "parity-parent")
_SF_CHILD_PARENT = ("library", "parent", "remote", "root", "other", "not_recorded")
_SF_INJECTED = ("library", "parent", "remote", "root", "other")
_SF_INPUT_ENUMS = {"obtain": ("before_setup", "after_setup"), "parent": ("local", "remote", "none")}
# mongo_command value sets (MG-D8, parity/README.md). Same rules in the four runners: a shape no snapshot can
# have would fail every run and so satisfy an xfail silently, so it is a fixture error.
_MG_SCENARIOS = ("find", "find_one", "find_one_cancelled", "cursor_batches", "insert_many_ordered_duplicate",
                 "insert_many_unordered_duplicate", "bulk_write_mixed_ordered_duplicate",
                 "bulk_write_unordered_duplicate_update", "insert_many_two_batches", "bulk_names_and_size",
                 "client_bulk_write", "client_bulk_write_errors", "change_stream_resume", "count_names",
                 "cleanup_commands", "sensitive_command", "operation_name_table")
_MG_SPAN_FIELDS = {"name", "kind", "scope", "status", "status_description", "server_address", "status_code_consistent",
                   "attributes", "event_names", "events", "links", "parent", "duration_s"}
_MG_EVENT_FIELDS = {"name", "attributes"}
_MG_RECORD_FIELDS = {"scope", "severity", "body", "attributes", "context"}
_MG_METRIC_FIELDS = {"scope", "unit", "count", "series"}
_MG_SERIES_FIELDS = {"attributes", "count", "exemplar", "server_address"}
_MG_ENUMS = {"status": ("UNSET", "ERROR", "OK"), "kind": ("CLIENT", "INTERNAL", "SERVER", "PRODUCER", "CONSUMER"),
             "server_address": ("configured", "other", "absent")}
_MG_REFS = {"parent": ("app", "root", "other"), "links": ("app", "other"), "context": ("app", "other", "none"),
            "exemplar": ("app", "other", "none")}  # plus "span:<index>"
_MG_INDEX_RE = re.compile(r"0|[1-9][0-9]*")  # used with fullmatch (no trailing-newline match)
_MG_SPAN_REF_RE = re.compile(r"span:(0|[1-9][0-9]*)")
# failCommand data keys the fixture may set (appName is the driver's): integers, flags, the rest any JSON.
_MG_FP_INTS = {"errorCode", "blockTimeMS"}
_MG_FP_FLAGS = {"closeConnection", "blockConnection", "failInternalCommands"}
_MG_FP_KEYS = {"failCommands", "errorLabels", "writeConcernError", "errorExtraInfo"} | _MG_FP_INTS | _MG_FP_FLAGS
# kafka_message / amqp_message value sets (MQ-D21, parity/README.md). Same rules in the four runners, for the reason
# of the mongo_command ones.
_MQ_SCENARIOS = {
    "kafka_message": ("send_then_process", "send_fire_and_forget", "outbox_relay", "handler_failure",
                      "broker_failure"),
    "amqp_message": ("send_then_process", "outbox_relay", "handler_failure", "broker_failure", "nack", "queue_depth",
                     "closed_channel", "returned_message"),
}
_MQ_INPUT_ENUMS = {"parent": ("app", "none"), "process_parent": ("none", "consumer"),
                   "handler_error": ("exception", "cancelled"),
                   "stored_context": ("valid", "missing_traceparent", "malformed_traceparent"),
                   "queue": ("named", "anonymous", "temporary"), "exchange": ("named", "default"),
                   "settlement": ("nack", "reject")}
_MQ_INPUT_BOOLS = ("link_only", "preset_traceparent", "sentinels", "duplicate_traceparent", "key_option", "oversize",
                   "requeue", "missing_queue", "no_ack", "tombstone")
_MQ_INPUT_STRINGS = ("template", "error_type", "message_key")  # non-empty
# Keys that mean something only in some scenarios; anywhere else they would be ignored, so they are fixture errors.
_MQ_SCENARIO_KEYS = {"error_type": ("handler_failure",), "handler_error": ("handler_failure",),
                     "stored_context": ("outbox_relay",), "duplicate_traceparent": ("send_then_process",),
                     "oversize": ("send_fire_and_forget",), "missing_queue": ("queue_depth",),
                     "no_ack": ("send_fire_and_forget",), "tombstone": ("send_then_process",),
                     "settlement": ("nack", "handler_failure")}
_MQ_SPAN_FIELDS = {"name", "kind", "scope", "schema_url", "status", "status_description", "server_address",
                   "attributes", "event_names", "links", "parent"}
_MQ_RECORD_FIELDS = {"severity", "body", "attributes", "context"}
_MQ_METRIC_FIELDS = {"scope", "schema_url", "unit", "count", "series"}
_MQ_SERIES_FIELDS = {"attributes", "count", "value", "exemplar", "server_address"}
_MQ_METRICS = ("messaging.client.operation.duration", "messaging.client.sent.messages",
               "messaging.client.consumed.messages", "messaging.process.duration")
_MQ_METRIC_NAMES = {"kafka_message": _MQ_METRICS, "amqp_message": _MQ_METRICS + ("otelhelper.rabbitmq.queue.messages",)}
_MQ_REFS = {"parent": ("app", "consumer", "stored", "root", "other"), "links": ("app", "consumer", "stored", "other"),
            "context": ("app", "consumer", "other", "none"),
            "exemplar": ("app", "consumer", "other", "none")}  # plus "span:<index>"; links also "extra:<index>"
_MQ_EXTRA_REF_RE = re.compile(r"extra:(0|[1-9][0-9]*)")
_SIGNALS = {"traces", "metrics", "logs"}
_RECORD_FIELDS = {"proto", "tls", "port", "path", "raw_path", "encoding", "headers", "timeout_ms", "absent"}
_MATCHER_KEYS = {"prefix", "regex", "absent", "not_contains", "all", "lte", "gte"}
# Accepted python differences (parity/README.md): no task flips them, so they may ship. Every other skip names a task.
_RECORDED_SKIPS = {"skip:no-upstream-rpc-metrics", "skip:no-upstream-python-case-preserving-names",
                   "skip:no-upstream-python-prom-scope-labels",
                   "skip:case-sensitive-languages",  # scope-filter SF-D8: the .NET-only case (SFT3, 2026-12-10)
                   "skip:mongo-helper-span-scope"}  # MG-D8: the .NET-only span-scope case (MT3, 2026-12-10)
_TASK_SKIP_RE = re.compile(r"^skip:[A-Z]+[0-9]+[a-z]?(-[A-Za-z0-9._-]+)?$")  # a task of any spec: skip:A19-no-api, skip:SM4
_STATUS_RE = re.compile(r"^(pass|xfail:[A-Za-z0-9.-]+|skip:[A-Za-z0-9._-]+)$")


def _load_cases() -> list[dict]:
    with open(_CASES_PATH, encoding="utf-8") as fh:
        return json.load(fh)["cases"]


def _version_tuple(text: str) -> tuple[int, ...]:
    return tuple(int(p) for p in re.findall(r"\d+", text)[:3])


def _python_status(case: dict) -> str:
    """``python``, overridden by the highest ``python@sdk>=X.Y`` key that matches."""
    sdk = _version_tuple(version("opentelemetry-sdk"))
    best: tuple[tuple[int, ...], str] | None = None
    for key, value in case["status"].items():
        m = re.fullmatch(r"python@sdk>=([\d.]+)", key)
        if m and sdk >= _version_tuple(m.group(1)) and (best is None or _version_tuple(m.group(1)) > best[0]):
            best = (_version_tuple(m.group(1)), value)
    return best[1] if best else case["status"]["python"]


def _check_matchers(path: str, v) -> list[str]:
    """Objects that contain a matcher op may contain only matcher ops."""
    errs = []
    if isinstance(v, dict):
        if any(k in _MATCHER_KEYS for k in v):
            errs += [f"{path}: {k!r} is not a matcher op" for k in v if k not in _MATCHER_KEYS]
            if "all" in v:
                if not isinstance(v["all"], list):
                    errs.append(f"{path}.all must be a list")
                else:
                    for i, sub in enumerate(v["all"]):
                        errs += _check_matchers(f"{path}.all[{i}]", sub)
            errs += [f"{path}.{op} must be a number" for op in ("lte", "gte")
                     if op in v and (isinstance(v[op], bool) or not isinstance(v[op], (int, float)))]
            return errs
        for k, x in v.items():
            errs += _check_matchers(f"{path}.{k}", x)
    elif isinstance(v, list):
        for i, x in enumerate(v):
            errs += _check_matchers(f"{path}[{i}]", x)
    return errs


def _sorted_strings(v, allowed=None) -> bool:
    """A list of strings in strictly ascending order, each in ``allowed`` (None: any string)."""
    return (isinstance(v, list) and all(isinstance(x, str) for x in v)
            and all(a < b for a, b in zip(v, v[1:])) and (allowed is None or all(x in allowed for x in v)))


def _validate_scope_filter(case: dict, inp: dict, expect: dict) -> list[str]:
    """The scope_filter input and expect values, and the code key disabled_tracers in any kind."""
    errs = []
    code = case.get("code") if isinstance(case.get("code"), dict) else {}
    if "disabled_tracers" in code and not (isinstance(code["disabled_tracers"], list)
                                            and all(isinstance(x, str) for x in code["disabled_tracers"])):
        errs.append("code.disabled_tracers must be a list of strings")
    if case.get("kind") != "scope_filter":
        return errs
    for key, val in inp.items():
        if key == "scope" and not (isinstance(val, str) and val):
            errs.append("input.scope must be a non-empty string")
        elif key in _SF_INPUT_ENUMS and val not in _SF_INPUT_ENUMS[key]:
            errs.append(f"input.{key} must be one of {list(_SF_INPUT_ENUMS[key])}")
        elif key in ("explicit_context", "subscribe", "library_meter") and not isinstance(val, bool):
            errs.append(f"input.{key} must be a boolean")
    if "span_names" in expect and not _sorted_strings(expect["span_names"], _SF_SPAN_NAMES):
        errs.append(f"expect.span_names must be a sorted list of {list(_SF_SPAN_NAMES)}")
    if "metric_names" in expect:
        if not (_sorted_strings(expect["metric_names"]) and expect["metric_names"]):
            errs.append("expect.metric_names must be a non-empty sorted list of strings")
        if inp.get("library_meter") is not True:
            errs.append("expect.metric_names needs input.library_meter true")
    for key, allowed in (("child_parent", _SF_CHILD_PARENT), ("injected_parent", _SF_INJECTED)):
        if key in expect and not (isinstance(expect[key], str) and expect[key] in allowed):
            errs.append(f"expect.{key} must be one of {list(allowed)}")
    return errs


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _mg_leaf(path: str, v) -> list[str]:
    """A leaf field: a JSON scalar or a matcher object (a plain object would be matched key by key and never hold)."""
    if isinstance(v, list) or (isinstance(v, dict) and not (v and _MATCHER_KEYS >= v.keys())):
        return [f"{path} must be a value or a matcher object"]
    return []


def _mg_attrs(path: str, v) -> list[str]:
    if not (isinstance(v, dict) and v and not _MATCHER_KEYS & v.keys()):
        return [f"{path} must map attribute names to values or matchers"]
    return []


def _mg_ref(path: str, v, field: str) -> list[str]:
    if isinstance(v, str) and (v in _MG_REFS[field] or _MG_SPAN_REF_RE.fullmatch(v)):
        return []
    return [f"{path} must be one of {list(_MG_REFS[field])} or span:<index>"]


def _mg_object(path: str, v, fields: set, check) -> list[str]:
    """An object of known fields (not a matcher); check(field, value, path) validates each field."""
    if not isinstance(v, dict) or not v or _MATCHER_KEYS & v.keys():
        return [f"{path} must be an object of {sorted(fields)}"]
    errs = [f"{path}.{k} is not a field ({sorted(fields)})" for k in v if k not in fields]
    for k, x in v.items():
        if k in fields:
            errs += check(k, x, f"{path}.{k}")
    return errs


def _mg_indexed(path: str, v, fields: set, check) -> list[str]:
    """A non-empty object keyed by decimal indexes ("0", "1", ...), each an object of known fields."""
    if not (isinstance(v, dict) and v and all(isinstance(k, str) and _MG_INDEX_RE.fullmatch(k) for k in v)):
        return [f"{path} must be a non-empty object keyed by decimal indexes"]
    return [e for k, x in v.items() for e in _mg_object(f"{path}.{k}", x, fields, check)]


def _mg_field(k: str, x, path: str) -> list[str]:
    """One field of a span, event, record, metric or series."""
    if k in _MG_ENUMS:
        return [] if x in _MG_ENUMS[k] else [f"{path} must be one of {list(_MG_ENUMS[k])}"]
    if k in ("parent", "context", "exemplar"):
        return _mg_ref(path, x, k)
    if k == "links":
        if not isinstance(x, list):
            return [f"{path} must be a list"]
        return [e for i, r in enumerate(x) for e in _mg_ref(f"{path}[{i}]", r, "links")]
    if k == "attributes":
        return _mg_attrs(path, x)
    if k == "event_names":
        return [] if isinstance(x, list) and all(isinstance(n, str) for n in x) else [f"{path} must be a list of strings"]
    if k == "status_code_consistent":
        return [] if isinstance(x, bool) else [f"{path} must be a boolean"]
    if k == "events":
        return _mg_indexed(path, x, _MG_EVENT_FIELDS, _mg_field)
    if k == "series":
        return _mg_indexed(path, x, _MG_SERIES_FIELDS, _mg_field)
    return _mg_leaf(path, x)


def _validate_mongo(case: dict, inp: dict, expect: dict) -> list[str]:
    """The mongo_command input and expect values (design MG-D8; the same rules in the four runners)."""
    if case.get("kind") != "mongo_command":
        return []
    errs = []
    if inp.get("scenario") not in _MG_SCENARIOS:
        errs.append(f"input.scenario must be one of {list(_MG_SCENARIOS)}")
    if "failpoint" in inp:
        fp = inp["failpoint"]
        mode = fp.get("mode") if isinstance(fp, dict) else None
        data = fp.get("data") if isinstance(fp, dict) else None
        if not (isinstance(fp, dict) and set(fp) == {"mode", "data"}):
            errs.append("input.failpoint must be an object with exactly mode and data")
        if not (mode == "alwaysOn" or (isinstance(mode, dict) and set(mode) == {"times"}
                                       and _is_int(mode["times"]) and mode["times"] >= 1)):
            errs.append('input.failpoint.mode must be "alwaysOn" or {"times": <positive integer>}')
        commands = data.get("failCommands") if isinstance(data, dict) else None
        if not (isinstance(commands, list) and commands and all(isinstance(x, str) and x for x in commands)):
            errs.append("input.failpoint.data must be an object with a non-empty failCommands list of strings")
        if isinstance(data, dict) and "appName" in data:
            errs.append("input.failpoint.data.appName is set by the driver (the case's client), not by the fixture")
        elif isinstance(data, dict):
            errs += [f"input.failpoint.data.{k} is not a failCommand key" for k in sorted(data) if k not in _MG_FP_KEYS]
            errs += [f"input.failpoint.data.{k} must be an integer >= 0" for k in sorted(_MG_FP_INTS & data.keys())
                     if not (_is_int(data[k]) and data[k] >= 0)]
            errs += [f"input.failpoint.data.{k} must be a boolean" for k in sorted(_MG_FP_FLAGS & data.keys())
                     if not isinstance(data[k], bool)]
    if "client_timeout_ms" in inp and not (_is_int(inp["client_timeout_ms"]) and inp["client_timeout_ms"] >= 1):
        errs.append("input.client_timeout_ms must be a positive integer")
    for key in ("retry_reads", "metric_target"):
        if key in inp and not isinstance(inp[key], bool):
            errs.append(f"input.{key} must be a boolean")
    if "parent" in inp and inp["parent"] not in ("app", "none"):
        errs.append('input.parent must be "app" or "none"')
    if "span_names" in expect and not (isinstance(expect["span_names"], list)
                                       and all(isinstance(x, str) for x in expect["span_names"])):
        errs.append("expect.span_names must be a list of strings")
    if "app_span_attribute_keys" in expect and not _sorted_strings(expect["app_span_attribute_keys"]):
        errs.append("expect.app_span_attribute_keys must be a sorted list of strings")
    if "record_count" in expect and not (_is_int(expect["record_count"]) and expect["record_count"] >= 0):
        errs.append("expect.record_count must be a non-negative integer")
    if "operation_names" in expect:
        names = expect["operation_names"]
        if not (isinstance(names, dict) and names and not _MATCHER_KEYS & names.keys()
                and all(isinstance(x, str) for x in names.values())):
            errs.append("expect.operation_names must be a non-empty object of strings")
        if inp.get("scenario") != "operation_name_table":
            errs.append("expect.operation_names needs input.scenario operation_name_table")
    if "spans" in expect:
        errs += _mg_indexed("expect.spans", expect["spans"], _MG_SPAN_FIELDS, _mg_field)
    if "records" in expect:
        errs += _mg_indexed("expect.records", expect["records"], _MG_RECORD_FIELDS, _mg_field)
    if "metric" in expect:
        errs += _mg_object("expect.metric", expect["metric"], _MG_METRIC_FIELDS, _mg_field)
    return errs


def _mq_ref(path: str, v, field: str) -> list[str]:
    if isinstance(v, str) and (v in _MQ_REFS[field] or _MG_SPAN_REF_RE.fullmatch(v)
                               or (field == "links" and _MQ_EXTRA_REF_RE.fullmatch(v))):
        return []
    extra = ", extra:<index>" if field == "links" else ""
    return [f"{path} must be one of {list(_MQ_REFS[field])}, span:<index>{extra}"]


def _mq_field(k: str, x, path: str) -> list[str]:
    """One field of a messaging span, record, metric or series."""
    if k in _MG_ENUMS:
        return [] if x in _MG_ENUMS[k] else [f"{path} must be one of {list(_MG_ENUMS[k])}"]
    if k in ("parent", "context", "exemplar"):
        return _mq_ref(path, x, k)
    if k == "links":
        if not isinstance(x, list):
            return [f"{path} must be a list"]
        return [e for i, r in enumerate(x) for e in _mq_ref(f"{path}[{i}]", r, "links")]
    if k == "attributes":
        return _mg_attrs(path, x)
    if k == "event_names":
        return [] if isinstance(x, list) and all(isinstance(n, str) for n in x) else [f"{path} must be a list of strings"]
    if k == "series":
        return _mg_indexed(path, x, _MQ_SERIES_FIELDS, _mq_field)
    return _mg_leaf(path, x)


def _validate_messaging(case: dict, inp: dict, expect: dict) -> list[str]:
    """The kafka_message / amqp_message input and expect values (design MQ-D21; the same rules in the four runners)."""
    kind = case.get("kind")
    if kind not in _MQ_SCENARIOS:
        return []
    errs = []
    scenario = inp.get("scenario")
    if scenario not in _MQ_SCENARIOS[kind]:
        errs.append(f"input.scenario must be one of {list(_MQ_SCENARIOS[kind])}")
    for key in sorted(inp):
        val = inp[key]
        if key in _MQ_INPUT_ENUMS and val not in _MQ_INPUT_ENUMS[key]:
            errs.append(f"input.{key} must be one of {list(_MQ_INPUT_ENUMS[key])}")
        elif key in _MQ_INPUT_BOOLS and not isinstance(val, bool):
            errs.append(f"input.{key} must be a boolean")
        elif key in _MQ_INPUT_STRINGS and not (isinstance(val, str) and val):
            errs.append(f"input.{key} must be a non-empty string")
        elif key == "extra_links" and not (_is_int(val) and val >= 0):
            errs.append("input.extra_links must be a non-negative integer")
        if key in _MQ_SCENARIO_KEYS and scenario not in _MQ_SCENARIO_KEYS[key]:
            errs.append(f"input.{key} needs input.scenario in {list(_MQ_SCENARIO_KEYS[key])}")
    if "requeue" in inp and "settlement" not in inp:
        errs.append("input.requeue needs input.settlement")
    if "span_names" in expect and not (isinstance(expect["span_names"], list)
                                       and all(isinstance(x, str) for x in expect["span_names"])):
        errs.append("expect.span_names must be a list of strings")
    if "record_count" in expect and not (_is_int(expect["record_count"]) and expect["record_count"] >= 0):
        errs.append("expect.record_count must be a non-negative integer")
    if "spans" in expect:
        errs += _mg_indexed("expect.spans", expect["spans"], _MQ_SPAN_FIELDS, _mq_field)
    if "records" in expect:
        errs += _mg_indexed("expect.records", expect["records"], _MQ_RECORD_FIELDS, _mq_field)
    if "metrics" in expect:
        metrics = expect["metrics"]
        if not (isinstance(metrics, dict) and metrics and set(metrics) <= set(_MQ_METRIC_NAMES[kind])):
            errs.append(f"expect.metrics must be a non-empty object keyed by {list(_MQ_METRIC_NAMES[kind])}")
        else:
            for name, m in metrics.items():
                errs += _mg_object(f"expect.metrics.{name}", m, _MQ_METRIC_FIELDS, _mq_field)
    if "message_headers" in expect:
        names = expect["message_headers"]
        # Sorted, repeats kept: a header sent twice is listed twice.
        if not (isinstance(names, list) and all(isinstance(x, str) for x in names) and names == sorted(names)):
            errs.append("expect.message_headers must be a sorted list of strings (repeats kept)")
    if "handler_baggage" in expect:
        errs += _mg_leaf("expect.handler_baggage", expect["handler_baggage"])
    if "dump" in expect:
        dump = expect["dump"]
        if not (isinstance(dump, dict) and dump and _MATCHER_KEYS >= dump.keys()):
            errs.append("expect.dump must be a matcher object")
    return errs


def validate_case(case: dict) -> list[str]:
    """Fixture-format errors (not behavior mismatches); type-checks every asserted shape."""
    errs = [f"missing key {k!r}" for k in sorted(_REQUIRED_KEYS - case.keys())]
    errs += [f"unknown top-level key {k!r}" for k in sorted(case.keys() - _CASE_KEYS)]
    kind = case.get("kind")
    if kind not in _SCHEMA:
        return errs + [f"unknown kind {kind!r}"]
    expect = case.get("expect")
    if not isinstance(expect, dict):
        return errs + ["expect must be an object"]
    for key in expect:
        if key not in _SCHEMA[kind] | _COMMON_EXPECT:
            errs.append(f"expect key {key!r} is not in the {kind} snapshot schema")
    inp = case.get("input") or {}
    for key, val in inp.items():
        if key not in _INPUT_SCHEMA.get(kind, set()):
            errs.append(f"input key {key!r} is not valid for kind {kind}")
        elif key == "requests" and not (isinstance(val, list) and all(isinstance(x, str) for x in val)):
            errs.append("input.requests must be a list of strings")
        elif key in ("method", "scenario", "traceparent", "tracestate") and not isinstance(val, str):
            errs.append(f"input.{key} must be a string")
        elif key in ("child_span", "allow_server_error", "in_span") and not isinstance(val, bool):
            errs.append(f"input.{key} must be a boolean")
        elif key == "response_status" and not (isinstance(val, int) and not isinstance(val, bool) and 200 <= val <= 599):
            errs.append("input.response_status must be an integer literal from 200 to 599")
        elif key == "connect_host" and val not in ("127.0.0.1", "localhost"):
            errs.append('input.connect_host must be "127.0.0.1" or "localhost"')
        elif key == "attributes" and not (isinstance(val, dict) and all(isinstance(x, str) for x in val.values())):
            errs.append("input.attributes must be an object of strings")
    if kind == "metrics_listener":
        reqs = inp.get("requests")
        if not (isinstance(reqs, list) and reqs and all(isinstance(r, str) and re.fullmatch(r"[A-Z]+ /\S*", r) for r in reqs)):
            errs.append('metrics_listener needs a non-empty input.requests of "METHOD /path" strings')
    wc = expect.get("warning_count")
    if wc is not None and not (isinstance(wc, dict) and all(isinstance(n, (int, float)) and not isinstance(n, bool)
                                                         for n in wc.values())):
        errs.append("warning_count must map substrings to numbers")
    w = expect.get("warning")
    if w is not None and not (isinstance(w, str) or (isinstance(w, list) and all(isinstance(x, str) for x in w))):
        errs.append("warning must be a string or list of strings")
    rec = expect.get("received")
    if rec is not None:
        if not isinstance(rec, dict):
            errs.append("expect.received must be an object")
        else:
            for sig, want in rec.items():
                if sig not in _SIGNALS:
                    errs.append(f"received signal {sig!r} unknown")
                if not isinstance(want, dict):
                    errs.append(f"received.{sig} must be an object")
                    continue
                errs += [f"received.{sig} field {f!r} unknown" for f in want if f not in _RECORD_FIELDS]
    for key in ("server_span_attrs", "client_span_attrs"):
        attrs = expect.get(key)
        # Not a matcher on the whole object: the runners disagree on its text form.
        if key in expect and not (isinstance(attrs, dict) and attrs and not _MATCHER_KEYS & attrs.keys()):
            errs.append(f"{key} must map attribute names to values or matchers")
    errs += _validate_scope_filter(case, inp, expect)
    errs += _validate_mongo(case, inp if isinstance(inp, dict) else {}, expect)
    errs += _validate_messaging(case, inp if isinstance(inp, dict) else {}, expect)
    errs += _check_matchers("expect", expect)
    status = case.get("status") if isinstance(case.get("status"), dict) else {}
    for lang in ("go", "python", "dotnet", "nodejs"):
        if not _STATUS_RE.match(str(status.get(lang, ""))):
            errs.append(f"status.{lang} invalid")
    for key, val in status.items():
        if key not in ("go", "python", "dotnet", "nodejs") and not (_OVERRIDE_RE.match(key) and _STATUS_RE.match(str(val))):
            errs.append(f"status override {key!r}: {val!r} invalid")

    def walk(v):
        if isinstance(v, dict):
            for k, x in v.items():
                if k == "regex" and isinstance(x, str):
                    try:
                        re.compile(x)
                    except re.error as exc:
                        errs.append(f"regex {x!r} does not compile: {exc}")
                else:
                    walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)

    walk(expect)
    return errs


# ── receiver / environment ────────────────────────────────────────────────

def _receiver() -> dict | None:
    host = os.environ.get("FAKEOTLP_HOST")
    if not host:
        return None
    return {"{receiver_ipv6}": os.environ.get("FAKEOTLP_HOST_IPV6", ""),
            "{receiver_tls}": os.environ.get("FAKEOTLP_HOST_TLS", ""),
            "{receiver_ca}": os.environ.get("FAKEOTLP_CA", ""),
            "{receiver}": host}


class _NeedsReceiver(Exception):
    """A placeholder the environment can't fill; the message names the variable."""


_PLACEHOLDER_ENV = {"{receiver_ipv6}": "FAKEOTLP_HOST_IPV6", "{receiver_tls}": "FAKEOTLP_HOST_TLS"}


def _expand(value, recv):
    if isinstance(value, str):
        if "{receiver" not in value:
            return value
        if recv is None:
            raise _NeedsReceiver("FAKEOTLP_HOST")
        for placeholder, var in _PLACEHOLDER_ENV.items():
            if placeholder in value and not recv[placeholder]:
                raise _NeedsReceiver(var)
        for placeholder, real in recv.items():  # specific placeholders before "{receiver}"
            value = value.replace(placeholder, real)
        return value
    if isinstance(value, list):
        return [_expand(v, recv) for v in value]
    if isinstance(value, dict):
        return {k: _expand(v, recv) for k, v in value.items()}
    return value


def _dest_ips(recv) -> str:
    """Receiver addresses; records sent to other local addresses are ignored."""
    ips = set()
    for key in ("{receiver}", "{receiver_tls}", "{receiver_ipv6}"):
        host = recv[key].strip("[]")
        if host:
            ips |= {info[4][0] for info in socket.getaddrinfo(host, None)}
    return ",".join(sorted(ips))


def _child_env(case: dict, recv) -> dict:
    env = {k: v for k, v in os.environ.items()
           if not (k.startswith("OTEL_") or k in ("SERVICE_NAME", "ENVIRONMENT"))}
    env["OTEL_HELPER_METRICS_PORT"] = "0"  # never bind :9464 in tests; cases may override
    env.update(_expand(case.get("env") or {}, recv))
    if case["kind"] == "export":
        if recv is None:
            raise _NeedsReceiver("FAKEOTLP_HOST")
        env["FAKEOTLP_DEST_IPS"] = _dest_ips(recv)
    return env


# ── execution ─────────────────────────────────────────────────────────────

# MQ-D21 broker gates, per kind: the variable with the broker's address, and the variable (set in CI) that makes a
# missing address a failure instead of a skip.
_BROKER_GATES = {
    "kafka_message": ("PARITY_KAFKA_BOOTSTRAP", "PARITY_REQUIRE_KAFKA"),
    "amqp_message": ("PARITY_RABBITMQ_URI", "PARITY_REQUIRE_RABBITMQ"),
}

def _run_case(case: dict) -> dict:
    if case["kind"] == "mongo_command" and not os.environ.get("PARITY_MONGO_URI"):
        return {"_needs_mongo": "PARITY_MONGO_URI"}  # MG-D8 gate; the URI reaches the driver through the env
    if case["kind"] in _BROKER_GATES and not os.environ.get(_BROKER_GATES[case["kind"]][0]):
        return {"_needs_broker": case["kind"]}  # MQ-D21 gate; the address reaches the driver through the env
    recv = _receiver()
    try:
        env = _child_env(case, recv)
        prepared = dict(case, code=_expand(case.get("code") or {}, recv))
    except _NeedsReceiver as exc:
        return {"_needs": str(exc)}
    cov_data = os.environ.get("PARITY_COVERAGE_DATA")
    if cov_data:
        env["PARITY_COVERAGE_DATA"] = cov_data
    with tempfile.TemporaryDirectory() as tmp:
        case_file, out_file = Path(tmp, "case.json"), Path(tmp, "out.json")
        case_file.write_text(json.dumps(prepared), encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, str(_DRIVER), str(case_file), str(out_file)],
            env=env, capture_output=True, text=True, timeout=_CHILD_TIMEOUT_S, check=False,
        )
        if not out_file.exists():
            return {"_crash": f"driver crashed (rc={proc.returncode}):\n{proc.stderr[-3000:]}"}
        snap = json.loads(out_file.read_text(encoding="utf-8"))
    console = proc.stdout + proc.stderr
    snap["console"] = console
    snap["log"] = "\n".join(filter(None, [snap.get("diagnostics", ""), console]))
    return snap


def _safe(case: dict) -> tuple[str, dict]:
    try:
        return case["id"], _run_case(case)
    except Exception as exc:  # noqa: BLE001 - reported as a hard failure by the test
        return case["id"], {"_crash": f"{type(exc).__name__}: {exc}"}


@pytest.fixture(scope="session")
def parity_results(request) -> dict[str, dict]:
    """Run the selected cases: non-export in parallel, then export one at a time."""
    selected = [item.callspec.params["case"] for item in request.session.items
                if getattr(item, "originalname", "") == "test_parity" and hasattr(item, "callspec")]
    todo = [c for c in selected if not _python_status(c).startswith("skip:") and not validate_case(c)]
    # One at a time: export cases share the receiver's request log; mongo_command cases share the server's single
    # failCommand failpoint (MG-D8); the messaging cases share the broker's fixed topics and queues (MQ-D21).
    serial = ("export", "mongo_command", "kafka_message", "amqp_message")
    results: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=min(8, (os.cpu_count() or 2) * 2)) as pool:
        for cid, res in pool.map(_safe, [c for c in todo if c["kind"] not in serial]):
            results[cid] = res
    for case in (c for c in todo if c["kind"] in serial):  # after the pool drained
        cid, res = _safe(case)
        results[cid] = res
    return results


# ── matching (mirrors go/parity_match_test.go) ────────────────────────────

def _norm(v):
    if isinstance(v, bool):
        return ("bool", v)  # True == 1 in Python; the fixture keeps booleans and numbers apart
    if v is None or isinstance(v, str):
        return v
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, list):
        return [_norm(x) for x in v]
    if isinstance(v, dict):
        return {k: _norm(x) for k, x in v.items()}
    return v


def _match_value(path: str, want, got, has: bool) -> list[str]:
    if not isinstance(want, dict):
        if not has:
            return [f"{path}: want {want!r}, got <absent>"]
        return [] if _norm(want) == _norm(got) else [f"{path}: want {want!r}, got {got!r}"]
    if not any(k in _MATCHER_KEYS for k in want):
        gd = got if isinstance(got, dict) else {}
        return [m for k in sorted(want) for m in _match_value(f"{path}.{k}", want[k], gd.get(k), k in gd)]
    out = []
    # Text matchers apply to strings only: a present value of another type is a mismatch, never stringified (parity/README.md).
    text = got if isinstance(got, str) else ""
    for op in sorted(want):
        arg = want[op]
        if op in ("prefix", "regex", "not_contains") and has and not isinstance(got, str):
            out.append(f"{path}: {op} applies to strings, got {got!r}")
        elif op == "absent":
            if arg is True and has:
                out.append(f"{path}: want absent, got {got!r}")
            if arg is False and not has:
                out.append(f"{path}: want present")
        elif op == "prefix" and (not has or not text.startswith(arg)):
            out.append(f"{path}: want prefix {arg!r}, got {got!r}")
        elif op == "regex":
            try:
                if not has or not re.search(arg, text):
                    out.append(f"{path}: want /{arg}/, got {text[:300]!r}")
            except re.error as exc:
                out.append(f"{path}: bad regex {arg!r}: {exc}")
        elif op == "not_contains" and has and arg in text:
            out.append(f"{path}: must not contain {arg!r}")
        elif op in ("lte", "gte"):
            num = isinstance(got, (int, float)) and not isinstance(got, bool)
            if not has or not num or (op == "lte" and got > arg) or (op == "gte" and got < arg):
                out.append(f"{path}: want {op} {arg}, got {got!r}")
        elif op == "all":
            for sub in arg:
                out += _match_value(path, sub, got, has)
    return out


def _match_received(want: dict, received) -> list[str]:
    received = received or {}
    out = []
    for sig in sorted(want):
        w = want[sig]
        recs = received.get(sig) or []
        if w.get("absent") is True:
            if recs:
                out.append(f"received.{sig}: want none, got {recs}")
            continue
        if not recs:
            out.append(f"received.{sig}: nothing received (all: {received})")
            continue
        for i, rec in enumerate(recs):
            for field in sorted(w):
                out += _match_value(f"received.{sig}[{i}].{field}", w[field], rec.get(field), field in rec)
    return out


def match_expect(expect: dict, snap: dict) -> list[str]:
    out = []
    if "error" not in expect and "error" in snap:
        out.append(f"unexpected error: {snap['error']}")
    for key in sorted(expect):
        want = expect[key]
        if key == "error":
            if isinstance(want, str):
                if "error" not in snap or want not in str(snap["error"]):
                    out.append(f"error: want substring {want!r}, got {snap.get('error')!r}")
            else:
                out += _match_value("error", want, snap.get("error"), "error" in snap)
        elif key == "warning":
            log = snap.get("log", "")
            for s in [want] if isinstance(want, str) else want:
                if s not in log:
                    out.append(f"warning: no diagnostic contains {s!r} (log: {log[:300]!r})")
        elif key == "warning_count":
            lines = (snap.get("diagnostics") or "").split("\n")
            for sub, n in sorted(want.items()):
                got = sum(1 for line in lines if sub in line)
                if got != n:
                    out.append(f"warning_count[{sub!r}]: want {n}, got {got}")
        elif key == "received":
            out += _match_received(want, snap.get("received"))
        else:
            out += _match_value(key, want, snap.get(key), key in snap)
    return out


# ── tests ─────────────────────────────────────────────────────────────────

_CASES = _load_cases()


def _param(case: dict):
    status = _python_status(case)
    marks = []
    if status.startswith("skip:"):
        marks.append(pytest.mark.skip(reason=status))
    elif status.startswith("xfail:"):
        # raises=AssertionError: only a behavior mismatch satisfies the xfail;
        # fixture/adapter errors use pytest.fail and still fail the build.
        marks.append(pytest.mark.xfail(strict=True, raises=AssertionError, reason=status))
    return pytest.param(case, id=case["id"], marks=marks)


@pytest.mark.parametrize("case", [_param(c) for c in _CASES])
def test_parity(case: dict, parity_results: dict) -> None:
    errs = validate_case(case)
    if errs:
        pytest.fail("fixture error (fails regardless of status): " + "; ".join(errs))
    snap = parity_results[case["id"]]
    if "_crash" in snap:
        pytest.fail(snap["_crash"])
    if "_needs" in snap:
        if os.environ.get("PARITY_REQUIRE_FAKEOTLP"):
            pytest.fail(f"PARITY_REQUIRE_FAKEOTLP is set but {snap['_needs']} is not: export cases must run")
        pytest.skip(f"case needs the fake OTLP receiver ({snap['_needs']} unset; see testing/README.md)")
    if "_needs_mongo" in snap:
        if os.environ.get("PARITY_REQUIRE_MONGO"):
            pytest.fail(f"PARITY_REQUIRE_MONGO is set but {snap['_needs_mongo']} is not: mongo_command cases must run")
        pytest.skip(f"case needs a MongoDB replica set ({snap['_needs_mongo']} unset; see parity/README.md)")
    if "_needs_broker" in snap:
        address, require = _BROKER_GATES[snap["_needs_broker"]]
        if os.environ.get(require):
            pytest.fail(f"{require} is set but {address} is not: {snap['_needs_broker']} cases must run")
        pytest.skip(f"case needs a broker ({address} unset; see parity/README.md)")
    if "adapter_error" in snap:
        pytest.fail(f"adapter error (fails regardless of status): {snap['adapter_error']}")
    mismatches = match_expect(case["expect"], snap)
    assert not mismatches, "\n  ".join([f"parity case {case['id']} failed:"] + mismatches)


def _own_statuses(cases: list[dict]) -> list[tuple[str, str]]:
    """(where, status) of every python status, ``python@sdk>=`` overrides included."""
    return [(f"{c['id']}: {k}={v}", v) for c in cases for k, v in c["status"].items()
            if k == "python" or k.startswith("python@")]


def _unrecorded_skip(status: str) -> bool:
    return status.startswith("skip:") and status not in _RECORDED_SKIPS


def _pending_at_release(cases: list[dict]) -> list[str]:
    """Python statuses that must not ship: every xfail and every skip that is not a recorded difference.
    The other languages' gates check their own statuses."""
    return [where for where, s in _own_statuses(cases) if s.startswith("xfail:") or _unrecorded_skip(s)]


def test_every_skip_names_a_task_or_a_recorded_difference() -> None:
    assert not [where for where, s in _own_statuses(_CASES) if _unrecorded_skip(s) and not _TASK_SKIP_RE.match(s)]


@pytest.mark.skipif(not os.environ.get("PARITY_RELEASE"), reason="set PARITY_RELEASE=1 for the release gate")
def test_no_task_skips_at_release() -> None:
    """A release build fails while any python status is an xfail or a skip that is not a recorded difference (SM1)."""
    pending = _pending_at_release(_CASES)
    assert not pending


def test_fixture_is_well_formed() -> None:
    ids = [c["id"] for c in _CASES]
    assert len(ids) == len(set(ids)), "duplicate case ids"
    problems = {c["id"]: validate_case(c) for c in _CASES}
    assert not {k: v for k, v in problems.items() if v}


class TestHarness:
    """The matcher and schema are test infrastructure; pin their semantics."""

    def test_response_status_is_an_integer_literal_200_to_599(self):
        # D16 parity cases (2026-11-18): the same rule in the Go, Node.js and .NET runners.
        for literal, valid in {"200": True, "404": True, "500": True, "599": True, "199": False, "600": False,
                               "500.0": False, "5e2": False, '"500"': False, "true": False}.items():
            case = json.loads('{"id": "x", "kind": "http_server", "env": {}, "code": {}, "expect": {}, '
                              '"status": {"go": "pass", "python": "pass", "dotnet": "pass", "nodejs": "pass"}, '
                              '"input": {"requests": ["/"], "response_status": ' + literal + '}}')
            assert (validate_case(case) == []) is valid, literal

    @pytest.mark.parametrize(("status", "pending"), [
        ("xfail:A51", True), ("xfail:SM4", True), ("xfail:MT5", True), ("xfail:MX5", True), ("xfail:SFT5", True),
        ("xfail:phase-c", True), ("skip:A19-no-api", True), ("skip:SM4", True), ("skip:MT5-driver", True),
        ("skip:MX5-broker", True), ("skip:SFT5-no-api", True), ("skip:phase-b", True),
        ("skip:no-rpc-status-yet", True), ("skip:pending-SM4", True),
        ("pass", False), ("skip:no-upstream-rpc-metrics", False), ("skip:case-sensitive-languages", False),
        ("skip:mongo-helper-span-scope", False), ("xfail:MT9c", True),
    ])
    def test_release_gate_statuses(self, status, pending):
        # SM1: what the release gate rejects; task prefixes of later specs need no change here.
        assert bool(_pending_at_release([{"id": "x", "status": {"python": status}}])) is pending
        assert bool(_pending_at_release([{"id": "x", "status": {"python": "pass", "python@sdk>=1.43": status}}])) is pending
        assert not _pending_at_release([{"id": "x", "status": {"python": "pass", "go": status, "nodejs": status}}])

    @pytest.mark.parametrize(("status", "task"), [
        ("skip:A19-no-api", True), ("skip:SM4", True), ("skip:MT9c-driver", True), ("skip:SFT5-no-api", True),
        ("skip:no-rpc-status-yet", False), ("skip:pending-SM4", False), ("skip:phase-b", False),
    ])
    def test_task_skip_form(self, status, task):
        assert bool(_TASK_SKIP_RE.match(status)) is task

    def test_span_attrs_schema(self):
        base = {"id": "x", "env": {}, "code": {}, "status": dict.fromkeys(("go", "python", "dotnet", "nodejs"), "pass")}
        attrs = {"rpc.status_code": "OK", "rpc.system": {"absent": True}}
        for kind, key, value, valid in (
            ("grpc_server", "server_span_attrs", attrs, True),
            ("grpc_server", "client_span_attrs", attrs, True),
            ("http_server", "server_span_attrs", attrs, True),
            ("http_server", "resource_schema_url", "https://example.com/1", True),
            ("http_server", "client_span_attrs", attrs, False),
            ("grpc_server", "resource_schema_url", "https://example.com/1", False),
            ("resolve", "server_span_attrs", attrs, False),
            ("grpc_server", "server_span_attrs", "OK", False),
            ("grpc_server", "server_span_attrs", None, False),
            ("grpc_server", "server_span_attrs", {}, False),
            ("http_server", "server_span_attrs", {"not_contains": "x"}, False),
        ):
            assert (validate_case({**base, "kind": kind, "expect": {key: value}}) == []) is valid, (kind, key, value)

    def test_mongo_command_schema(self):
        """MT3, design MG-D8: malformed mongo_command input or expect values are fixture errors, never an xfail."""
        base = {"id": "x", "kind": "mongo_command", "env": {}, "code": {},
                "status": dict.fromkeys(("go", "python", "dotnet", "nodejs"), "pass")}
        good_input = {"scenario": "find_one", "retry_reads": False, "metric_target": True, "parent": "none",
                      "client_timeout_ms": 300,
                      "failpoint": {"mode": {"times": 1}, "data": {"failCommands": ["find"], "errorCode": 6}}}
        good_expect = {
            "span_names": ["find items"], "app_span_attribute_keys": [], "record_count": 1,
            "spans": {"0": {"name": "find items", "kind": "CLIENT", "scope": {"prefix": "StaffOps."},
                            "status": "ERROR", "status_description": "", "server_address": "configured",
                            "status_code_consistent": True, "attributes": {"error.type": {"absent": True}},
                            "event_names": ["otelhelper.db.attempt_failed"],
                            "events": {"0": {"name": "otelhelper.db.attempt_failed", "attributes": {"error.type": "6"}}},
                            "links": ["span:0", "app"], "parent": "app", "duration_s": {"gte": 0.2}}},
            "records": {"0": {"scope": "s", "severity": "ERROR", "body": "", "context": "none",
                              "attributes": {"exception.message": ""}}},
            "metric": {"scope": "s", "unit": "s", "count": 1,
                       "series": {"0": {"count": 1, "exemplar": "span:0", "server_address": "absent",
                                        "attributes": {"db.namespace": {"absent": True}}}}},
        }
        assert validate_case({**base, "input": good_input, "expect": good_expect}) == []
        assert validate_case({**base, "input": {"scenario": "find", "failpoint": {"mode": "alwaysOn", "data": {
            "failCommands": ["find"]}}}, "expect": {}}) == []
        assert validate_case({**base, "input": {"scenario": "find", "failpoint": {"mode": {"times": 2}, "data": {
            "failCommands": ["find"], "closeConnection": False, "errorCode": 0, "blockConnection": True, "blockTimeMS": 0,
            "errorLabels": ["RetryableWriteError"], "writeConcernError": {"code": 91}, "errorExtraInfo": {},
            "failInternalCommands": False}}}, "expect": {}}) == []
        assert validate_case({**base, "input": {"scenario": "operation_name_table"},
                              "expect": {"operation_names": {"find": "find"}}}) == []
        for inp, expect in (
            ({}, {}),
            ({"scenario": "fnd"}, {}),
            ({"scenario": 1}, {}),
            ({"scenario": "find", "failpoint": {"mode": {"times": 0}, "data": {"failCommands": ["find"]}}}, {}),
            ({"scenario": "find", "failpoint": {"mode": {"times": 1}, "data": {"failCommands": []}}}, {}),
            ({"scenario": "find", "failpoint": {"mode": "off", "data": {"failCommands": ["find"]}}}, {}),
            ({"scenario": "find", "failpoint": {"mode": {"times": 1}}}, {}),
            ({"scenario": "find", "failpoint": {"mode": {"times": 1}, "data": {"failCommands": ["find"],
                                                                               "appName": "a"}}}, {}),
            ({"scenario": "find", "failpoint": {"mode": {"times": 1}, "data": {"failCommands": ["find"],
                                                                               "errorCod": 2}}}, {}),
            ({"scenario": "find", "failpoint": {"mode": {"times": 1}, "data": {"failCommands": ["find"],
                                                                               "errorCode": -1}}}, {}),
            ({"scenario": "find", "failpoint": {"mode": {"times": 1}, "data": {"failCommands": ["find"],
                                                                               "closeConnection": 1}}}, {}),
            ({"scenario": "find", "client_timeout_ms": 0}, {}),
            ({"scenario": "find", "client_timeout_ms": 1.5}, {}),
            ({"scenario": "find", "retry_reads": "false"}, {}),
            ({"scenario": "find", "parent": "local"}, {}),
            ({"scenario": "find", "scope": "x"}, {}),
            ({"scenario": "find"}, {"span_names": "find items"}),
            ({"scenario": "find"}, {"app_span_attribute_keys": ["b", "a"]}),
            ({"scenario": "find"}, {"record_count": -1}),
            ({"scenario": "find"}, {"record_count": True}),
            ({"scenario": "find"}, {"operation_names": {"find": "find"}}),
            ({"scenario": "operation_name_table"}, {"operation_names": {"find": 1}}),
            ({"scenario": "find"}, {"spans": [{"name": "x"}]}),
            ({"scenario": "find"}, {"spans": {}}),
            ({"scenario": "find"}, {"spans": {"first": {"name": "x"}}}),
            ({"scenario": "find"}, {"spans": {"01": {"name": "x"}}}),
            ({"scenario": "find"}, {"spans": {"0": {"nmae": "x"}}}),
            ({"scenario": "find"}, {"spans": {"0": {"status": "Error"}}}),
            ({"scenario": "find"}, {"spans": {"0": {"kind": "client"}}}),
            ({"scenario": "find"}, {"spans": {"0": {"server_address": "configured_address"}}}),
            ({"scenario": "find"}, {"spans": {"0": {"parent": "span:x"}}}),
            ({"scenario": "find"}, {"spans": {"0": {"parent": "none"}}}),
            ({"scenario": "find"}, {"spans": {"0": {"links": "span:0"}}}),
            ({"scenario": "find"}, {"spans": {"0": {"links": ["root"]}}}),
            ({"scenario": "find"}, {"spans": {"0": {"attributes": {}}}}),
            ({"scenario": "find"}, {"spans": {"0": {"attributes": {"absent": True}}}}),
            ({"scenario": "find"}, {"spans": {"0": {"name": {"value": "x"}}}}),
            ({"scenario": "find"}, {"spans": {"0": {"status_code_consistent": "true"}}}),
            ({"scenario": "find"}, {"spans": {"0": {"event_names": [1]}}}),
            ({"scenario": "find"}, {"spans": {"0": {"events": {"0": {"time": 1}}}}}),
            ({"scenario": "find"}, {"records": {"0": {"context": "parent"}}}),
            ({"scenario": "find"}, {"records": {"0": {"trace_id": "x"}}}),
            ({"scenario": "find"}, {"metric": {"points": 1}}),
            ({"scenario": "find"}, {"metric": {"absent": True}}),
            ({"scenario": "find"}, {"metric": {"series": {"0": {"exemplar": "root"}}}}),
            ({"scenario": "find"}, {"metric": {"series": {"0": {"attributes": []}}}}),
            ({"scenario": "find"}, {"sampled": True}),
        ):
            assert validate_case({**base, "input": inp, "expect": expect}), (inp, expect)

    def test_messaging_schema(self):
        """MX4, design MQ-D21: malformed kafka_message / amqp_message values are fixture errors, never an xfail.
        The same rows as the Go, Node.js and .NET schema tests."""
        status = dict.fromkeys(("go", "python", "dotnet", "nodejs"), "pass")

        def check(kind: str, inp: dict, expect: dict) -> list[str]:
            return validate_case({"id": "x", "kind": kind, "env": {}, "code": {}, "input": inp, "expect": expect,
                                  "status": status})

        good = [
            ("kafka_message",
             {"scenario": "handler_failure", "parent": "none", "process_parent": "consumer", "link_only": True,
              "extra_links": 0, "template": "t", "error_type": "e", "handler_error": "cancelled",
              "preset_traceparent": False, "sentinels": True, "message_key": "k", "key_option": True},
             {"span_names": ["send t"], "record_count": 0,
              "message_headers": ["baggage", "traceparent", "traceparent"], "handler_baggage": {"absent": True},
              "dump": {"not_contains": "secret"},
              "spans": {"0": {"name": "send t", "kind": "PRODUCER", "scope": "s", "schema_url": "u", "status": "ERROR",
                              "status_description": "", "server_address": "configured",
                              "attributes": {"error.type": "x"}, "event_names": [],
                              "links": ["span:0", "extra:1", "consumer", "stored"], "parent": "stored"}},
              "records": {"0": {"severity": "ERROR", "body": "b", "context": "span:1",
                                "attributes": {"error.type": "x"}}},
              "metrics": {"messaging.process.duration": {
                  "scope": "s", "schema_url": "u", "unit": "s", "count": 1,
                  "series": {"0": {"count": 1, "value": {"gte": 0}, "exemplar": "none", "server_address": "absent",
                                   "attributes": {"error.type": "x"}}}}}}),
            ("amqp_message",
             {"scenario": "nack", "settlement": "reject", "requeue": True, "queue": "temporary", "exchange": "default"},
             {"metrics": {"otelhelper.rabbitmq.queue.messages": {"series": {"0": {"value": 3}}}}}),
            ("amqp_message", {"scenario": "queue_depth", "missing_queue": False}, {}),
            ("kafka_message", {"scenario": "outbox_relay", "stored_context": "missing_traceparent"}, {}),
            ("kafka_message", {"scenario": "send_fire_and_forget", "oversize": True}, {}),
            ("kafka_message", {"scenario": "send_then_process", "duplicate_traceparent": True}, {}),
            ("kafka_message", {"scenario": "send_fire_and_forget", "no_ack": True}, {}),
            ("kafka_message", {"scenario": "send_then_process", "tombstone": True}, {}),
            ("amqp_message", {"scenario": "closed_channel"}, {}),
            ("amqp_message", {"scenario": "returned_message"}, {}),
        ]
        for kind, inp, expect in good:
            assert check(kind, inp, expect) == [], (kind, inp, expect)
        stp = {"scenario": "send_then_process"}
        bad = [
            ("kafka_message", {}, {}),
            ("kafka_message", {"scenario": "nack"}, {}),
            ("amqp_message", {"scenario": "send_fire_and_forget"}, {}),
            ("kafka_message", {**stp, "queue": "named"}, {}),
            ("amqp_message", {**stp, "key_option": True}, {}),
            ("kafka_message", {**stp, "parent": "local"}, {}),
            ("kafka_message", {**stp, "link_only": "true"}, {}),
            ("kafka_message", {**stp, "extra_links": -1}, {}),
            ("kafka_message", {**stp, "extra_links": 1.0}, {}),
            ("kafka_message", {**stp, "template": ""}, {}),
            ("kafka_message", {**stp, "error_type": "e"}, {}),
            ("kafka_message", {"scenario": "handler_failure", "handler_error": "timeout"}, {}),
            ("kafka_message", {**stp, "stored_context": "valid"}, {}),
            ("amqp_message", {"scenario": "handler_failure", "requeue": True}, {}),
            ("amqp_message", {**stp, "settlement": "nack"}, {}),
            ("kafka_message", stp, {"metric": {"count": 1}}),
            ("kafka_message", stp, {"spans": {"0": {"links": ["extra:x"]}}}),
            ("kafka_message", stp, {"spans": {"0": {"parent": "extra:0"}}}),
            ("kafka_message", stp, {"spans": {"0": {"duration_s": 1}}}),
            ("kafka_message", stp, {"records": {"0": {"scope": "s"}}}),
            ("kafka_message", stp, {"records": {"0": {"context": "stored"}}}),
            ("kafka_message", stp, {"metrics": {}}),
            ("kafka_message", stp, {"metrics": {"otelhelper.rabbitmq.queue.messages": {"count": 1}}}),
            ("kafka_message", stp, {"metrics": {"messaging.process.duration": {"points": 1}}}),
            ("kafka_message", stp, {"metrics": {"messaging.process.duration": {"series": {"0": {"exemplar": "root"}}}}}),
            ("kafka_message", stp, {"message_headers": ["traceparent", "baggage"]}),
            ("kafka_message", stp, {"message_headers": "traceparent"}),
            ("kafka_message", stp, {"handler_baggage": {"value": "1"}}),
            ("kafka_message", stp, {"dump": "x"}),
            ("kafka_message", stp, {"dump": {"text": "x"}}),
            ("kafka_message", stp, {"record_count": -1}),
            ("kafka_message", stp, {"span_names": "send"}),
            ("kafka_message", {"scenario": "closed_channel"}, {}),
            ("kafka_message", {"scenario": "returned_message"}, {}),
            ("amqp_message", {**stp, "tombstone": True}, {}),
            ("kafka_message", {**stp, "no_ack": True}, {}),
            ("kafka_message", {"scenario": "handler_failure", "tombstone": True}, {}),
            ("kafka_message", {"scenario": "send_fire_and_forget", "no_ack": "yes"}, {}),
        ]
        for kind, inp, expect in bad:
            assert check(kind, inp, expect), (kind, inp, expect)

    def test_broker_gate(self, monkeypatch):
        """MX4, MQ-D21: without the broker's address a messaging case is never spawned."""
        for kind, (address, _require) in _BROKER_GATES.items():
            monkeypatch.delenv(address, raising=False)
            assert _run_case({"id": "x", "kind": kind}) == {"_needs_broker": kind}

    def test_scope_filter_schema(self):
        """SF9: the scope_filter kind of design SF-D8; malformed values are fixture errors, never an xfail."""
        base = {"id": "x", "kind": "scope_filter", "env": {}, "code": {},
                "status": dict.fromkeys(("go", "python", "dotnet", "nodejs"), "pass")}
        good_input = {"scope": "a/b.c", "obtain": "before_setup", "parent": "remote", "explicit_context": True,
                      "subscribe": False, "library_meter": True}
        good_expect = {"span_names": ["parity-child", "parity-parent"], "child_parent": "not_recorded",
                       "injected_parent": "root", "metric_names": ["parity.lib.calls"]}
        assert validate_case({**base, "input": good_input, "expect": good_expect}) == []
        assert validate_case({**base, "code": {"disabled_tracers": ["", "x"]}, "expect": {"span_names": []}}) == []
        for code, inp, expect in (
            ({"disabled_tracers": "parity.lib"}, {}, {}),
            ({"disabled_tracers": [1]}, {}, {}),
            ({}, {"scope": ""}, {}),
            ({}, {"scope": 1}, {}),
            ({}, {"obtain": "later"}, {}),
            ({}, {"parent": "Local"}, {}),
            ({}, {"subscribe": "true"}, {}),
            ({}, {"scenario": "root"}, {}),
            ({}, {}, {"span_names": ["parity-parent", "parity-child"]}),
            ({}, {}, {"span_names": ["parity-child", "parity-child"]}),
            ({}, {}, {"span_names": ["parity-libary"]}),
            ({}, {}, {"span_names": {"absent": True}}),
            ({}, {}, {"child_parent": "lib"}),
            ({}, {}, {"injected_parent": "not_recorded"}),
            ({}, {}, {"metric_names": ["parity.lib.calls"]}),
            ({}, {"library_meter": True}, {"metric_names": ["b", "a"]}),
            ({}, {"library_meter": True}, {"metric_names": []}),
            ({}, {}, {"sampled": True}),
        ):
            assert validate_case({**base, "code": code, "input": inp, "expect": expect}), (code, inp, expect)
        # The code key is checked in every kind.
        assert validate_case({**base, "kind": "resolve", "code": {"disabled_tracers": {}}, "expect": {}})

    def test_operators(self):
        snap = {"a": "unknown_service:python", "n": 3, "log": "x OTEL_FOO y", "diagnostics": "OTEL_FOO\nOTEL_FOO"}
        assert match_expect({"a": {"prefix": "unknown_service"}, "n": 3, "warning": "OTEL_FOO"}, snap) == []
        assert match_expect({"b": {"absent": True}}, snap) == []
        assert match_expect({"b": {"not_contains": "x"}}, snap) == []  # holds on an absent field
        assert match_expect({"a": {"all": [{"regex": "python$"}, {"not_contains": "go"}]}}, snap) == []
        assert match_expect({"warning_count": {"OTEL_FOO": 2}}, snap) == []
        assert match_expect({"warning_count": {"OTEL_FOO": 1}}, snap)
        assert match_expect({"a": {"not_contains": "python"}}, snap)
        assert match_expect({"a": {"regex": "("}}, snap)  # bad regex → mismatch, not a crash
        assert match_expect({"n": 4}, snap)
        for op in ("prefix", "regex", "not_contains"):  # text matchers apply to strings only
            assert match_expect({"n": {op: "3" if op != "not_contains" else "x"}}, snap), op
        assert match_expect({"b": True}, {"b": 1})  # a boolean is not a number, at any depth
        assert match_expect({"b": 0}, {"b": False})
        assert match_expect({"b": [1]}, {"b": [True]})
        assert match_expect({"b": [True, 1]}, {"b": [True, 1.0]}) == []

    def test_unexpected_error_fails_unless_expected(self):
        assert match_expect({}, {"error": "boom"}) == ["unexpected error: boom"]
        assert match_expect({"error": "boo"}, {"error": "boom"}) == []
        assert match_expect({"error": {"absent": True}}, {"error": "boom"})

    def test_received(self):
        snap = {"received": {"traces": [{"port": 4318, "path": "/v1/traces"}], "metrics": []}}
        assert match_expect({"received": {"traces": {"port": 4318}, "metrics": {"absent": True}}}, snap) == []
        assert match_expect({"received": {"metrics": {}}}, snap)
        assert match_expect({"received": {"traces": {"port": 443}}}, snap)

    def test_schema_rejects_fixture_typos(self):
        base = {"id": "x", "env": {}, "code": {},
                "status": {"go": "pass", "python": "pass", "dotnet": "xfail:phase-c", "nodejs": "skip:phase-b"}}
        assert validate_case({**base, "kind": "bogus", "expect": {}})
        assert validate_case({**base, "kind": "resolve", "expect": {"resorce": {}}})
        assert validate_case({**base, "kind": "export", "expect": {"received": {"trace": {}}}})
        assert not validate_case({**base, "kind": "resolve", "expect": {"resource": {}}})
        assert validate_case({**base, "kind": "resolve", "expect": {"log": {"regex": "x", "contians": "y"}}})
        assert validate_case({**base, "kind": "export", "expect": {"received": "nope"}})
        assert validate_case({**base, "kind": "resolve", "expect": {"warning_count": {"x": "1"}}})
        assert validate_case({**base, "kind": "resolve", "expect": {}, "stauts": {}})
        assert validate_case({**base, "kind": "resolve", "expect": {},
                              "status": {**base["status"], "python@sdk>=x": "pass"}})
        assert validate_case({k: v for k, v in base.items() if k != "env"} | {"kind": "resolve", "expect": {}})
        assert match_expect({"t": {"lte": 500, "gte": 1}}, {"t": 499}) == []
        assert match_expect({"t": {"lte": 500}}, {"t": 9999})

    def test_highest_sdk_override_wins(self, monkeypatch):
        monkeypatch.setattr(sys.modules[__name__], "version", lambda _: "1.46.0")
        case = {"status": {"python": "xfail:A3", "python@sdk>=1.45": "pass", "python@sdk>=1.46": "xfail:A4"}}
        assert _python_status(case) == "xfail:A4"
