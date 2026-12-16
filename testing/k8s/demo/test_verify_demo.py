"""Tests for ``verify.py demo`` (specs/demo-environment DE5, DE-D10, DE-D11).

Standard library unittest; no cluster access. Tempo traces
(fixtures/tempo-<lang>-<scenario>.json, Tempo's /api/traces answer, base64 ids,
long strings cut at 240) were recorded from k8s01 for run 20261116t1812 with
``verify.py record --service-version 6d6dc21`` (DE20) on 2026-12-10, the four
languages on the demo images ``6d6dc21`` (semconv-v1.45 SM10: v1.45 keys, the
``StaffOps.OtelHelper.*`` scope names of SM14, the SM15 DB span counts), none edited.
Loki and Prometheus answers are built inline in their API shapes. Earlier recordings (ce368ed of 2026-12-02; Go, Python and
Node.js of 2026-11-18, .NET DE3 smoke ``de3dsmoke`` edited by hand) were replaced.
The telemetry the images sent before A36, A37 and dotnet C20 (exception detail on
DB, gRPC and HTTP spans, the run token in it) is rebuilt by ``pre_fix_fixture``
on the recorded traces, so the checks still prove they catch that regression.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import verify  # noqa: E402

FIXTURES = HERE / "fixtures"
# Run ids of the recorded smokes (the run tokens in the fixtures carry them).
RUNS = {"go": "20261116t1812", "node": "20261116t1812", "dotnet": "20261116t1812", "python": "20261116t1812"}
# Demo image tag of the recorded fixtures: every resource batch carries it as service.version.
FIXTURE_IMAGE = "6d6dc21"
# Fake clock. The fixtures (recorded 2026-12-02) start after it, from about
# 1_796_181_840 s: the checks do not filter span start times by the window today,
# so the fixtures are used as-is. A check that starts filtering them needs NOW moved.
NOW = 1_794_900_000
W = 900
WEND = NOW - 120
WSTART = WEND - W


def fixture(lang: str, scen: str) -> dict:
    return json.loads((FIXTURES / f"tempo-{lang}-{scen}.json").read_text())


def _kv(key: str, value: str) -> dict:
    return {"key": key, "value": {"stringValue": value}}


def regress(data: dict, pred, event: dict[str, str] | None = None, attrs: dict[str, str] | None = None,
            status_message: str | None = None) -> dict:
    """A copy of the Tempo answer ``data`` where every span matching ``pred`` (a
    verify.Span predicate; at least one must match) has ``event`` as its one
    ``exception`` event (replacing a recorded one), the attributes ``attrs``
    (replacing a key) and the status description ``status_message``. Span ids
    are unchanged."""
    data = copy.deepcopy(data)
    targets = {s.span_id for s in verify.parse_trace(data) if pred(s)}
    if not targets:
        raise AssertionError("regress: no span matches")
    for batch in data["batches"]:
        for group in batch.get("scopeSpans") or []:
            for span in group.get("spans") or []:
                if verify.norm_span(span.get("spanId", "")) not in targets:
                    continue
                if event is not None:
                    span["events"] = [e for e in span.get("events") or [] if e.get("name") != "exception"]
                    span["events"].append({
                        "name": "exception", "timeUnixNano": span["startTimeUnixNano"],
                        "attributes": [_kv(k, v) for k, v in event.items()]})
                for key, value in (attrs or {}).items():
                    span["attributes"] = [a for a in span.get("attributes") or [] if a["key"] != key]
                    span["attributes"].append(_kv(key, value))
                if status_message is not None:
                    span.setdefault("status", {})["message"] = status_message
    return data


STACK = "Traceback (most recent call last):\n  File \"app.py\", line 1"


def pre_fix_fixture(lang: str, scen: str) -> dict:
    """The recorded trace with the exception detail the demo images sent before
    A36 (DB spans), A37 (Python and Node.js gRPC / HTTP spans) and dotnet C20
    (.NET api SERVER span) — the shapes of the 2026-11-18 and DE3 recordings,
    run tokens included where those recordings had them. Other traces unchanged."""
    data = fixture(lang, scen)
    run = RUNS[lang]
    api, backend = verify.svc(lang, "api"), verify.svc(lang, "backend")
    failed_db = lambda s: s.service == backend and s.is_postgres() and s.status == "error"  # noqa: E731
    api_server = lambda s: s.service == api and s.kind == "server"  # noqa: E731
    if lang == "go" and scen == "db_error":  # XSAM before A36: message carries the duplicate key
        return regress(data, failed_db, event={"exception.type": "*pgconn.PgError",
                                               "exception.message": f"duplicate key (id)=(dup-{run})"})
    if lang == "node" and scen == "db_error":  # instrumentation-pg before A36
        return regress(data, failed_db, event={"exception.message": "duplicate key value"})
    if lang == "python" and scen in verify.GRPC_MESSAGES:  # grpc aio server before A37
        return regress(data, lambda s: s.service == backend and s.kind == "server"
                       and "OrderService/PlaceOrder" in s.name,
                       event={"exception.type": "AbortError", "exception.message": "order rejected",
                              "exception.stacktrace": STACK})
    if lang == "node" and scen in verify.GRPC_MESSAGES:  # @grpc/grpc-js client before A37
        return regress(data, lambda s: s.service == api and s.kind == "client"
                       and "OrderService/PlaceOrder" in s.name, attrs={"grpc.error_message": "order rejected"})
    if lang == "python" and scen == "unhandled":  # FastAPI before A37
        return regress(data, api_server, event={"exception.type": "DemoUnhandledError",
                                                "exception.message": f"unhandled unh-{run}",
                                                "exception.stacktrace": STACK})
    if lang == "node" and scen == "unhandled":  # express request handler before A37
        return regress(data, lambda s: s.service == api and s.name == "request handler - /orders",
                       event={"exception.type": "Error", "exception.message": f"unhandled unh-{run}",
                              "exception.stacktrace": f"Error: unhandled unh-{run}\n    at x"},
                       status_message=f"unhandled unh-{run}")
    if lang == "dotnet" and scen == "unhandled":  # ASP.NET Core before C20
        return regress(data, api_server,
                       attrs={"error.type": "StaffOps.OtelLibs.Demo.DemoUnhandledError"},
                       event={"exception.type": "StaffOps.OtelLibs.Demo.DemoUnhandledError",
                              "exception.message": f"unhandled unh-{run}",
                              "exception.stacktrace": f"DemoUnhandledError: unh-{run}\n   at x"})
    return data


def trace_hex(data: dict) -> str:
    return verify.parse_trace(data)[0].trace_id


def spans_of(lang: str, scen: str) -> list[verify.Span]:
    return verify.parse_trace(fixture(lang, scen))


# ── MX20: the demo leg's ok trace (messaging MQ-D25 items 3-5, MongoDB MG-D10) ──
# Until the MX20 run on k8s01 re-records the ok fixtures (``verify.py record``), the leg's
# spans are synthetic: fixtures/tempo-<lang>-ok-leg.json is the recorded ok trace plus the
# seven spans the spec names, built by build_leg_fixture (LegFixtureTest keeps the committed
# file equal to it). Ids are derived from the language and the span's role; times sit
# inside demo.order.accept / demo.order.process.
LEG_SPANS = ("kafka_send", "kafka_process", "relay", "rabbitmq_publish", "rabbitmq_process",
             "mongo_update", "mongo_find")


def leg_fixture(lang: str) -> dict:
    return json.loads((FIXTURES / f"tempo-{lang}-ok-leg.json").read_text())


def leg_spans(lang: str) -> list[verify.Span]:
    return verify.parse_trace(leg_fixture(lang))


def _b64(hex_id: str) -> str:
    return base64.b64encode(bytes.fromhex(hex_id)).decode()


def leg_span_id(lang: str, role: str) -> str:
    return hashlib.sha256(f"mx20-{lang}-{role}".encode()).hexdigest()[:16]


def _leg_attr(key: str, value: str | int) -> dict:
    if isinstance(value, int):
        return {"key": key, "value": {"intValue": str(value)}}
    return _kv(key, value)


def build_leg_fixture(lang: str) -> dict:
    """The recorded ok trace of ``lang`` plus the leg's spans, in Tempo's JSON shape."""
    data = fixture(lang, "ok")
    spans = verify.parse_trace(data)
    tid = spans[0].trace_id
    accept = next(s for s in spans if s.name == "demo.order.accept")
    process = next(s for s in spans if s.name == "demo.order.process")
    api, worker, backend = (verify.svc(lang, a) for a in ("api", "worker", "backend"))
    kafka, rabbit = verify.mq_destination(lang, "kafka"), verify.mq_destination(lang, "rabbitmq")
    ids = {role: leg_span_id(lang, role) for role in LEG_SPANS}
    mongo_scope = verify.MONGO_SPAN_SCOPE[lang]

    def mq_attrs(system: str, op: str, dest: str, group: bool = False) -> dict:
        host, port = verify.MQ_SERVER[system]
        out = {"messaging.system.name": system, "messaging.operation.name": op,
               "messaging.operation.type": "send" if op != "process" else "process",
               "messaging.destination.name": dest, "server.address": host, "server.port": int(port)}
        if group:
            out["messaging.consumer.group.name"] = verify.kafka_group(lang)
        return out

    def mongo_attrs(op: str) -> dict:
        return {"db.system.name": "mongodb", "db.system": "mongodb", "db.namespace": verify.mongo_node(lang),
                "db.collection.name": "orders", "db.operation.name": op, "server.address": "demo-mongo"}

    # (service, scope, role, parent id, name, kind, start offset ns, attributes, link roles)
    plan = (
        (api, verify.MQ_SCOPE["kafka"], "kafka_send", accept.span_id, f"send {kafka}", "PRODUCER", 100_000,
         {**mq_attrs("kafka", "send", kafka), "messaging.destination.partition.id": "0"}, ()),
        (worker, verify.MQ_SCOPE["kafka"], "kafka_process", ids["kafka_send"], f"process {kafka}", "CONSUMER",
         5_000_000, mq_attrs("kafka", "process", kafka, group=True), ("kafka_send",)),
        (api, verify.DEMO_SCOPE, "relay", accept.span_id, verify.OUTBOX_RELAY, "INTERNAL", 110_000, {}, ()),
        (api, verify.MQ_SCOPE["rabbitmq"], "rabbitmq_publish", accept.span_id, f"publish {rabbit}", "PRODUCER",
         120_000, {**mq_attrs("rabbitmq", "publish", f"{rabbit}:order"),
                   "rabbitmq.destination.routing_key": "order"}, ("relay",)),
        (worker, verify.MQ_SCOPE["rabbitmq"], "rabbitmq_process", ids["rabbitmq_publish"], f"process {rabbit}",
         "CONSUMER", 6_000_000, mq_attrs("rabbitmq", "process", f"{rabbit}:order:{rabbit}"), ("rabbitmq_publish",)),
        (backend, mongo_scope, "mongo_update", process.span_id, "update orders", "CLIENT", 300_000,
         mongo_attrs("update"), ()),
        (backend, mongo_scope, "mongo_find", process.span_id, "find orders", "CLIENT", 400_000,
         mongo_attrs("find"), ()),
    )
    base = {"api": accept.start_ns, "worker": accept.start_ns, "backend": process.start_ns}
    for service, scope, role, parent, name, kind, offset, attrs, links in plan:
        start = base[service.rsplit("-", 1)[1]] + offset
        span = {"traceId": _b64(tid), "spanId": _b64(ids[role]), "parentSpanId": _b64(parent), "name": name,
                "kind": f"SPAN_KIND_{kind}", "startTimeUnixNano": str(start), "endTimeUnixNano": str(start + 900_000),
                "attributes": [_leg_attr(k, v) for k, v in attrs.items()],
                "links": [{"traceId": _b64(tid), "spanId": _b64(ids[r])} for r in links], "status": {}}
        if not span["links"]:
            del span["links"]
        batch = next(b for b in data["batches"]
                     if verify._attrs(b["resource"]["attributes"]).get("service.name") == service)
        group = next((g for g in batch["scopeSpans"] if (g.get("scope") or {}).get("name") == scope), None)
        if group is None:
            group = {"scope": {"name": scope}, "spans": []}
            batch["scopeSpans"].append(group)
        group["spans"].append(span)
    return data


def leg_regress(lang: str, role: str, attrs: dict[str, str] | None = None, drop: tuple[str, ...] = (),
                **fields) -> dict:
    """The leg fixture with the span of ``role`` changed: ``attrs`` set, ``drop`` removed,
    raw JSON ``fields`` (links, parentSpanId, status, name) replaced; ``scope`` renames the
    span's whole scope group."""
    data = leg_fixture(lang)
    sid = _b64(leg_span_id(lang, role))
    for batch in data["batches"]:
        for group in batch["scopeSpans"]:
            if fields.get("scope") and any(s["spanId"] == sid for s in group["spans"]):
                group["scope"] = {"name": fields["scope"]}
            for span in group["spans"]:
                if span["spanId"] != sid:
                    continue
                span["attributes"] = [a for a in span.get("attributes") or []
                                      if a["key"] not in set(drop) | set(attrs or {})]
                span["attributes"] += [_kv(k, v) for k, v in (attrs or {}).items()]
                span.update({k: v for k, v in fields.items() if k != "scope"})
    return data


class FakeBackends:
    """Answers the Backends methods from in-memory data; unknown queries return empty."""

    def __init__(self) -> None:
        self.traces: dict[str, dict] = {}
        self.missing_once: set[str] = set()  # trace ids that 404 on the first fetch
        self.search: list[tuple[tuple[str, ...], list[dict]]] = []
        self.loki_lines_fn = lambda q, s, e, limit: []
        self.loki_entries_fn = None  # (q, start, end, limit) -> [(ts, labels, line)]
        self.metrics: list[dict] | None = None  # TraceQL metrics series; None = query error
        self.loki_vec: dict[str, list[dict]] = {}
        self.prom_vec: list[tuple[str, list[dict]]] = []
        self.ranges: dict[str, list[dict]] = {}
        self.series: list[dict] = []
        self.exemplars: list[dict] = []
        self.flags = {"enable-feature": "exemplar-storage"}
        self.runtime = {"startTime": "2026-11-16T14:14:31.462528298Z"}
        self.calls: list[tuple[str, str]] = []
        self.fail: str = ""

    def add_trace(self, data: dict) -> str:
        tid = trace_hex(data)
        self.traces[tid] = data
        return tid

    def _maybe_fail(self, what: str) -> None:
        if self.fail and self.fail in what:
            raise verify.QueryError(f"{what}: boom")

    def tempo_trace(self, trace_id: str) -> dict | None:
        tid = verify.norm_trace(trace_id)
        self.calls.append(("trace", tid))
        self._maybe_fail("trace")
        if tid in self.missing_once:
            self.missing_once.discard(tid)
            return None
        return copy.deepcopy(self.traces.get(tid))

    def tempo_search(self, traceql: str, start: int, end: int, limit: int = 20) -> list[dict]:
        self.calls.append(("search", traceql))
        self._maybe_fail("search")
        for needles, result in self.search:
            if all(n in traceql for n in needles):
                return result(start, end, limit) if callable(result) else result[:limit]
        return []

    def loki_lines(self, logql: str, start: int, end: int, limit: int = 50):
        self.calls.append(("loki", logql))
        self._maybe_fail("loki")
        return self.loki_lines_fn(logql, start, end, limit)

    def loki_entries(self, logql: str, start: int, end: int, limit: int = 50):
        self.calls.append(("loki", logql))
        self._maybe_fail("loki")
        if self.loki_entries_fn is not None:
            return self.loki_entries_fn(logql, start, end, limit)
        return [(f"{start}-{i}", labels, line)
                for i, (labels, line) in enumerate(self.loki_lines_fn(logql, start, end, limit))]

    def tempo_metrics(self, traceql: str, start: int, end: int, step: int) -> list[dict]:
        self.calls.append(("metrics", traceql))
        if self.metrics is None:
            raise verify.QueryError("metrics: not enabled")
        return self.metrics

    def loki_query(self, logql: str, at: int) -> list[dict]:
        self._maybe_fail("lokiq")
        for needle, vec in self.loki_vec.items():
            if needle in logql:
                return vec
        return []

    def prom_query(self, promql: str, at: int) -> list[dict]:
        self.calls.append(("prom", promql))
        self._maybe_fail("prom")
        for needle, vec in self.prom_vec:
            if needle in promql:
                return vec
        return []

    def prom_query_range(self, promql: str, start: int, end: int, step: int) -> list[dict]:
        self._maybe_fail("range")
        for needle, result in self.ranges.items():
            if promql.startswith(needle):
                return result
        return []

    def prom_series(self, match: str, start: int, end: int) -> list[dict]:
        self._maybe_fail("series")
        return self.series

    def prom_exemplars(self, promql: str, start: int, end: int) -> list[dict]:
        self.calls.append(("exemplars", promql))
        self._maybe_fail("exemplars")
        return self.exemplars

    def prom_status(self, which: str) -> dict:
        self._maybe_fail("status")
        return self.flags if which == "flags" else self.runtime


def make_run(lang: str = "go", **kw) -> verify.DemoRun:
    run = verify.DemoRun(run=kw.pop("run", RUNS.get(lang, "r1")), langs=[lang],
                         namespace="dev-otel-libs", window_start=WSTART, window_end=WEND, now=NOW)
    for key, value in kw.items():
        setattr(run, key, value)
    return run


def instances(lang: str) -> dict:
    return {(lang, app): {(f"dev-otel-libs/demo-{lang}-{app}", f"inst-{lang}-{app}")}
            for app in verify.DEMO_APPS}


def no_sleep(_seconds: float) -> None:
    pass


def cache(b: FakeBackends, sleeps: list | None = None) -> verify.TraceCache:
    return verify.TraceCache(b, sleep=(sleeps.append if sleeps is not None else no_sleep))


def report(out: io.StringIO | None = None) -> verify.DemoReport:
    return verify.DemoReport(verify.load_expected(), out=out or io.StringIO())


# semconv-v1.45 SM10 (2026-12-10): expected.json has no xfail cell left (Go b.db_client passes
# since SM7). The XFAIL / XPASS rules are tested against a copy of it with that former cell back.
XFAIL_REF = "docs/site/library/overview.md gap row 'Go SQL duration exemplars (A43)' (test copy)"


def xfail_expected() -> dict[str, dict[str, dict[str, str]]]:
    data = json.loads(verify.EXPECTED_JSON.read_text())
    data["expected"]["go"]["b.db_client"] = {
        "expect": "xfail:A43", "ref": XFAIL_REF,
        "reason": ["resolved exemplar spans are not a DB CLIENT span"]}
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "expected.json"
        path.write_text(json.dumps(data))
        return verify.load_expected(path)


def xfail_report(out: io.StringIO | None = None) -> verify.DemoReport:
    return verify.DemoReport(xfail_expected(), out=out or io.StringIO())


class IdEncodingTest(unittest.TestCase):
    """design "Id encodings": every source normalizes to 32 / 16 lower-case hex."""

    def test_base64_hex_and_stripped(self) -> None:
        raw = bytes.fromhex("03af7c3f7f4949d40770b8d30fc2affa")
        self.assertEqual(verify.norm_trace(base64.b64encode(raw).decode()), raw.hex())
        self.assertEqual(verify.norm_trace("3af7c3f7f4949d40770b8d30fc2affa"), raw.hex())  # Tempo search
        self.assertEqual(verify.norm_trace("03AF7C3F7F4949D40770B8D30FC2AFFA"), raw.hex())
        self.assertEqual(verify.norm_span(base64.b64encode(bytes.fromhex("00c0ffee00c0ffee")).decode()),
                         "00c0ffee00c0ffee")
        self.assertEqual(verify.norm_span("c0ffee"), "0000000000c0ffee")
        self.assertEqual(verify.norm_trace(""), "")
        self.assertEqual(verify.norm_trace("not*base64"), "")  # invalid: counted as a miss
        self.assertEqual(verify.norm_span(base64.b64encode(b"x" * 9).decode()), "")  # too long

    def test_flags_and_severity(self) -> None:
        self.assertTrue(verify.sampled({"flags": "3"}))   # Python records carry 3
        self.assertTrue(verify.sampled({"flags": "1"}))
        self.assertFalse(verify.sampled({"flags": "0"}))
        self.assertTrue(verify.sampled({}))
        self.assertTrue(verify.sampled({"flags": "junk"}))
        self.assertTrue(verify.sampled({"flags": "0x0"}))  # base 10 only: not a number, counted sampled
        self.assertEqual(verify.severity_number({"severity_number": "17"}), 17)
        self.assertEqual(verify.severity_number({"severity_number": "x"}), 0)
        self.assertEqual(verify.severity_number({}), 0)

    def test_parse_trace(self) -> None:
        spans = spans_of("go", "ok")
        self.assertTrue(all(len(s.trace_id) == 32 and len(s.span_id) == 16 for s in spans))
        kinds = {s.kind for s in spans}
        self.assertEqual(kinds, {"internal", "client", "server", "producer", "consumer"})
        prod = next(s for s in spans if s.kind == "producer")
        cons = next(s for s in spans if s.kind == "consumer")
        self.assertEqual(cons.parent_id, prod.span_id)
        self.assertEqual(cons.links, [(prod.trace_id, prod.span_id)])
        self.assertEqual(next(s for s in spans if s.name == "demo.drive").parent_id, "")
        err = next(s for s in spans_of("go", "business_error") if s.name == "demo.order.process")
        self.assertEqual((err.status, err.attrs["error.type"]), ("error", "OrderRejectedError"))
        # resourceSpans / numeric enums (OTLP JSON) parse the same way.
        alt = {"resourceSpans": [{"resource": {"attributes": [
            {"key": "service.name", "value": {"stringValue": "x"}}]},
            "scopeSpans": [{"scope": {"name": "s"}, "spans": [{
                "traceId": "ab", "spanId": "cd", "name": "n", "kind": 3,
                "status": {"code": 2}, "attributes": [{"key": "b", "value": {"boolValue": True}},
                                                     {"key": "l", "value": {"arrayValue": {}}}]}]}]}]}
        s = verify.parse_trace(alt)[0]
        self.assertEqual((s.kind, s.status, s.attrs["b"], s.trace_id[-2:]), ("client", "error", "true", "ab"))
        self.assertIn("arrayValue", s.attrs["l"])


class ExpectationTest(unittest.TestCase):
    """DR9: strict xfail and n/a; expected.json is complete and well-formed."""

    def test_judge_matrix(self) -> None:
        j = verify.judge
        self.assertEqual(j("pass", "pass"), "PASS")
        self.assertEqual(j("pass", "fail"), "FAIL")
        self.assertEqual(j("pass", "nodata"), "FAIL")
        self.assertEqual(j("xfail:A36", "fail"), "XFAIL")
        self.assertEqual(j("xfail:A36", "pass"), "XPASS")
        self.assertEqual(j("xfail:A36", "nodata"), "FAIL")  # no data is never an expected failure
        self.assertEqual(j("n/a:x", "nodata"), "NA")
        self.assertEqual(j("n/a:x", "pass"), "UNEXPECTED")
        self.assertEqual(j("n/a:x", "fail"), "UNEXPECTED")
        for e in ("pass", "xfail:A1", "n/a:x"):
            self.assertEqual(j(e, "error"), "FAIL")
            self.assertEqual(j(e, "blocked"), "BLOCKED")
            self.assertEqual(j(e, "unexpected"), "UNEXPECTED")

    def test_shipped_expected_json(self) -> None:
        e = verify.load_expected()
        self.assertEqual(set(e), set(verify.LANGS))
        # Go D16 (images ea25d10, run 20261116t1812): 500 server span error.type, DB edge, 23505.
        self.assertEqual(e["go"]["d.http"]["expect"], "pass")
        self.assertEqual(e["go"]["e.edge.db"]["expect"], "pass")
        # A36 closed (k8s01 run with images 84372c0, 2026-11-19): the four strict xfail:A36
        # cells gave XPASS, so they are plain expected passes with no reasons left.
        for lang, cell in (("go", "d.db"), ("go", "g.sentinel.db"), ("python", "d.db"), ("node", "d.db")):
            self.assertEqual(e[lang][cell], {"expect": "pass", "ref": "", "also": [], "reason": [],
                                             "requires_series": False}, (lang, cell))
        # A37 closed (k8s01 run with images 3f36074, 2026-11-19): the six strict xfail:A37
        # cells gave XPASS, so they are plain expected passes with no reasons left.
        for lang in ("python", "node"):
            for cell in ("d.grpc", "d.http", "g.sentinel.app"):
                self.assertEqual(e[lang][cell], {"expect": "pass", "ref": "", "also": [], "reason": [],
                                                 "requires_series": False}, (lang, cell))
        self.assertEqual(e["python"]["g.sentinel.db"]["expect"], "pass")
        self.assertEqual(e["node"]["g.sentinel.db"]["expect"], "pass")
        self.assertEqual(e["dotnet"]["d.grpc"]["expect"], "pass")
        self.assertEqual(e["dotnet"]["e.trace"]["expect"], "pass")
        for cell in verify.EXEMPLAR_CELLS:
            want = "n/a:upstream-no-rpc-metrics" if cell == "b.rpc_server" else "n/a:upstream-no-sdk-exemplars"
            self.assertEqual(e["node"][cell]["expect"], want)  # DE6: Node.js emits no RPC metrics
        self.assertNotIn("A44", json.dumps(json.loads(verify.EXPECTED_JSON.read_text())["expected"]))
        self.assertNotIn("A36", json.dumps(json.loads(verify.EXPECTED_JSON.read_text())["expected"]))
        tasks = {v["expect"] for cells in e.values() for v in cells.values() if v["expect"].startswith("xfail:")}
        # A37 (2026-11-19, owner decision 8): the .NET part is parked as dotnet tasks C20, so the
        # .NET cells name A42 / C20; no cell of any language names A37 any more (closed 2026-11-19).
        # A43 (DE11, 2026-11-27): b.db_client requires the DB CLIENT span; Go and .NET xfail.
        # DE23, 2026-11-30: dotnet C20 shipped (image 8d01d10), .NET d.http and g.sentinel.app
        # pass on k8s01; A43 is the only xfail task left.
        # A60, 2026-12-02: .NET b.db_client passes (image ef67962); A43 stays for Go only.
        # semconv-v1.45 SM10, 2026-12-10: Go b.db_client passes since SM7 (A43 closed); no xfail
        # cell is left.
        self.assertEqual(tasks, set())
        self.assertNotIn("A37", {t for cells in e.values() for c in cells.values()
                                 for t in [c["expect"], *c["also"]]})
        self.assertNotIn("A43", json.dumps(json.loads(verify.EXPECTED_JSON.read_text())["expected"]))
        self.assertEqual(e["go"]["b.db_client"], {"expect": "pass", "ref": "", "also": [], "reason": [],
                                                  "requires_series": False})
        self.assertEqual(e["dotnet"]["b.db_client"]["expect"], "pass")
        # Stable citations, no root README line numbers (DE11).
        self.assertNotIn("README.md:3", verify.EXPECTED_JSON.read_text())
        # DE23, 2026-11-30: plain passes (were xfail:A42 + also C20, and xfail:C20).
        self.assertEqual(e["dotnet"]["d.http"]["expect"], "pass")
        self.assertEqual(e["dotnet"]["g.sentinel.app"]["expect"], "pass")
        out = io.StringIO()
        xfail_report(out).cell("go", "b.db_client", verify.Obs("fail", "x", problems=[
            "1 of 2 resolved exemplar spans are not a DB CLIENT span"]))
        self.assertIn("[expected xfail:A43]", out.getvalue())
        self.assertEqual(report().cell("go", "b.db_client", verify.Obs("fail", "x", problems=[
            "1 of 2 resolved exemplar spans are not a DB CLIENT span"])), "FAIL")  # SM10
        self.assertEqual(report().cell("dotnet", "b.db_client", verify.Obs("fail", "x", problems=[
            "1 of 2 resolved exemplar spans are not a DB CLIENT span"])), "FAIL")  # A60

    def test_bad_files(self) -> None:
        good = json.loads(verify.EXPECTED_JSON.read_text())
        cases = []
        missing = copy.deepcopy(good)
        del missing["expected"]["go"]["a"]
        cases.append((missing, "missing cells"))
        bad = copy.deepcopy(good)
        bad["expected"]["go"]["a"] = "xfail"
        cases.append((bad, "bad expectation"))
        extra = copy.deepcopy(good)
        extra["expected"]["rust"] = {}
        cases.append((extra, "unknown languages"))
        cells = copy.deepcopy(good)
        cells["cells"] = ["a"]
        cases.append((cells, "'cells'"))
        cases.append(({}, "missing object"))
        also = copy.deepcopy(good)
        also["expected"]["go"]["a"] = {"expect": "pass", "also_xfail": ["A42"]}
        cases.append((also, "also_xfail"))
        also2 = copy.deepcopy(good)
        also2["expected"]["go"]["d.db"] = {"expect": "xfail:A36", "also_xfail": "A42"}
        cases.append((also2, "also_xfail"))
        nolang = copy.deepcopy(good)
        del nolang["expected"]["node"]
        cases.append((nolang, "no cells for language"))
        with tempfile.TemporaryDirectory() as tmp:
            for data, msg in cases:
                path = Path(tmp) / "e.json"
                path.write_text(json.dumps(data))
                with self.assertRaisesRegex(ValueError, msg):
                    verify.load_expected(path)

    def test_report_lines_matrix_and_exit(self) -> None:
        out = io.StringIO()
        rep = xfail_report(out)
        rep.cell("go", "a", verify.Obs("pass", "ok"))
        self.assertFalse(rep.failed())
        # DE23, 2026-11-30: .NET d.http / g.sentinel.app pass now; the XFAIL and XPASS examples
        # use the former A43 cell (Go b.db_client) of the test copy (SM10, 2026-12-10).
        rep.cell("go", "b.db_client", verify.Obs("fail", "x", problems=[
            "1 of 2 resolved exemplar spans are not a DB CLIENT span"]))
        self.assertFalse(rep.failed())  # XFAIL does not fail the run
        rep.cell("go", "d.http", verify.Obs("pass", "fixed"))
        self.assertFalse(rep.failed())  # Go D16: d.http is an expected pass
        rep.cell("dotnet", "b.db_client", verify.Obs("pass", "fixed"))
        self.assertFalse(rep.failed())  # A60: an expected pass
        rep.matrix(["go", "dotnet"])
        text = out.getvalue()
        self.assertIn(f"XFAIL       go b.db_client: x [expected xfail:A43] (ref: {XFAIL_REF}",
                      text)
        self.assertIn("verify demo: PASS 3, XFAIL 1; OK", text)
        xp = io.StringIO()
        rep2 = xfail_report(xp)
        rep2.cell("go", "b.db_client", verify.Obs("pass", "fixed"))
        self.assertTrue(rep2.failed())  # XPASS does
        rep2.matrix(["go"])
        self.assertIn("XPASS       go b.db_client", xp.getvalue())
        self.assertIn("verify demo: XPASS 1; FAIL", xp.getvalue())
        # Go D16 sets db.response.status_code: the A44 problem no longer explains a Go d.db XFAIL.
        rep3 = report()
        for lang in ("go", "python", "node"):  # D16 in all three since 2eb28e6
            self.assertEqual(rep3.cell(lang, "d.db", verify.Obs("fail", "x", problems=[
                "db_error: 'q' db.response.status_code None"])), "FAIL")
        rep2 = report(out2 := io.StringIO())
        rep2.blocked("flags")
        self.assertTrue(rep2.failed())
        rep2.cell("go", "a", verify.Obs("pass", "ok"))
        rep2.matrix(["go"])
        # A pre-flight BLOCKED is not a cell, but the tally names it (it is why the run fails).
        self.assertIn("verify demo: PASS 1; pre-flight BLOCKED 1; FAIL", out2.getvalue())


class TraceCacheTest(unittest.TestCase):
    def test_retry_once_after_60s(self) -> None:
        b = FakeBackends()
        tid = b.add_trace(fixture("go", "ok"))
        sid = spans_of("go", "ok")[0].span_id
        b.missing_once.add(tid)  # late root span: absent on the first read
        sleeps: list = []
        ok, misses, retried = cache(b, sleeps).resolve([(tid, sid)])
        self.assertEqual((ok, misses, retried, sleeps), (1, [], 1, [60]))

    def test_permanent_miss_and_wrong_span(self) -> None:
        b = FakeBackends()
        tid = b.add_trace(fixture("go", "ok"))
        sleeps: list = []
        c = cache(b, sleeps)
        ok, misses, retried = c.resolve([(tid, "ffffffffffffffff"), ("ab" * 16, ""), (tid, "")])
        self.assertEqual((ok, len(misses), retried, sleeps), (1, 2, 2, [60]))
        self.assertEqual(c.resolve([(tid, "")])[2], 0)  # nothing to retry: no sleep
        self.assertEqual(sleeps, [60])


def loki_record(trace: str, span: str, svc: str, **extra: str) -> tuple[dict, str]:
    labels = {"trace_id": trace, "span_id": span, "service_name": svc, "flags": "1",
              "service_instance_id": "i", **extra}
    return labels, "line"


class CheckATest(unittest.TestCase):
    """DR5: OTLP records resolve in Tempo; span_id is a span of the trace; the minimum
    counts records on (or below) demo spans only (r3.5, review M6)."""

    def setUp(self) -> None:
        self.b = FakeBackends()
        self.tid = self.b.add_trace(fixture("go", "ok"))
        spans = spans_of("go", "ok")
        self.proc = next(s for s in spans if s.name == "demo.order.process")
        self.cons = next(s for s in spans if s.kind == "consumer")
        self.accept = next(s for s in spans if s.name == "demo.order.accept")
        self.server = next(s for s in spans if s.kind == "server" and s.service.endswith("api"))
        self.db = next(s for s in spans if s.is_postgres())
        self.b.loki_vec["count_over_time"] = [
            {"metric": {"service_name": f"demo-go-{app}"}, "value": [WEND, "100"]} for app in verify.DEMO_APPS]

    def lines(self, *records):
        self.b.loki_lines_fn = lambda q, s, e, limit: list(records)

    def good(self):
        return (loki_record(self.tid, self.proc.span_id, "demo-go-backend"),
                loki_record(self.tid.lstrip("0"), self.cons.span_id, "demo-go-worker"),
                loki_record(self.tid, self.accept.span_id, "demo-go-api"))

    def test_pass(self) -> None:
        self.lines(*self.good(), loki_record("cd" * 16, "1" * 16, "demo-go-api", flags="0"))
        obs = verify.check_a(self.b, make_run(), "go", cache(self.b))
        self.assertEqual(obs.state, "pass", obs.detail)
        self.assertIn("(10 unsampled skipped)", obs.detail)  # the fake answers every slice
        self.assertIn("3 on or below a demo span", obs.detail)

    def test_db_span_below_a_demo_span_counts(self) -> None:
        # e.g. the .NET helper's correlated record on the Npgsql span under demo.order.process.
        self.lines(loki_record(self.tid, self.db.span_id, "demo-go-backend"), *self.good()[1:])
        self.assertEqual(verify.check_a(self.b, make_run(), "go", cache(self.b)).state, "pass")

    def test_framework_records_do_not_count(self) -> None:
        self.lines(loki_record(self.tid, self.server.span_id, "demo-go-api"), *self.good()[:2])
        obs = verify.check_a(self.b, make_run(), "go", cache(self.b))
        self.assertEqual(obs.state, "fail")
        self.assertEqual(obs.problems, ["api: no sampled record on a demo span"])
        self.assertIn("2 on or below a demo span (≈ 200", obs.detail)

    def test_minimum_on_demo_share(self) -> None:
        many = [loki_record(self.tid, self.server.span_id, "demo-go-api")] * 0
        framework = [loki_record(f"{i:032x}", "0" * 15 + "1", "demo-go-api") for i in range(1, 4)]
        for i in range(1, 4):
            self.b.add_trace({"batches": [{"resource": {"attributes": [
                {"key": "service.name", "value": {"stringValue": "demo-go-api"}}]},
                "scopeSpans": [{"scope": {"name": "fw"}, "spans": [
                    {"traceId": f"{i:032x}", "spanId": "0" * 15 + "1", "kind": "SPAN_KIND_SERVER"}]}]}]})
        self.lines(*self.good(), *framework, *many)
        obs = verify.check_a(self.b, make_run(), "go", cache(self.b))
        self.assertEqual(obs.state, "fail")
        self.assertIn("records on demo spans ≈ 150 (total 300 x share 0.50) < minimum 180", obs.detail)

    def test_unresolved_after_retry_fails(self) -> None:
        self.lines(loki_record(self.tid, "0123456789abcdef", "demo-go-backend"), *self.good())
        sleeps: list = []
        obs = verify.check_a(self.b, make_run(), "go", cache(self.b, sleeps))
        self.assertEqual(obs.state, "fail")
        self.assertIn("do not resolve", obs.detail)
        self.assertEqual(sleeps, [60])

    def test_minimums_and_nodata(self) -> None:
        self.lines(*self.good())
        self.b.loki_vec["count_over_time"] = [{"metric": {"service_name": "demo-go-api"}, "value": [WEND, "5"]}]
        obs = verify.check_a(self.b, make_run(), "go", cache(self.b))
        self.assertEqual(obs.state, "fail")
        self.assertIn("minimum 180", obs.detail)
        self.b.loki_vec.clear()
        self.assertEqual(verify.check_a(self.b, make_run(), "go", cache(self.b)).state, "nodata")

    def test_record_without_span_id_or_invalid_trace(self) -> None:
        self.lines(*self.good(), loki_record("ef" * 16, "", "demo-go-api"),
                   loki_record("zz*", "1" * 16, "demo-go-api"))
        obs = verify.check_a(self.b, make_run(), "go", cache(self.b))
        self.assertIn("1 sampled records carry a trace_id but no span_id", obs.problems)
        self.assertIn("10 sampled records carry an invalid trace_id", obs.problems)  # one per slice

    def test_query_errors(self) -> None:
        self.b.fail = "lokiq"
        self.assertEqual(verify.check_a(self.b, make_run(), "go", cache(self.b)).state, "error")
        self.b.fail = "loki"
        self.assertEqual(verify.check_a(self.b, make_run(), "go", cache(self.b)).state, "error")
        self.b.fail = ""
        self.lines()
        self.assertIn("no sampled record to resolve", verify.check_a(self.b, make_run(), "go", cache(self.b)).detail)


def exemplar_series(instance: str, *pairs: tuple[str, str]) -> dict:
    return {"seriesLabels": {"instance": instance},
            "exemplars": [{"labels": {"trace_id": t, "span_id": s}, "value": "0.01", "timestamp": WEND}
                          for t, s in pairs]}


class CheckBTest(unittest.TestCase):
    """DR6 / DE-D10: _bucket exemplars scoped by target_info, trace and span resolve."""

    def setUp(self) -> None:
        self.b = FakeBackends()
        self.tid = self.b.add_trace(fixture("go", "ok"))
        self.proc = next(s for s in spans_of("go", "ok") if s.name == "demo.order.process")
        self.run = make_run(instances=instances("go"), exemplar_storage=True)

    def test_pass_and_selector(self) -> None:
        self.b.exemplars = [exemplar_series("inst-go-backend", (self.tid, self.proc.span_id))]
        obs = verify.check_b(self.b, self.run, "go", "b.demo_order", cache(self.b))
        self.assertEqual(obs.state, "pass", obs.detail)
        q = next(c[1] for c in self.b.calls if c[0] == "exemplars")
        self.assertTrue(q.startswith("demo_order_duration_seconds_bucket{"))
        self.assertIn('job="dev-otel-libs/demo-go-backend"', q)
        self.assertIn('instance=~"inst\\\\-go\\\\-backend"', q)

    def test_dotnet_rpc_override(self) -> None:
        run = make_run("dotnet", instances=instances("dotnet"), exemplar_storage=True)
        verify.check_b(self.b, run, "dotnet", "b.rpc_server", cache(self.b))
        q = next(c[1] for c in self.b.calls if c[0] == "exemplars")
        self.assertTrue(q.startswith("http_server_request_duration_seconds_bucket{"))
        self.assertIn('http_route="/demo.v1.OrderService/PlaceOrder"', q)

    def test_span_not_in_trace_fails(self) -> None:
        self.b.exemplars = [exemplar_series("inst-go-backend", (self.tid, "00000000deadbeef"))]
        obs = verify.check_b(self.b, self.run, "go", "b.demo_order", cache(self.b))
        self.assertEqual(obs.state, "fail")
        self.assertIn("0/1 (trace, span) resolve", obs.detail)

    def test_other_instance_ignored_nodata(self) -> None:
        self.b.exemplars = [exemplar_series("someone-else", (self.tid, self.proc.span_id))]
        obs = verify.check_b(self.b, self.run, "go", "b.demo_order", cache(self.b))
        self.assertEqual(obs.state, "nodata")
        self.assertEqual(verify.judge("n/a:upstream-no-sdk-exemplars", obs.state), "NA")

    def test_node_na_is_strict(self) -> None:
        run = make_run("node", instances=instances("node"), exemplar_storage=True)
        self.b.exemplars = [exemplar_series("inst-node-api", (self.tid, self.proc.span_id))]
        obs = verify.check_b(self.b, run, "node", "b.http_server", cache(self.b))
        rep = report()
        self.assertEqual(rep.cell("node", "b.http_server", obs), "UNEXPECTED")

    def test_blocked_and_nodata(self) -> None:
        run = make_run(exemplar_storage=False, instances=instances("go"))
        self.assertEqual(verify.check_b(self.b, run, "go", "b.http_server", cache(self.b)).state, "blocked")
        run = make_run(flags_error="x", instances=instances("go"))
        self.assertEqual(verify.check_b(self.b, run, "go", "b.http_server", cache(self.b)).state, "blocked")
        run = make_run(exemplar_storage=True)
        self.assertEqual(verify.check_b(self.b, run, "go", "b.http_server", cache(self.b)).state, "nodata")
        self.b.fail = "exemplars"
        self.assertEqual(verify.check_b(self.b, self.run, "go", "b.http_server", cache(self.b)).state, "error")


def range_series(scen: str, outcome: str, values: list[tuple[int, float]], **labels: str) -> dict:
    return {"metric": {"demo_scenario": scen, "demo_outcome": outcome, **labels},
            "values": [[t, str(v)] for t, v in values]}


def metric_series(name: str, scen: str, outcome: str, **labels: str) -> dict:
    out = {"__name__": name, "demo_scenario": scen, "demo_outcome": outcome, **labels}
    if outcome == "error":
        out.setdefault("error_type", verify.PINNED_TYPES.get(scen, "OrderRejectedError"))
    return out


class CheckCTest(unittest.TestCase):
    """DR7: names, labels, bounds, structure and increase per backend scenario."""

    def setUp(self) -> None:
        self.b = FakeBackends()
        grow = [(WSTART, 1.0), (WSTART + 300, 5.0), (WEND, 9.0)]
        for metric in ("demo_orders_processed_total", "demo_order_duration_seconds_count"):
            self.b.ranges[metric] = [range_series("ok", "ok", grow),
                                     range_series("business_error", "error", grow),
                                     range_series("db_error", "error", grow)]
        les = [str(b) for b in verify.DURATION_BOUNDS] + ["+Inf"]
        self.b.series = (
            [metric_series("demo_orders_processed_total", s, o) for s, o in
             (("ok", "ok"), ("business_error", "error"), ("db_error", "error"))]
            + [metric_series("demo_order_duration_seconds_bucket", "ok", "ok", le=le) for le in les]
            + [metric_series("demo_order_duration_seconds_sum", "ok", "ok"),
               metric_series("demo_order_duration_seconds_count", "ok", "ok")])
        self.run = make_run(instances=instances("go"))

    def test_pass(self) -> None:
        obs = verify.check_c(self.b, self.run, "go")
        self.assertEqual(obs.state, "pass", obs.detail)
        self.assertIn("ok=8", obs.detail)

    def test_series_increase(self) -> None:
        self.assertEqual(verify.series_increase([[WSTART, "3"], [WSTART + 30, "5"]], WSTART), 2)
        self.assertEqual(verify.series_increase([[WSTART, "3"], [WSTART + 30, "1"]], WSTART), 1)  # reset
        self.assertEqual(verify.series_increase([[WSTART + 60, "4"], [WSTART + 90, "6"]], WSTART), 6)  # born
        self.assertEqual(verify.series_increase([], WSTART), 0)

    def test_metric_error_type_equals_the_span_value(self) -> None:
        """DE-D9: error_type on business_error / db_error series is the pinned literal."""
        self.b.series[2]["error_type"] = "OrderRejectedError"  # db_error series with the wrong type
        obs = verify.check_c(self.b, self.run, "go")
        self.assertEqual(obs.state, "fail")
        self.assertIn("demo_orders_processed_total{demo_scenario=db_error} error_type 'OrderRejectedError' "
                      "(want OrderExistsError)", obs.detail)
        self.b.series[2]["error_type"] = "*errors.errorString"
        self.b.series.append(metric_series("demo_order_duration_seconds_count", "business_error", "error",
                                           error_type="democommon.OrderRejectedError"))
        obs = verify.check_c(self.b, self.run, "go")
        self.assertEqual(len(obs.problems), 2, obs.problems)
        self.assertIn("demo_order_duration_seconds_count{demo_scenario=business_error} error_type "
                      "'democommon.OrderRejectedError'", obs.detail)
        # An ok series carries no error_type and is not compared; the right values pass.
        self.b.series[2]["error_type"] = "OrderExistsError"
        self.b.series[-1]["error_type"] = "OrderRejectedError"
        self.assertEqual(verify.check_c(self.b, self.run, "go").state, "pass")

    def test_unhandled_series_is_unexpected(self) -> None:
        self.b.ranges["demo_orders_processed_total"].append(range_series("unhandled", "error", [(WEND, 1)]))
        obs = verify.check_c(self.b, self.run, "go")
        self.assertEqual(obs.state, "unexpected")
        self.assertEqual(verify.judge("pass", obs.state), "UNEXPECTED")

    def test_missing_scenario_and_structure(self) -> None:
        self.b.ranges["demo_orders_processed_total"] = self.b.ranges["demo_orders_processed_total"][:1]
        self.b.series = [s for s in self.b.series if s.get("le") not in ("+Inf", "2.5")]
        self.b.series.append(metric_series("demo_orders_processed_bucket", "ok", "ok"))
        self.b.series.append({"__name__": "demo_order_duration_seconds_sum", "demo_scenario": "ok"})
        obs = verify.check_c(self.b, self.run, "go")
        self.assertEqual(obs.state, "fail")
        for text in ("demo_scenario=business_error}} increase 0".replace("}}", "}"),
                     "want exactly demo_orders_processed_total", 'no le="+Inf"', "!= DE-D9",
                     "without demo_scenario/demo_outcome"):
            self.assertIn(text, obs.detail)

    def test_error_type_only_on_errors(self) -> None:
        self.b.series[0]["error_type"] = "X"  # ok series with error_type
        obs = verify.check_c(self.b, self.run, "go")
        self.assertIn("error_type present", obs.detail)
        self.b.series[0].pop("error_type")
        self.b.series[1].pop("error_type")
        self.assertIn("error_type absent", verify.check_c(self.b, self.run, "go").detail)
        self.b.series[1]["error_type"] = "X"
        self.b.series.append(metric_series("demo_order_duration_seconds_bucket", "ok", "ok", le="abc"))
        self.assertIn("non-numeric le", verify.check_c(self.b, self.run, "go").detail)

    def test_nodata_and_errors(self) -> None:
        self.assertEqual(verify.check_c(self.b, make_run(), "go").state, "nodata")
        empty = FakeBackends()
        self.assertEqual(verify.check_c(empty, self.run, "go").state, "nodata")
        self.b.fail = "range"
        self.assertEqual(verify.check_c(self.b, self.run, "go").state, "error")


def record_lines(lang: str, owner: bool = True, extra: tuple = (), server: bool = True):
    """Loki fake for check d: per fixture trace, the owning span's one ERROR record (A45),
    the helper record of each failed PostgreSQL span and, on ``unhandled``, the expected
    ERROR records on the api SERVER span (verify.SERVER_RECORDS_UNHANDLED: Python and
    Node.js the helper's A37 record, .NET Kestrel's, Go none); ``extra`` adds (trace id,
    labels). Answers trace-wide queries and span-scoped ones (``| span_id="..."``)."""
    recs = []
    for sc in verify.ERROR_SCENARIOS:
        app, name = verify.OWNER[sc]
        if server and sc == "unhandled":
            api = next(s for s in spans_of(lang, sc) if s.kind == "server" and s.service == verify.svc(lang, "api"))
            recs += [(api.trace_id, {"service_name": api.service, "span_id": api.span_id, "severity_number": "17",
                                     "exception_type": "DemoUnhandledError", "exception_stacktrace": "at x"})
                     ] * verify.SERVER_RECORDS_UNHANDLED[lang]
        for sp in spans_of(lang, sc):
            base = {"service_name": sp.service, "span_id": sp.span_id, "severity_number": "17",
                    "exception_stacktrace": "at x"}
            if owner and sp.scope == verify.DEMO_SCOPE and sp.name == name and sp.service == verify.svc(lang, app):
                recs.append((sp.trace_id, {**base, "exception_type": verify.PINNED_TYPES[sc]}))
            if sp.is_postgres() and sp.status == "error":
                recs.append((sp.trace_id, {**base, "exception_type": "PostgresException"}))
    recs.extend(extra)

    def lines(q, s, e, limit):
        tid = q.split('trace_id="', 1)[1].split('"', 1)[0] if 'trace_id="' in q else None
        sid = q.rsplit('span_id="', 1)[1].split('"', 1)[0] if 'span_id="' in q else None
        return [(dict(labels), "msg") for t, labels in recs
                if (tid is None or verify.norm_trace(t) == tid)
                and (sid is None or verify.norm_span(labels["span_id"]) == sid)]
    return lines


class CheckDTest(unittest.TestCase):
    """DR3 / DE-D11 d: owning span, gRPC, HTTP and DB span sets on the recorded smokes."""

    def setup_lang(self, lang: str, records: bool = True, load=fixture) -> FakeBackends:
        b = FakeBackends()
        for scen in verify.ERROR_SCENARIOS:
            tid = b.add_trace(load(lang, scen))
            b.search.append(((f'span.demo.scenario="{scen}"',), [{"traceID": tid.lstrip("0")}]))
        b.search.append((("span.error.type !~",), [{"spanSet": {"matched": 2}}]))
        if records:
            b.loki_lines_fn = record_lines(lang)
        return b

    def cells(self, lang: str, b: FakeBackends | None = None, out: io.StringIO | None = None) -> dict:
        b = b or self.setup_lang(lang)
        rep = report(out)
        return verify.check_d(b, make_run(lang), lang, cache(b), rep)

    def assert_recorded_pass(self, lang: str) -> None:
        """The 2026-12-10 recording (images 6d6dc21, SM10): the four cells pass and judge PASS."""
        c = self.cells(lang)
        for cell, obs in c.items():
            self.assertEqual(obs.state, "pass", (lang, cell, obs.detail))
        e = verify.load_expected()[lang]
        self.assertEqual([verify.judge(e[k]["expect"], c[k].state) for k in c], ["PASS"] * 4)

    def pre_fix(self, lang: str, records: bool = True, out: io.StringIO | None = None) -> dict:
        return self.cells(lang, self.setup_lang(lang, records, load=pre_fix_fixture), out)

    def test_go(self) -> None:
        self.assert_recorded_pass("go")
        out = io.StringIO()
        c = self.pre_fix("go", out=out)
        self.assertEqual(c["d.demo"].state, "pass", c["d.demo"].detail)
        self.assertEqual(c["d.grpc"].state, "pass", c["d.grpc"].detail)
        self.assertEqual(c["d.http"].state, "pass", c["d.http"].detail)  # D16: api SERVER error.type 500
        # Pre-A36 shape: XSAM still records exception.message there.
        self.assertEqual(c["d.db"].state, "fail")
        self.assertIn("run token", c["d.db"].detail)
        self.assertIn("exception events [['exception.message', 'exception.type']]", c["d.db"].detail)
        self.assertNotIn("db.response.status_code", c["d.db"].detail)  # D16: 23505 on the span
        self.assertEqual(len(c["d.db"].problems), 2, c["d.db"].problems)
        self.assertIn("2 worker -> api HTTP CLIENT span(s) with a connection-error", out.getvalue())
        e = verify.load_expected()["go"]
        # A36 closed (2026-11-19): telemetry shaped like the pre-A36 recording fails the run.
        self.assertEqual([verify.judge(e[k]["expect"], c[k].state) for k in c],
                         ["PASS", "PASS", "PASS", "FAIL"])

    def test_python(self) -> None:
        self.assert_recorded_pass("python")
        c = self.pre_fix("python")
        self.assertEqual(c["d.demo"].state, "pass", c["d.demo"].detail)
        self.assertEqual(c["d.grpc"].state, "fail")  # aio server records AbortError (A37)
        self.assertIn("server span carries", c["d.grpc"].detail)
        self.assertNotIn("client description", c["d.grpc"].detail)  # 'order rejected' is allowed
        self.assertEqual(c["d.http"].state, "fail")  # FastAPI exception event (A37)
        self.assertIn("exception.stacktrace", c["d.http"].detail)
        # No exception event is fine since 2026-11-19 (observability ruling, A36 review): with
        # the synthetic Loki records the cell passes; without a record it fails on the record only.
        self.assertEqual(c["d.db"].state, "pass", c["d.db"].detail)
        bare = self.cells("python", self.setup_lang("python", records=False))
        self.assertEqual(bare["d.db"].problems, [p for p in bare["d.db"].problems if "no correlated ERROR record" in p])
        self.assertTrue(bare["d.db"].problems)
        e = verify.load_expected()["python"]
        # A37 closed (2026-11-19): the pre-A37 shape of d.grpc and d.http fails the run.
        self.assertEqual([verify.judge(e[k]["expect"], c[k].state) for k in c],
                         ["PASS", "FAIL", "FAIL", "PASS"])
        self.assertEqual(verify.judge(e["d.db"]["expect"], bare["d.db"].state), "FAIL")

    def test_node(self) -> None:
        self.assert_recorded_pass("node")
        c = self.pre_fix("node")
        self.assertEqual(c["d.demo"].state, "pass", c["d.demo"].detail)
        self.assertEqual(c["d.grpc"].state, "fail")
        self.assertIn("grpc.error_message", c["d.grpc"].detail)
        self.assertEqual(c["d.http"].state, "fail")
        self.assertIn("request handler", c["d.http"].detail)  # express framework INTERNAL span
        # Pre-A36 shape: the pg event keeps exception.message, which the verifier flags.
        self.assertEqual(c["d.db"].state, "fail")
        self.assertIn("exception events [['exception.message']]", c["d.db"].detail)
        self.assertNotIn("db.response.status_code", c["d.db"].detail)  # D16: 23505 on the span
        self.assertEqual(len(c["d.db"].problems), 1, c["d.db"].problems)
        e = verify.load_expected()["node"]
        self.assertEqual([verify.judge(e[k]["expect"], c[k].state) for k in c],
                         ["PASS", "FAIL", "FAIL", "FAIL"])  # A36 and A37 closed: a regression fails

    def test_dotnet(self) -> None:
        self.assert_recorded_pass("dotnet")
        c = self.pre_fix("dotnet")
        self.assertEqual(c["d.demo"].state, "pass", c["d.demo"].detail)
        self.assertEqual(c["d.grpc"].state, "pass", c["d.grpc"].detail)
        self.assertEqual(c["d.http"].state, "fail")  # pre-C20: detail on the server span
        self.assertIn("exception.stacktrace", c["d.http"].detail)
        self.assertIn("error.type 'StaffOps.OtelLibs.Demo.DemoUnhandledError' (want 500)", c["d.http"].detail)
        self.assertEqual(c["d.db"].state, "pass", c["d.db"].detail)

    def test_missing_records_and_traces(self) -> None:
        c = self.cells("go", self.setup_lang("go", records=False))
        self.assertIn("0 ERROR records on or below demo spans, 0 at the owning span", c["d.demo"].detail)
        b = FakeBackends()
        c = self.cells("go", b)
        self.assertTrue(all(o.state == "nodata" for o in c.values()))
        b = self.setup_lang("go")
        b.fail = "search"
        self.assertTrue(all(o.state == "error" for o in self.cells("go", b).values()))

    def test_owning_span_rules(self) -> None:
        spans = spans_of("go", "business_error")
        owner = next(s for s in spans if s.name == "demo.order.process")
        owner.attrs["error.type"] = "Wrong"
        owner.events.append(("exception", {"exception.type": "X", "exception.message": "m"}))
        owner.status = "unset"
        owner.message = "amount over limit"
        b = FakeBackends()
        b.loki_lines_fn = record_lines("go")
        problems = verify._d_demo(b, make_run(), "go", "business_error", spans)
        self.assertEqual(len(problems), 4, problems)
        self.assertIn("has a status description (want empty)", problems[1])
        self.assertIn("(want none)", problems[3])
        spans = [s for s in spans if s.name != "demo.order.process"]
        self.assertIn("missing", verify._d_demo(b, make_run(), "go", "business_error", spans)[0])

    def test_all_fixture_traces_pass_d_demo(self) -> None:
        """Every language and error scenario: one record at the owning span, propagating spans clean."""
        for lang in ("go", "python", "node", "dotnet"):
            b = FakeBackends()
            b.loki_lines_fn = record_lines(lang)
            for scen in verify.ERROR_SCENARIOS:
                self.assertEqual(verify._d_demo(b, make_run(lang), lang, scen, spans_of(lang, scen)), [],
                                 f"{lang} {scen}")

    def test_owning_span_wants_no_exception_event(self) -> None:
        """A45 (DE-D8 note 2026-11-17): even a type-only event on the owning span fails."""
        for lang in ("go", "python", "node", "dotnet"):
            b = FakeBackends()
            b.loki_lines_fn = record_lines(lang)
            spans = spans_of(lang, "business_error")
            owner = next(s for s in spans if s.name == "demo.order.process")
            owner.events.append(("exception", {"exception.type": "OrderRejectedError"}))
            problems = verify._d_demo(b, make_run(lang), lang, "business_error", spans)
            self.assertEqual(problems, ["business_error: demo.order.process exception events "
                                        "[['exception.type']] (want none)"], lang)

    def test_record_type_is_pinned_in_every_language(self) -> None:
        """The record's exception_type equals the pinned literal, .NET included (DE-D8 measured the short name)."""
        for lang in ("go", "python", "node", "dotnet"):
            spans = spans_of(lang, "business_error")
            owner = next(s for s in spans if s.name == "demo.order.process")
            b = FakeBackends()
            b.loki_lines_fn = lambda *a, o=owner: [({"span_id": o.span_id, "severity_number": "17",
                                                      "exception_type": "Other", "exception_stacktrace": "s"}, "x")]
            problems = verify._d_demo(b, make_run(lang), lang, "business_error", spans)
            self.assertEqual(problems, [f"business_error: {lang} record exception_type 'Other'"], lang)
            b.loki_lines_fn = lambda *a, o=owner: [({"span_id": o.span_id, "severity_number": "17"}, "x")]
            self.assertEqual(verify._d_demo(b, make_run(lang), lang, "business_error", spans),
                             ["business_error: ERROR record without exception_stacktrace/exception_type"])

    def test_trace_record_budget(self) -> None:
        """Exactly one ERROR record per failure on or below demo spans, and it is on the owning span."""
        spans = spans_of("go", "db_error")
        tid = spans[0].trace_id
        accept = next(s for s in spans if s.name == "demo.order.accept")
        drive = next(s for s in spans if s.name == "demo.drive")
        server = next(s for s in spans if s.kind == "server" and "PlaceOrder" in s.name)
        client = next(s for s in spans if s.kind == "client" and "PlaceOrder" in s.name)
        # Not counted: the DB span's record (d.db's, in record_lines), an INFO/WARN record, and a
        # framework record on a span outside every demo span (the gRPC SERVER span, A37 debt).
        warn = (tid, {"service_name": drive.service, "span_id": drive.span_id, "severity_number": "13"})
        framework = (tid, {"service_name": server.service, "span_id": server.span_id, "severity_number": "17"})
        b = FakeBackends()
        b.loki_lines_fn = record_lines("go", extra=(warn, framework))
        self.assertEqual(verify._d_demo(b, make_run(), "go", "db_error", spans), [])
        # A second ERROR record below a demo span (the api's gRPC CLIENT span under accept) counts.
        extra = (tid, {"service_name": client.service, "span_id": client.span_id, "severity_number": "17"})
        b.loki_lines_fn = record_lines("go", extra=(extra,))
        (problem,) = verify._d_demo(b, make_run(), "go", "db_error", spans)
        self.assertIn("2 ERROR records on or below demo spans, 1 at the owning span", problem)
        self.assertIn(f"others at ['{client.service}/{client.span_id}']", problem)
        # The only record sits on a propagating span instead of the owning span.
        moved = (tid, {"service_name": accept.service, "span_id": accept.span_id, "severity_number": "17",
                       "exception_type": "OrderExistsError", "exception_stacktrace": "s"})
        b.loki_lines_fn = record_lines("go", owner=False, extra=(moved,))
        problems = verify._d_demo(b, make_run(), "go", "db_error", spans)
        self.assertIn("1 ERROR records on or below demo spans, 0 at the owning span", problems[0])
        self.assertIn("1 ERROR records at the propagating span demo.order.accept (want 0)", problems[1])
        # A record without span_id is counted and named.
        nospan = (tid, {"service_name": accept.service, "severity_number": "17"})
        b.loki_lines_fn = record_lines("go", extra=(nospan,))
        self.assertIn("no span_id", verify._d_demo(b, make_run(), "go", "db_error", spans)[0])

    def test_propagating_span_shapes(self) -> None:
        """api demo.order.accept on 422/409 and worker demo.drive: ERROR, no description,
        error.type = the HTTP status code, no exception event (DE-D8, design item 3)."""
        for scen in ("business_error", "db_error"):
            spans = spans_of("node", scen)
            accept = next(s for s in spans if s.name == "demo.order.accept")
            drive = next(s for s in spans if s.name == "demo.drive")
            accept.attrs.pop("error.type")
            accept.message = "x"
            accept.events.append(("exception", {"exception.type": "X"}))
            drive.attrs["error.type"] = "Error"
            b = FakeBackends()
            b.loki_lines_fn = record_lines("node")
            problems = verify._d_demo(b, make_run("node"), "node", scen, spans)
            code = verify.HTTP_CODES[scen]
            self.assertEqual(problems, [
                f"{scen}: demo.drive error.type 'Error' (want {code})",
                f"{scen}: demo.order.accept status error description set (want error, empty)",
                f"{scen}: demo.order.accept error.type None (want {code})",
                f"{scen}: demo.order.accept has an exception event (want none)"], scen)
        # unhandled: demo.order.accept is the owner; only demo.drive is checked as propagating.
        spans = spans_of("node", "unhandled")
        drive = next(s for s in spans if s.name == "demo.drive")
        drive.status = "unset"
        b = FakeBackends()
        b.loki_lines_fn = record_lines("node")
        self.assertEqual(verify._d_demo(b, make_run("node"), "node", "unhandled", spans),
                         ["unhandled: demo.drive status unset description empty (want error, empty)"])
        spans = [s for s in spans_of("node", "unhandled") if s.name != "demo.drive"]
        self.assertEqual(verify._d_demo(b, make_run("node"), "node", "unhandled", spans),
                         ["unhandled: propagating span demo-node-worker demo.drive missing"])

    def test_grpc_and_http_rules(self) -> None:
        spans = spans_of("go", "business_error")
        client = next(s for s in spans if s.kind == "client" and "PlaceOrder" in s.name)
        client.message = "detail rej-x"
        client.status = "unset"
        server = next(s for s in spans if s.kind == "server" and "PlaceOrder" in s.name)
        server.status = "error"
        problems = verify._d_grpc("go", "business_error", spans)
        self.assertEqual(len(problems), 3, problems)
        self.assertEqual(len(verify._d_grpc("go", "business_error", [])), 2)
        api_server = next(s for s in spans if s.kind == "server" and s.service.endswith("api"))
        api_server.status = "error"
        worker = next(s for s in spans if s.kind == "client" and "http.request.method" in s.attrs)
        worker.attrs["error.type"] = "500"
        b, run = FakeBackends(), make_run()
        problems = verify._d_http(b, run, "go", "business_error", spans)
        self.assertEqual(len(problems), 2, problems)
        self.assertEqual(verify._d_http(b, run, "go", "business_error", []),
                         ["business_error: api SERVER span missing"])
        no_worker = [s for s in spans if s is not worker]
        self.assertIn("worker HTTP CLIENT span missing",
                      " ".join(verify._d_http(b, run, "go", "db_error", no_worker)))
        unh = spans_of("go", "unhandled")
        next(s for s in unh if s.kind == "server").status = "unset"
        self.assertIn("api SERVER status unset", verify._d_http(b, run, "go", "unhandled", unh)[0])
        unh = spans_of("go", "unhandled")  # fresh copy: the recorded span has error.type 500 (D16)
        server = next(s for s in unh if s.kind == "server" and s.service.endswith("api"))
        self.assertEqual(verify._d_http(b, run, "go", "unhandled", unh), [])
        server.attrs.pop("error.type")
        self.assertIn("unhandled: api SERVER error.type None (want 500)",
                      verify._d_http(b, run, "go", "unhandled", unh))

    def test_unhandled_server_records(self) -> None:
        """DE11 (2026-11-27): exactly the expected ERROR records on the api SERVER / framework
        spans on ``unhandled``: Python and Node.js 1 (A37 record), Go 0, .NET 2 (DE23, 2026-11-30:
        the helper record from dotnet C20 plus Kestrel's, measured on k8s01, image 8d01d10)."""
        self.assertEqual(verify.SERVER_RECORDS_UNHANDLED, {"go": 0, "python": 1, "node": 1, "dotnet": 2})
        for lang in verify.LANGS:
            spans = spans_of(lang, "unhandled")
            server = next(s for s in spans if s.kind == "server" and s.service == verify.svc(lang, "api"))
            want = verify.SERVER_RECORDS_UNHANDLED[lang]
            for n in (want, want + 1, max(0, want - 1)):
                rec = {"service_name": server.service, "span_id": server.span_id, "severity_number": "17"}
                b = FakeBackends()
                b.loki_lines_fn = lambda q, s, e, limit, n=n, rec=rec: [(dict(rec), "x")] * n
                sleeps: list = []
                got = [p for p in verify._d_http(b, make_run(lang), lang, "unhandled", spans,
                                                 sleep=sleeps.append)
                       if "ERROR records on the api SERVER" in p]
                # Below the expected count the read is retried once after RETRY_DELAY (L3).
                self.assertEqual(sleeps, [verify.RETRY_DELAY] if n < want else [], (lang, n))
                self.assertEqual(got, [] if n == want else
                                 [f"unhandled: {n} ERROR records on the api SERVER / framework spans (want {want})"],
                                 (lang, n))
        # A record on a framework span below the SERVER span counts (Node.js express handler);
        # an INFO record and a record on another span do not.
        spans = spans_of("node", "unhandled")
        handler = next(s for s in spans if s.name.startswith("request handler"))
        worker = next(s for s in spans if s.service == verify.svc("node", "worker"))
        b = FakeBackends()
        b.loki_lines_fn = lambda *a: [({"span_id": handler.span_id, "severity_number": "17"}, "x"),
                                      ({"span_id": handler.span_id, "severity_number": "9"}, "x"),
                                      ({"span_id": worker.span_id, "severity_number": "17"}, "x")]
        self.assertFalse([p for p in verify._d_http(b, make_run("node"), "node", "unhandled", spans,
                                                    sleep=no_sleep)
                          if "ERROR records on the api SERVER" in p])
        # A record that arrives late is found by the retry.
        server = next(s for s in spans if s.kind == "server" and s.service == verify.svc("node", "api"))
        reads: list = []

        def late(*a):
            reads.append(1)
            return [] if len(reads) == 1 else [({"span_id": server.span_id, "severity_number": "17"}, "x")]
        b = FakeBackends()
        b.loki_lines_fn = late
        self.assertFalse([p for p in verify._d_http(b, make_run("node"), "node", "unhandled", spans,
                                                    sleep=no_sleep)
                          if "ERROR records on the api SERVER" in p])
        self.assertEqual(len(reads), 2)

    def test_db_rules(self) -> None:
        b = FakeBackends()
        self.assertEqual(verify._d_db(b, make_run(), "go", []),
                         ["db_error: no PostgreSQL CLIENT span with status error"])
        spans = spans_of("dotnet", "db_error")
        db = next(s for s in spans if s.is_postgres() and s.status == "error")
        db.message = "x"
        problems = verify._d_db(b, make_run("dotnet"), "dotnet", spans)
        self.assertTrue(any("status description" in p for p in problems))
        self.assertTrue(any("no correlated ERROR record" in p for p in problems))
        # Exception events (ruling 2026-11-19): none or one type-only event passes; two, or one
        # with any other attribute, fail.
        db.message = ""
        for events, bad in (([], False), ([("exception", {"exception.type": "T"})], False),
                            ([("exception", {"exception.type": "T"})] * 2, True),
                            ([("exception", {"exception.type": "T", "exception.message": "m"})], True)):
            db.events = events
            got = [p for p in verify._d_db(b, make_run("dotnet"), "dotnet", spans) if "exception events" in p]
            self.assertEqual(bool(got), bad, (events, got))

    def test_span_sets(self) -> None:
        sets = {}
        for scen in verify.ERROR_SCENARIOS:
            for s in spans_of("node", scen):
                sets.setdefault(verify.span_set_d(s, "node"), set()).add(s.name)
        self.assertIn("demo.order.process", sets["d.demo"])
        self.assertIn("demo.v1.OrderService/PlaceOrder", sets["d.grpc"])
        self.assertIn("request handler - /orders", sets["d.http"])
        self.assertIn("POST", sets["d.http"])
        self.assertIn("INSERT orders", sets["d.db"])  # A57: {operation} {table}
        self.assertIn("GET", sets[None])  # Redis command spans are in no d span set


class FixtureProvenanceTest(unittest.TestCase):
    def test_every_fixture_batch_carries_the_fixture_image(self):
        """DE25 (2026-12-02): a recording that mixes in traces of an older image fails here."""
        for lang in verify.LANGS:
            for scen in ("ok", *verify.ERROR_SCENARIOS):
                batches = fixture(lang, scen)["batches"]
                self.assertTrue(batches, (lang, scen))
                for batch in batches:
                    res = verify._attrs(batch["resource"]["attributes"])
                    self.assertEqual(res.get("service.version"), FIXTURE_IMAGE, (lang, scen, res.get("service.name")))


class CheckETest(unittest.TestCase):
    """DR8: the expected `ok` trace and the service-graph edge rules."""

    def test_ok_traces_match(self) -> None:
        for lang in ("go", "python", "node", "dotnet"):
            self.assertEqual(verify.match_ok_trace(leg_spans(lang), lang), [], lang)

    def test_pre_leg_ok_trace_misses_exactly_the_leg_items(self) -> None:
        # MX20: an ok trace of the images before the leg lacks items 14-20 and nothing else.
        for lang in ("go", "python", "node", "dotnet"):
            self.assertEqual(verify.match_ok_trace(spans_of(lang, "ok"), lang),
                             [f"{n} {verify.OK_TRACE_ITEMS[n]}" for n in range(14, 21)], lang)
        self.assertEqual(len(verify.OK_TRACE_ITEMS), 20)

    def test_worker_client_span_must_be_named_post(self) -> None:
        # DE24 (after A58): item 2 accepts "POST" only, Go included; otelhttp's
        # default "HTTP POST" no longer matches.
        for lang in ("go", "python", "node", "dotnet"):
            spans = spans_of(lang, "ok")
            client = [s for s in spans if s.kind == "client" and s.name == "POST"]
            self.assertEqual(len(client), 1, lang)
            client[0].name = "HTTP POST"
            self.assertEqual(verify.match_ok_trace(spans, lang)[0], "2 worker HTTP CLIENT", lang)

    def test_consumer_link_and_parent_required(self) -> None:
        spans = leg_spans("go")
        cons = next(s for s in spans if s.kind == "consumer" and s.mq_system() == "redis")
        cons.links = []
        self.assertEqual(verify.match_ok_trace(spans, "go"),
                         ["12 CONSUMER (parent = link = PRODUCER)", "13 Redis XACK"])
        spans = leg_spans("go")
        spans = [s for s in spans if s.name != "demo.drive"]
        self.assertEqual(len(verify.match_ok_trace(spans, "go")), 20)
        spans = [s for s in leg_spans("go") if s.name != "send demo:go:orders"]
        self.assertIn("10 PRODUCER send", verify.match_ok_trace(spans, "go"))

    def test_producer_is_picked_by_messaging_system_name(self) -> None:
        # semconv-v1.45 SM10 (2026-12-10): item 10 keys on messaging.system.name; the old
        # messaging.system alone is not enough, and its absence does not matter.
        spans = leg_spans("go")
        prod = next(s for s in spans if s.name == "send demo:go:orders")
        self.assertEqual((prod.attrs.get("messaging.system.name"), prod.attrs.get("messaging.system")),
                         ("redis", "redis"))
        del prod.attrs["messaging.system.name"]
        self.assertIn("10 PRODUCER send", verify.match_ok_trace(spans, "go"))
        spans = leg_spans("go")
        prod = next(s for s in spans if s.name == "send demo:go:orders")
        del prod.attrs["messaging.system"]
        self.assertEqual(verify.match_ok_trace(spans, "go"), [])
        # MX20: the Redis CONSUMER is picked by messaging.system.name=redis too.
        spans = leg_spans("go")
        cons = next(s for s in spans if s.name == "process demo:go:orders")
        cons.attrs["messaging.system.name"] = "kafka"
        self.assertEqual(verify.match_ok_trace(spans, "go"),
                         ["12 CONSUMER (parent = link = PRODUCER)", "13 Redis XACK"])

    def test_check_e_trace(self) -> None:
        b = FakeBackends()
        tid = b.add_trace(leg_fixture("node"))
        start = str((WEND - 60) * 10**9)
        b.search.append((('name="demo.drive"',), [{"traceID": tid, "startTimeUnixNano": start}]))
        obs = verify.check_e_trace(b, make_run("node"), "node", cache(b))
        self.assertEqual(obs.state, "pass", obs.detail)
        self.assertIn("matches the 20 expected items", obs.detail)
        b.traces[tid] = fixture("node", "ok")  # before the leg
        obs = verify.check_e_trace(b, make_run("node"), "node", cache(b))
        self.assertEqual(obs.state, "fail")
        self.assertIn("missing 14 Kafka PRODUCER send", obs.problems)
        b.traces[tid] = {"batches": []}
        self.assertEqual(verify.check_e_trace(b, make_run("node"), "node", cache(b)).state, "fail")
        b.search[0] = (('name="demo.drive"',), [{"traceID": tid, "startTimeUnixNano": str(NOW * 10**9)}])
        self.assertEqual(verify.check_e_trace(b, make_run("node"), "node", cache(b)).state, "nodata")
        b.fail = "search"
        self.assertEqual(verify.check_e_trace(b, make_run("node"), "node", cache(b)).state, "error")

    def edges(self, *rows: tuple[str, str, str, str, float]) -> FakeBackends:
        b = FakeBackends()
        vec = []
        for client, server, ctype, failed, value in rows:
            metric = {"client": client, "server": server, "failed": failed}
            if ctype:
                metric["connection_type"] = ctype
            vec.append({"metric": metric, "value": [WEND, str(value)]})
        b.prom_vec.append(("traces_service_graph_request_total", vec))
        b.search.append((("link:spanID != nil",), [{"traceID": "a"}] * 120))  # >= 0.8 x 126 per hop (MX20)
        return b

    def test_edges(self) -> None:
        good = [("demo-node-worker", "demo-node-api", "", "false", 126), ("demo-node-worker", "demo-node-api", "", "true", 54),
                ("demo-node-api", "demo-node-backend", "", "false", 126),
                ("demo-node-api", "demo-node-worker", "messaging_system", "false", 360),
                ("demo-node-backend", "demo_node", "database", "false", 300),
                ("demo-node-backend", "demo_mongo_node", "database", "false", 250),
                ("demo-node-api", "redis", "virtual_node", "false", 10)]
        out = io.StringIO()
        res = verify.check_e_edges(self.edges(*good), make_run("node"), "node", report(out))
        self.assertEqual(res["e.edges"].state, "pass", res["e.edges"].detail)
        self.assertIn("failed share 0.30", res["e.edges"].detail)
        self.assertEqual(res["e.edge.db"].state, "pass")
        self.assertIn("redis[virtual_node]=10.0", out.getvalue())
        bad = [("demo-go-api", "demo-go-worker", "messaging_system", "false", 50),
               ("demo-go-backend", "postgresql", "virtual_node", "false", 300)]
        res = verify.check_e_edges(self.edges(*bad), make_run("go"), "go", report())
        self.assertEqual(res["e.edges"].state, "fail")
        self.assertIn("worker -> api edge (no connection_type) has no requests", res["e.edges"].detail)
        self.assertIn("50.0 < 2.4 x 126.0", res["e.edges"].detail)
        self.assertEqual(res["e.edge.db"].state, "fail")
        self.assertIn("postgresql[virtual_node]", res["e.edge.db"].detail)
        res = verify.check_e_edges(self.edges(), make_run("go"), "go", report())
        self.assertEqual(res["e.edge.db"].state, "nodata")

    def test_edge_errors(self) -> None:
        b = self.edges()
        b.fail = "prom"
        self.assertTrue(all(o.state == "error" for o in verify.check_e_edges(b, make_run(), "go", report()).values()))
        b = self.edges(("demo-go-worker", "demo-go-api", "", "false", 1))
        b.search = []
        res = verify.check_e_edges(b, make_run(), "go", report())
        self.assertIn("no redis CONSUMER span with a link", res["e.edges"].detail)

    def test_dropped_spans_info(self) -> None:
        b = FakeBackends()
        b.prom_vec.append(("servicegraph_dropped", [{"metric": {}, "value": [WEND, "3"]}]))
        out = io.StringIO()
        verify.servicegraph_dropped(b, make_run(), report(out))
        self.assertIn("dropped spans in the window 3", out.getvalue())
        verify.servicegraph_dropped(FakeBackends(), make_run(), report(out))
        self.assertIn("dropped spans in the window unmeasured", out.getvalue())
        b.fail = "prom"
        verify.servicegraph_dropped(b, make_run(), report(out))
        self.assertIn("unreadable", out.getvalue())


class HygieneTest(unittest.TestCase):
    """DR12: anchored token, paging without a silent cap, span sets, Loki line + metadata."""

    SECRET = "ab" * 24  # 48 hex characters, the shape of a generated password

    def test_patterns(self) -> None:
        self.assertEqual(verify.scan_secret(f"x-{self.SECRET}-y"), ["hex48"])
        self.assertEqual(verify.scan_secret(self.SECRET), ["hex48"])
        self.assertEqual(verify.scan_secret(self.SECRET + "a"), [])  # 49 hex: not anchored
        self.assertEqual(verify.scan_secret("PassWord=x"), ["password="])
        self.assertEqual(verify.scan_secret("postgres://u:p@h/db"), ["userinfo"])
        self.assertEqual(verify.scan_secret("http://h/db"), [])

    def test_scan_intervals_window_plus_startup(self) -> None:
        # DE-D11 M7 (owner 2026-11-18): run window + STARTUP_SCAN after each pod start.
        old = WSTART - 14 * 3600
        self.assertEqual(verify.scan_intervals([old, old + 100], WSTART, WEND),
                         [(old, old + 100 + verify.STARTUP_SCAN), (WSTART, WEND)])
        # A start inside the window or touching it merges; one after window_end is dropped.
        self.assertEqual(verify.scan_intervals([WSTART - 200, WEND + 5], WSTART, WEND),
                         [(WSTART - 200, WEND)])
        self.assertEqual(verify.scan_intervals([], WSTART, WEND), [(WSTART, WEND)])
        touch = WSTART - verify.STARTUP_SCAN
        self.assertEqual(verify.scan_intervals([touch], WSTART, WEND), [(touch, WEND)])
        self.assertEqual(verify.scan_intervals([touch - 1], WSTART, WEND),
                         [(touch - 1, WSTART - 1), (WSTART, WEND)])
        self.assertEqual(verify.scan_intervals([WEND], WSTART, WEND), [(WSTART, WEND)])

    def test_g_scan_bounded_to_intervals(self) -> None:
        # A pod 14 h old: no Tempo search or Loki query spans the hours between its
        # first minutes and the run window.
        old = WSTART - 14 * 3600
        b = FakeBackends()
        spans: list[tuple[int, int]] = []

        def rec(s, e, limit):
            spans.append((s, e))
            return []
        b.search.append((("resource.otel_libs.run",), rec))
        verify.check_g(b, make_run(pods={"go": [("demo-go-api-1-x", old)]}, latest_starts=[old]),
                       "go", cache(b), {})
        # The three server-side token searches keep the full range (one search each, up
        # to 1000 traces fetched per search); every listing search is bounded.
        self.assertEqual(spans.count((old, WEND)), 3)
        self.assertEqual(sorted(set(spans) - {(old, WEND)}), [(old, old + verify.STARTUP_SCAN), (WSTART, WEND)])
        loki: list[tuple[int, int]] = []

        def lines(q, s, e, limit):
            loki.append((s, e))
            return []
        b.loki_lines_fn = lines
        verify.loki_hygiene(b, make_run(pods={"go": [("demo-go-api-1-x", old)]}))
        self.assertEqual(sorted(loki), [(old, old + verify.STARTUP_SCAN), (WSTART, WEND)])
        # A later container start of the pod adds its own interval.
        spans.clear()
        verify.check_g(b, make_run(pods={"go": [("demo-go-api-1-x", old)]}, latest_starts=[old + 3600]),
                       "go", cache(b), {})
        self.assertEqual(sorted(set(spans) - {(old, WEND)}),
                         [(old, old + verify.STARTUP_SCAN), (old + 3600, old + 3600 + verify.STARTUP_SCAN),
                          (WSTART, WEND)])

    def test_g_startup_roots_are_scanned(self) -> None:
        # The old connection-time guarantee: a root found only in a pod's first minutes
        # is fetched and scanned.
        old = WSTART - 14 * 3600
        b = FakeBackends()
        data = fixture("go", "ok")
        data["batches"][0]["scopeSpans"][0]["spans"][0]["attributes"].append(
            {"key": "db.connection_string", "value": {"stringValue": "password=x"}})
        tid = b.add_trace(data)
        b.search.append((("resource.otel_libs.run",),
                         lambda s, e, limit: [{"traceID": tid}] if (s, e) == (old, old + verify.STARTUP_SCAN) else []))
        c = verify.check_g(b, make_run(pods={"go": [("demo-go-api-1-x", old)]}), "go", cache(b), {})
        self.assertEqual(c["g.secret"].state, "fail")
        self.assertIn("password=", c["g.secret"].detail)

    def test_tempo_page_splits_and_caps(self) -> None:
        b = FakeBackends()

        def dense(start, end, limit):
            n = min(limit, (end - start) // 12)
            return [{"traceID": f"{start + i:032x}"} for i in range(n)]
        b.search.append(((), dense))
        traces, capped = verify.tempo_page(b, "{}", 0, 400, limit=10, min_slice=100)
        self.assertFalse(capped)
        self.assertEqual(len(traces), 32)  # 4 slices of 100 s, 8 traces each
        _, capped = verify.tempo_page(b, "{}", 0, 400, limit=10, min_slice=200)
        self.assertTrue(capped)

    def test_loki_page(self) -> None:
        b = FakeBackends()
        b.loki_lines_fn = lambda q, s, e, limit: [({}, "l")] * min(limit, max(0, (e - s) // 12))
        lines, capped = verify.loki_page(b, "{}", 0, 400, limit=10, min_slice=100)
        self.assertFalse(capped)
        self.assertEqual(len(lines), 32)
        _, capped = verify.loki_page(b, "{}", 0, 400, limit=10, min_slice=200)
        self.assertTrue(capped)

    def run_g(self, lang: str, scen: str, loki: dict | None = None, polls: int = 0, load=fixture) -> dict:
        b = FakeBackends()
        tid = b.add_trace(load(lang, scen))
        listed = [{"traceID": tid, "rootTraceName": "demo.drive"}]
        listed += [{"traceID": f"{i + 1:032x}", "rootTraceName": "XREADGROUP"} for i in range(polls)]
        b.search.append((("connect",), []))
        # The server-side token searches answer what Tempo would: the trace when one of its
        # status messages / exception events / query texts holds a run token (code review M1:
        # a server hit the client-side scan does not confirm is a problem).
        tokens = verify.run_tokens(RUNS.get(lang, "r1"))
        spans = verify.parse_trace(load(lang, scen))

        def holds(values) -> list:
            return [{"traceID": tid}] if any(t in v for v in values for t in tokens) else []
        b.search.append((("statusMessage",), holds(s.message for s in spans)))
        b.search.append((("event.exception.message",),
                         holds(a.get("exception.message", "") for s in spans for _, a in s.events)))
        b.search.append((("span.db.query.text",), holds(s.attrs.get("db.query.text", "") for s in spans)))
        b.search.append(((), listed))
        run = make_run(lang, pods={lang: [(f"demo-{lang}-api-1", WSTART - 600)]})
        self.b = b
        return verify.check_g(b, run, lang, cache(b), loki or {})

    def test_go_db_error_sentinel_db(self) -> None:
        recorded = self.run_g("go", "db_error")
        self.assertEqual(recorded["g.sentinel.db"].state, "pass", recorded["g.sentinel.db"].detail)
        c = self.run_g("go", "db_error", load=pre_fix_fixture)  # pre-A36 shape
        self.assertEqual(c["g.secret"].state, "pass", c["g.secret"].detail)
        self.assertEqual(c["g.sentinel.db"].state, "fail")
        db = next(s for s in spans_of("go", "db_error") if s.is_postgres() and s.status == "error")
        self.assertIn(f"run token in client span {db.span_id} event exception.exception.message",
                      c["g.sentinel.db"].detail)
        self.assertNotIn(db.name, c["g.sentinel.db"].detail)  # never the span name
        self.assertNotIn(f"dup-{RUNS['go']}", c["g.sentinel.db"].detail)  # labels only, never values
        self.assertEqual(c["g.sentinel.app"].state, "pass", c["g.sentinel.app"].detail)

    def test_node_unhandled_sentinel_app(self) -> None:
        recorded = self.run_g("node", "unhandled")
        self.assertEqual(recorded["g.sentinel.app"].state, "pass", recorded["g.sentinel.app"].detail)
        c = self.run_g("node", "unhandled", load=pre_fix_fixture)  # pre-A37 shape
        self.assertEqual(c["g.sentinel.app"].state, "fail")
        self.assertEqual(len(c["g.sentinel.app"].problems), 3)  # one problem per hit
        self.assertNotIn("request handler", c["g.sentinel.app"].detail)
        self.assertEqual(c["g.sentinel.db"].state, "nodata")  # no DB span in that trace

    def test_every_listed_root_is_scanned(self) -> None:
        # DE11 (2026-11-27): no XREADGROUP poll-root sample any more (the workers never
        # trace the poll); a root named XREADGROUP is scanned like any other.
        c = self.run_g("dotnet", "ok", polls=120)
        fetched = [x for x in self.b.calls if x[0] == "trace"]
        self.assertEqual(len(fetched), 1 + 120)
        self.assertNotIn("poll roots", c["g.secret"].detail)
        self.assertIn("listed traces not fetchable", c["g.secret"].detail)  # the fake ids

    def test_sentinel_search_capped(self) -> None:
        b = FakeBackends()
        tid = b.add_trace(fixture("go", "ok"))
        b.search.append((("event.exception.message",),
                         lambda s, e, limit: [{"traceID": tid}] * limit))
        b.search.append(((), [{"traceID": tid}]))
        c = verify.check_g(b, make_run("go", pods={"go": [("demo-go-api-1", WSTART - 600)]}),
                           "go", cache(b), {})
        self.assertIn(f"event={verify.SENTINEL_SEARCH_LIMIT} (capped at the limit)", c["g.secret"].detail)
        self.assertIn("status=1 ", c["g.secret"].detail)  # below the limit: a plain count
        self.assertEqual(c["g.secret"].state, "pass", c["g.secret"].detail)  # reported, not a problem

    def test_loki_hits_and_caps(self) -> None:
        c = self.run_g("dotnet", "ok", loki={"dotnet": ["hex48 in Loki field x of pod p"],
                                             "*": ["hex48 in a Loki line of pod demo-redis-0"]})
        self.assertEqual(c["g.secret"].state, "fail")
        self.assertIn("Loki hits 2", c["g.secret"].detail)
        secret = spans_of("dotnet", "ok")
        b = FakeBackends()
        data = fixture("dotnet", "ok")
        data["batches"][0]["scopeSpans"][0]["spans"][0]["attributes"].append(
            {"key": "db.connection_string", "value": {"stringValue": f"Password={self.SECRET}"}})
        tid = b.add_trace(data)
        b.search.append(((), [{"traceID": tid}]))
        svc = secret[0].service
        lang = svc.split("-")[1]
        c = verify.check_g(b, make_run(lang, pods={lang: [("p", WSTART)]}), lang, cache(b), {})
        self.assertEqual(c["g.secret"].state, "fail")
        self.assertIn("hex48", c["g.secret"].detail)
        self.assertIn("password=", c["g.secret"].detail)
        self.assertNotIn(self.SECRET, c["g.secret"].detail)

    def test_capped_unresolved_nodata_errors(self) -> None:
        b = FakeBackends()
        b.search.append(((), lambda s, e, limit: [{"traceID": f"{i:032x}"} for i in range(limit)]))
        c = verify.check_g(b, make_run(pods={"go": [("p", WEND - 30)]}), "go", cache(b), {})
        self.assertIn("still hit", c["g.secret"].detail)
        self.assertIn("not fetchable", c["g.secret"].detail)
        self.assertEqual(verify.check_g(b, make_run(), "go", cache(b), {})["g.secret"].state, "nodata")
        self.assertEqual(verify.check_g(b, make_run(pods_error="x"), "go", cache(b), {})["g.secret"].state, "error")
        b.fail = "search"
        self.assertEqual(verify.check_g(b, make_run(pods={"go": [("p", WSTART)]}), "go", cache(b), {})
                         ["g.sentinel.db"].state, "error")

    def test_loki_hygiene(self) -> None:
        b = FakeBackends()
        seen: list = []

        def lines(q, s, e, limit):
            seen.append(q)
            return [({"k8s_pod_name": "demo-go-api-7d9-abc", "exception_message": f"x {self.SECRET}"}, "ok"),
                    ({"k8s_pod_name": "demo-postgres-0"}, f"conn postgres://u:{self.SECRET}@h"),
                    ({"k8s_pod_name": "demo-node-worker-1-x"}, "clean")]
        b.loki_lines_fn = lines
        run = make_run(pods={"go": [("demo-go-api-7d9-abc", WSTART)], "node": [("demo-node-worker-1-x", WSTART)]})
        hits, err = verify.loki_hygiene(b, run)
        self.assertEqual(err, "")
        self.assertEqual(hits["go"], ["hex48 in Loki field exception_message of pod demo-go-api-7d9-abc"])
        self.assertEqual(sorted(hits["*"]), ["hex48 in a Loki line of pod demo-postgres-0",
                                             "userinfo in a Loki line of pod demo-postgres-0"])
        self.assertNotIn("node", hits)
        self.assertIn('k8s_pod_name=~"demo-go-api-7d9-abc|demo-node-worker-1-x|demo-postgres-.*|demo-redis-.*|'
                      'demo-kafka-.*|demo-rabbitmq-.*|demo-mongo-.*"',
                      seen[0])
        self.assertEqual(verify.loki_hygiene(b, make_run()), ({}, ""))
        b.fail = "loki"
        self.assertEqual(verify.loki_hygiene(b, run)[0], {})
        b.fail = ""
        b.loki_lines_fn = lambda q, s, e, limit: [({"k8s_pod_name": "x"}, "")] * limit
        run.window_end = run.window_start + 30
        self.assertIn("still hit", verify.loki_hygiene(b, run)[0]["*"][0])


def report_text(b: FakeBackends, pod: dict) -> str:
    out = io.StringIO()
    verify.demo_preflight(b, "k8s01", make_run(window_start=990), report(out),
                          kubectl=lambda c, a: {"items": [pod]})
    return out.getvalue()


def pods_json(*items: tuple[str, str]) -> dict:
    return {"items": [{"metadata": {"name": n}, "status": {"startTime": t}} for n, t in items]}


class PreflightAndDriverTest(unittest.TestCase):
    def test_preflight(self) -> None:
        b = FakeBackends()
        b.prom_vec.append(("exemplars_in_storage", [{"metric": {}, "value": [NOW, "100000"]}]))
        b.prom_vec.append(("target_info", [
            {"metric": {"service_name": "demo-go-api", "job": "dev-otel-libs/demo-go-api", "instance": "i1"}},
            {"metric": {"service_name": "other", "job": "x", "instance": "i2"}}]))
        b.runtime = {"startTime": "2026-11-16T14:14:31.4Z"}
        out = io.StringIO()
        rep = report(out)
        run = make_run(window_start=1000)
        calls = []

        def kubectl(ctx, args):
            calls.append((ctx, args))
            return pods_json(("demo-go-api-5f-abc", "1970-01-01T00:00:10Z"), ("unrelated", ""))
        verify.demo_preflight(b, "k8s01", run, rep, kubectl=kubectl)
        self.assertTrue(run.exemplar_storage)
        self.assertEqual(run.instances, {("go", "api"): {("dev-otel-libs/demo-go-api", "i1")}})
        self.assertEqual(run.pods["go"][0][0], "demo-go-api-5f-abc")
        self.assertEqual(calls, [
            ("k8s01", ["deployments", "-n", "dev-otel-libs", "-l", f"otel-libs/run={RUNS['go']},otel-libs/lang"]),
            ("k8s01", ["pods", "-n", "dev-otel-libs", "-l", f"otel-libs/run={RUNS['go']}"]),
            ("k8s01", ["pods", "-n", "dev-otel-libs", "-l", "app.kubernetes.io/name in (demo-postgres,"
                       "demo-redis,demo-kafka,demo-rabbitmq,demo-mongo)"])])
        text = out.getvalue()
        self.assertIn("2 per app = the app's SDK target_info + the gateway span-metrics target_info", text)
        self.assertIn("OTEL_METRICS_EXEMPLAR_FILTER unset in", text)
        self.assertIn("inside the window", text)
        self.assertIn("(full: old exemplars are evicted)", text)
        self.assertFalse(rep.failed())

    def test_startup_race_blocks(self) -> None:
        # DE-D11 r3.6: the window must start >= 60 s after the youngest app pod start;
        # a container restart (running.startedAt) counts as a start.
        pod = {"metadata": {"name": "demo-go-api-5f-abc"},
               "status": {"startTime": "1970-01-01T00:00:10Z", "containerStatuses": [
                   {"state": {"running": {"startedAt": "1970-01-01T00:16:00Z"}}}]}}
        self.assertEqual(verify.pod_start(pod), 960)
        self.assertIsNone(verify.pod_start({"status": {}}))
        for start, blocked in ((1000, True), (1020, False)):
            out = io.StringIO()
            rep = report(out)
            verify.demo_preflight(FakeBackends(), "k8s01", make_run(window_start=start), rep,
                                  kubectl=lambda c, a: {"items": [pod]})
            self.assertEqual(rep.failed(), blocked, out.getvalue())
        out = io.StringIO()
        rep = report(out)
        verify.demo_preflight(FakeBackends(), "k8s01", make_run(window_start=0), rep,
                              kubectl=lambda c, a: pods_json(("demo-go-api-5f-abc", "")))
        self.assertFalse(rep.failed())  # unknown start time: no startup check
        self.assertIn("startup race", report_text(FakeBackends(), pod))

    def test_preflight_blocked_and_errors(self) -> None:
        b = FakeBackends()
        b.flags = {"enable-feature": "native-histograms"}
        rep = report()
        run = make_run()
        verify.demo_preflight(b, "k8s01", run, rep, kubectl=lambda c, a: {"items": []})
        self.assertFalse(run.exemplar_storage)
        self.assertTrue(rep.failed())
        b.fail = "prom"  # target_info + gauge
        b.flags = {"enable-feature": "exemplar-storage"}
        run = make_run()

        def broken(ctx, args):
            raise verify.QueryError("no access")
        out = io.StringIO()
        verify.demo_preflight(b, "k8s01", run, report(out), kubectl=broken)
        self.assertEqual((run.pods_error, bool(run.target_error)), ("no access", True))
        b.fail = "status"
        run = make_run()
        rep = report()
        verify.demo_preflight(b, "k8s01", run, rep, kubectl=lambda c, a: {"items": []})
        self.assertTrue(run.flags_error)
        self.assertTrue(rep.failed())

    def test_timestamps(self) -> None:
        self.assertEqual(verify._ts("1970-01-01T00:00:10Z"), 10)
        self.assertEqual(verify._ts("1970-01-01T00:00:10.5Z"), 10)
        self.assertEqual(verify._ts("1970-01-01T00:00:10.123456789Z"), 10)
        self.assertIsNone(verify._ts(""))
        self.assertIsNone(verify._ts("yesterday"))

    def test_verify_demo_end_to_end_on_empty_backends(self) -> None:
        b = FakeBackends()
        out = io.StringIO()
        rep = report(out)
        run = make_run(langs=["go", "node"])
        run.langs = ["go", "node"]
        verify.verify_demo(b, "k8s01", run, rep, cache=cache(b), kubectl=lambda c, a: {"items": []})
        rep.matrix(run.langs)
        self.assertEqual(len(rep.cells), 2 * len(verify.DEMO_CELLS))
        # requires_series: a Node.js b cell without its metric series is FAIL, not NA.
        self.assertEqual(rep.cells[("node", "b.http_server")], "FAIL")
        self.assertEqual(rep.cells[("go", "a")], "FAIL")              # minimums: empty is FAIL
        self.assertEqual(rep.cells[("go", "d.db")], "FAIL")           # xfail without data is FAIL
        self.assertTrue(rep.failed())
        dry = report()
        verify.verify_demo(b, "k8s01", make_run(), dry, kubectl=lambda c, a: {"items": []}, dry_run=True)
        self.assertEqual(dry.cells, {})
        b.fail = "loki"
        rep = report()
        verify.verify_demo(b, "k8s01", make_run(pods={"go": [("demo-go-api-x", WSTART)]}), rep,
                           cache=cache(b), kubectl=lambda c, a: pods_json(("demo-go-api-x", "")))
        self.assertEqual(rep.cells[("go", "g.secret")], "FAIL")

    def test_cli_usage_errors(self) -> None:
        err = io.StringIO()
        orig = sys.stderr
        sys.stderr = err
        try:
            self.assertEqual(verify.main(["demo", "--run", "x", "--settle", "60"]), 2)
            self.assertEqual(verify.main(["demo", "--run", "x", "--window", "0"]), 2)
            self.assertEqual(verify.main(["demo", "--run", "x", "--expected", "/nonexistent.json"]), 2)
        finally:
            sys.stderr = orig
        self.assertIn("at least 120s", err.getvalue())


class ClientTest(unittest.TestCase):
    """The Prometheus query_range / exemplar / status clients, Loki instant query and the
    read-only kubectl get -o json wrapper (shared with soak K1, K-D3)."""

    def proc(self, stdout: str, code: int = 0, stderr: str = "") -> mock.Mock:
        return mock.Mock(returncode=code, stdout=stdout, stderr=stderr)

    def backends(self) -> verify.Backends:
        return verify.Backends("k8s01", "monitoring", "tempo:3200", "loki:3100", "kps-prometheus:9090")

    def test_prometheus_and_loki_clients(self) -> None:
        b = self.backends()
        ok = json.dumps({"status": "success", "data": {"resultType": "matrix", "result": [{"metric": {}}]}})
        with mock.patch.object(verify.subprocess, "run", return_value=self.proc(ok)) as run:
            self.assertEqual(b.prom_query_range("up", 1, 2, 30), [{"metric": {}}])
            argv = run.call_args.args[0]
            self.assertEqual(argv[:5], ["kubectl", "--context", "k8s01", "get", "--raw"])
            self.assertIn("/services/kps-prometheus:9090/proxy/api/v1/query_range?query=up&start=1&end=2&step=30",
                          argv[5])
            self.assertEqual(b.loki_query("sum(x)", 3), [{"metric": {}}])
            self.assertIn("time=3000000000", run.call_args.args[0][5])
        ex = json.dumps({"status": "success", "data": [{"seriesLabels": {}}]})
        with mock.patch.object(verify.subprocess, "run", return_value=self.proc(ex)) as run:
            self.assertEqual(b.prom_exemplars("m_bucket", 1, 2), [{"seriesLabels": {}}])
            self.assertIn("/api/v1/query_exemplars?", run.call_args.args[0][5])
        st = json.dumps({"status": "success", "data": {"enable-feature": "exemplar-storage"}})
        with mock.patch.object(verify.subprocess, "run", return_value=self.proc(st)) as run:
            self.assertEqual(b.prom_status("flags")["enable-feature"], "exemplar-storage")
            self.assertTrue(run.call_args.args[0][5].endswith("/api/v1/status/flags"))
        bad = json.dumps({"status": "error", "error": "parse"})
        with mock.patch.object(verify.subprocess, "run", return_value=self.proc(bad)):
            with self.assertRaisesRegex(verify.QueryError, "parse"):
                b.prom_query_range("(", 1, 2, 30)

    def test_transport_errors_are_retried(self) -> None:
        b = self.backends()
        ok = json.dumps({"status": "success", "data": {"result": []}})
        reset = self.proc("", 1, "Unable to connect to the server: read tcp 10.0.0.1:1->10.0.0.2:6443: "
                                 "read: connection reset by peer")
        tls = self.proc("", 1, "Unable to connect to the server: net/http: TLS handshake timeout")
        sleeps: list = []
        with mock.patch.object(verify.subprocess, "run", side_effect=[reset, tls, self.proc(ok)]) as run, \
                mock.patch.object(verify, "_sleep", sleeps.append):
            self.assertEqual(b.prom_query("up", 1), [])
            self.assertEqual(run.call_count, 3)
        self.assertEqual(sleeps, list(verify.TRANSPORT_BACKOFF))
        # Bounded: three transport failures in a row are a QueryError, not a fourth try.
        dial = self.proc("", 1, "Unable to connect to the server: dial tcp 10.0.0.2:6443: i/o timeout")
        sleeps.clear()
        with mock.patch.object(verify.subprocess, "run", side_effect=[dial, dial, dial, self.proc(ok)]) as run, \
                mock.patch.object(verify, "_sleep", sleeps.append):
            with self.assertRaisesRegex(verify.QueryError, "i/o timeout"):
                b.tempo_trace("ab")
            self.assertEqual(run.call_count, 3)
        self.assertEqual(len(sleeps), 2)
        # A kubectl that hangs past its own timeout is a transport failure too.
        hang = verify.subprocess.TimeoutExpired(["kubectl"], 60)
        with mock.patch.object(verify.subprocess, "run", side_effect=[hang, self.proc(ok)]) as run, \
                mock.patch.object(verify, "_sleep", lambda _s: None):
            self.assertEqual(b.prom_query("up", 1), [])
            self.assertEqual(run.call_count, 2)

    def test_answers_are_not_retried(self) -> None:
        b = self.backends()
        answers = (
            "Error from server (NotFound): the server could not find the requested resource",
            "Error from server (ServiceUnavailable): the server is currently unable to handle the request",
            "Error from server (InternalError): an error on the server (\"query timed out\") has prevented "
            "the request from succeeding",
            "Error from server (Forbidden): services \"tempo:3200\" is forbidden",
            # A 5xx whose body quotes the backend's own dial error is still an answer.
            "Error from server (InternalError): an error on the server (\"dial tcp 10.1.2.3:9095: "
            "i/o timeout\") has prevented the request from succeeding",
        )
        for stderr in answers:
            with mock.patch.object(verify.subprocess, "run", return_value=self.proc("", 1, stderr)) as run, \
                    mock.patch.object(verify, "_sleep", self.fail):
                with self.assertRaises(verify.QueryError):
                    b.prom_query("up", 1)
                self.assertEqual(run.call_count, 1, stderr)
        with mock.patch.object(verify.subprocess, "run", return_value=self.proc(
                "", 1, "Error from server (NotFound): trace not found")) as run, \
                mock.patch.object(verify, "_sleep", self.fail):
            self.assertIsNone(b.tempo_trace("ab"))  # a 404 answer: no retry, the trace is absent
            self.assertEqual(run.call_count, 1)
        with mock.patch.object(verify.subprocess, "run", return_value=self.proc("<html>")) as run, \
                mock.patch.object(verify, "_sleep", self.fail):
            with self.assertRaisesRegex(verify.QueryError, "not JSON"):
                b.prom_query("up", 1)
            self.assertEqual(run.call_count, 1)

    def test_kubectl_json(self) -> None:
        with mock.patch.object(verify.subprocess, "run", return_value=self.proc('{"items": []}')) as run:
            self.assertEqual(verify.kubectl_json("k8s01", ["pods", "-n", "ns"]), {"items": []})
            self.assertEqual(run.call_args.args[0],
                             ["kubectl", "--context", "k8s01", "get", "pods", "-n", "ns", "-o", "json"])
        with mock.patch.object(verify.subprocess, "run", return_value=self.proc("", 1, "forbidden")):
            with self.assertRaisesRegex(verify.QueryError, "forbidden"):
                verify.kubectl_json("k8s01", ["pods"])
        with mock.patch.object(verify.subprocess, "run", return_value=self.proc("nope")):
            with self.assertRaisesRegex(verify.QueryError, "not JSON"):
                verify.kubectl_json("k8s01", ["pods"])

    def test_descends_stops_on_gaps_and_cycles(self) -> None:
        def sp(sid: str, parent: str) -> verify.Span:
            return verify.Span("t", sid, parent, "n", "internal", "s", "", "unset", "", {}, [], [])
        a, b_, c = sp("a", ""), sp("b", "a"), sp("c", "x")
        by = {s.span_id: s for s in (a, b_, c)}
        self.assertTrue(verify.descends(b_, a, by))
        self.assertFalse(verify.descends(c, a, by))  # parent not in the trace
        loop1, loop2 = sp("l1", "l2"), sp("l2", "l1")
        self.assertFalse(verify.descends(loop1, a, {"l1": loop1, "l2": loop2}))

    def test_main_demo_dry_run_and_full(self) -> None:
        fake = FakeBackends()
        out = io.StringIO()
        with mock.patch.object(verify, "Backends", return_value=fake), \
                mock.patch.object(verify, "kubectl_json", return_value={"items": []}), \
                mock.patch.object(verify.time, "time", return_value=NOW), \
                mock.patch.object(sys, "stdout", out):
            self.assertEqual(verify.main(["--langs", "go", "demo", "--run", "r1", "--dry-run"]), 0)
            fake.flags = {}
            self.assertEqual(verify.main(["--langs", "go", "demo", "--run", "r1", "--dry-run"]), 1)
            fake.flags = {"enable-feature": "exemplar-storage"}
            with mock.patch.object(verify.TraceCache, "__init__",
                                   lambda self, b, sleep=None, retry_delay=0: (
                                       setattr(self, "b", b), setattr(self, "sleep", no_sleep),
                                       setattr(self, "retry_delay", 0), setattr(self, "_traces", {}))[0]):
                self.assertEqual(verify.main(["--langs", "go", "demo", "--run", "r1"]), 1)
        text = out.getvalue()
        self.assertIn("verify demo --dry-run: OK", text)
        self.assertIn("verify demo --dry-run: BLOCKED", text)
        self.assertIn(f"window [{WSTART}, {WEND}] (900s, settle 120s)", text)
        self.assertIn("cell", text)


class ReviewFixesTest(unittest.TestCase):
    """DE5 code review M1-M8 and LOWs (DE-D11 r3.7)."""

    def test_m1_exemplar_without_span_id_fails(self) -> None:
        b = FakeBackends()
        tid = b.add_trace(fixture("go", "ok"))
        run = make_run(instances=instances("go"), exemplar_storage=True)
        b.exemplars = [exemplar_series("inst-go-backend", (tid, ""))]
        obs = verify.check_b(b, run, "go", "b.demo_order", cache(b))
        self.assertEqual(obs.state, "fail")
        self.assertIn("1 exemplars without span_id", obs.problems)
        b.exemplars = [exemplar_series("inst-go-backend", ("zz*", "1" * 16))]
        self.assertIn("1 exemplars with an invalid trace_id",
                      verify.check_b(b, run, "go", "b.demo_order", cache(b)).problems)

    # Cells whose pre-fix shape (pre_fix_fixture: the DB, HTTP and gRPC exception detail the
    # images sent before A36 and A37) judges FAIL: A36 and A37 closed on 2026-11-19, so a
    # regression is caught. The recorded fixtures (2026-12-10, images 6d6dc21) judge PASS there;
    # no xfail cell is left since SM10 (2026-12-10; A43 b.db_client was not a D/G cell anyway).
    PRE_A36 = {("go", "d.db"), ("node", "d.db"), ("go", "g.sentinel.db")}
    PRE_A37 = {(lang, cell) for lang in ("python", "node") for cell in ("d.grpc", "d.http", "g.sentinel.app")}
    # DE23, 2026-11-30: the .NET shape before dotnet C20 (exception detail on the server span,
    # error.type the exception class); against the closed expectation it FAILs.
    PRE_C20 = {("dotnet", "d.http"), ("dotnet", "g.sentinel.app")}
    PRE_FIX = PRE_A36 | PRE_A37 | PRE_C20

    def test_m2_every_fixture_xfail_is_explained_by_its_reasons(self) -> None:
        expected = verify.load_expected()
        for load in (fixture, pre_fix_fixture):
            pre = load is pre_fix_fixture
            for lang in ("go", "python", "node", "dotnet"):
                b = CheckDTest().setup_lang(lang, load=load)
                rep = report()
                for cell, obs in verify.check_d(b, make_run(lang), lang, cache(b), rep).items():
                    want = expected[lang][cell]["expect"]
                    verdict = "XFAIL" if want.startswith("xfail:") else "PASS"
                    if pre and (lang, cell) in self.PRE_FIX:
                        verdict = "FAIL"  # pre-A36/A37/C20 shape against the closed expectation
                    self.assertEqual(rep.cell(lang, cell, obs), verdict, (lang, cell, pre, obs.problems))
                for scen in verify.ERROR_SCENARIOS:
                    for cell, obs in HygieneTest().run_g(lang, scen, load=load).items():
                        if obs.state == "fail":
                            self.assertTrue(pre, (lang, scen, cell, obs.problems))  # recorded: no hit
                            verdict = "FAIL" if (lang, cell) in self.PRE_FIX else "XFAIL"
                            self.assertEqual(rep.cell(lang, cell, obs), verdict, (lang, scen, cell, obs.problems))

    def test_m2_unexplained_problem_fails_the_xfail_cell(self) -> None:
        out = io.StringIO()
        rep = xfail_report(out)
        # DE23, 2026-11-30: .NET d.http passes now (dotnet C20); the xfail cell with reasons is
        # the former b.db_client (A43) of the test copy (SM10, 2026-12-10).
        explained = "1 of 2 resolved exemplar spans are not a DB CLIENT span (deadbeefdeadbeef)"
        obs = verify.Obs("fail", "b", problems=[explained, "1 exemplars without span_id"])
        self.assertEqual(rep.cell("go", "b.db_client", verify.Obs("fail", "b", problems=[explained])),
                         "XFAIL")
        self.assertEqual(rep.cell("go", "b.db_client", obs), "FAIL")
        self.assertIn("problems outside the xfail reasons", out.getvalue())
        self.assertEqual(rep.cell("go", "b.db_client", verify.Obs("fail", "only the detail")), "FAIL")
        self.assertEqual(verify.unmatched(verify.Obs("fail", "abc"), ["b"]), [])

    def test_m2_loader_rules(self) -> None:
        good = json.loads(verify.EXPECTED_JSON.read_text())
        bad = []
        x = copy.deepcopy(good)
        x["expected"]["go"]["d.db"] = {"expect": "xfail:A36"}
        bad.append((x, "needs 'reason'"))
        x = copy.deepcopy(good)
        x["expected"]["go"]["a"] = {"expect": "pass", "reason": ["x"]}
        bad.append((x, "only for xfail"))
        x = copy.deepcopy(good)
        x["expected"]["go"]["a"] = {"expect": "pass", "requires_series": True}
        bad.append((x, "only for n/a"))
        with tempfile.TemporaryDirectory() as tmp:
            for data, msg in bad:
                path = Path(tmp) / "e.json"
                path.write_text(json.dumps(data))
                with self.assertRaisesRegex(ValueError, msg):
                    verify.load_expected(path)

    def test_m3_loki_page_has_no_gap_at_mid(self) -> None:
        b = FakeBackends()
        entries = [(t * 10**9, f"l{t}") for t in range(0, 400, 10)] + [(int(200.5 * 10**9), "gap")]

        def fn(q, start, end, limit):
            hit = [(str(ts), {}, line) for ts, line in entries if start * 10**9 <= ts <= end * 10**9]
            return hit[:limit]
        b.loki_entries_fn = fn
        lines, capped = verify.loki_page(b, "{}", 0, 400, limit=25, min_slice=100)
        self.assertFalse(capped)
        got = [line for _, line in lines]
        self.assertIn("gap", got)              # mid + 0.5 s: in the old (mid, mid + 1) gap
        self.assertEqual(len(got), len(set(got)))  # the line at mid is de-duplicated
        self.assertEqual(len(got), 41)

    def test_m4_hits_never_print_names_or_values(self) -> None:
        secret = "AB" * 24  # 48 upper-case hex: matched too (LOW)
        data = fixture("go", "ok")
        span = data["batches"][0]["scopeSpans"][0]["spans"][0]
        span["name"] = f"op {secret}"
        b = FakeBackends()
        tid = b.add_trace(data)
        b.search.append(((), [{"traceID": tid}]))
        c = verify.check_g(b, make_run(pods={"go": [("p", WSTART)]}), "go", cache(b), {})
        self.assertEqual(c["g.secret"].state, "fail")
        self.assertRegex(c["g.secret"].detail, rf"hex48 in \w+ span {verify.norm_span(span['spanId'])} name")
        self.assertNotIn(secret, c["g.secret"].detail)
        self.assertNotIn("op ", c["g.secret"].detail)
        # d token hits: kind, span id and labels only.
        c = CheckDTest().pre_fix("node")
        self.assertNotIn("request handler - /orders' in", c["d.http"].detail)
        self.assertIn("run token on internal span", c["d.http"].detail)

    def test_low_resource_attributes_are_scanned(self) -> None:
        data = fixture("go", "ok")
        data["batches"][0]["resource"]["attributes"].append(
            {"key": "process.command_args", "value": {"stringValue": "--password=x"}})
        b = FakeBackends()
        tid = b.add_trace(data)
        b.search.append(((), [{"traceID": tid}]))
        c = verify.check_g(b, make_run(pods={"go": [("p", WSTART)]}), "go", cache(b), {})
        self.assertIn("resource process.command_args", c["g.secret"].detail)
        self.assertNotIn("--password=x", c["g.secret"].detail)

    def test_m5_target_info_errors_and_requires_series(self) -> None:
        b = FakeBackends()
        run = make_run(exemplar_storage=True, target_error="boom", instances=instances("go"))
        self.assertEqual(verify.check_b(b, run, "go", "b.http_server", cache(b)).state, "error")
        self.assertEqual(verify.check_c(b, run, "go").state, "error")
        run = make_run("node", exemplar_storage=True, instances=instances("node"))
        b.series = [{"__name__": "http_server_request_duration_seconds_bucket"}]
        obs = verify.check_b(b, run, "node", "b.http_server", cache(b))
        self.assertEqual((obs.state, obs.series), ("nodata", True))
        self.assertEqual(report().cell("node", "b.http_server", obs), "NA")
        b.series = []
        obs = verify.check_b(b, run, "node", "b.http_server", cache(b))
        self.assertEqual(report().cell("node", "b.http_server", obs), "FAIL")
        # Python b.rpc_server: n/a because the metric is not emitted, so no series is fine.
        run = make_run("python", exemplar_storage=True, instances=instances("python"))
        obs = verify.check_b(b, run, "python", "b.rpc_server", cache(b))
        self.assertEqual(report().cell("python", "b.rpc_server", obs), "NA")
        b.fail = "series"
        self.assertEqual(verify.check_b(b, run, "python", "b.rpc_server", cache(b)).state, "error")

    def test_m7_grace_uses_latest_start_g_uses_earliest(self) -> None:
        pod = {"metadata": {"name": "demo-go-api-5f-abc"},
               "status": {"startTime": "1970-01-01T00:00:10Z", "containerStatuses": [
                   {"state": {"running": {"startedAt": "1970-01-01T00:16:00Z"}}}]}}
        run = make_run(window_start=990)
        rep = report()
        verify.demo_preflight(FakeBackends(), "k8s01", run, rep, kubectl=lambda c, a: {"items": [pod]})
        self.assertTrue(rep.failed())               # 990 < 960 + 60
        self.assertEqual(run.pods["go"], [("demo-go-api-5f-abc", 10)])  # g scan starts at startTime
        self.assertEqual(run.latest_starts, [960])

    def test_m8_paging_crosscheck(self) -> None:
        b = FakeBackends()
        a = (WEND - 60) // 60 * 60
        listed = [{"traceID": f"{i:032x}", "startTimeUnixNano": str((a + i) * 10**9)} for i in range(1, 4)]
        b.metrics = [{"samples": [{"timestampMs": str(a * 1000), "value": 3},
                                  {"timestampMs": str((a + 60) * 1000), "value": 3}]}]
        detail, problem = verify.paging_crosscheck(b, "x", listed, WSTART, WEND)
        self.assertEqual(problem, "")
        self.assertIn("listed 3, count_over_time 3", detail)
        b.metrics = [{"samples": [{"timestampMs": str(a * 1000), "value": 5}]}]
        _, problem = verify.paging_crosscheck(b, "x", listed, WSTART, WEND)
        self.assertIn("lists 3 root traces", problem)
        b.metrics = None
        detail, problem = verify.paging_crosscheck(b, "x", listed, WSTART, WEND)
        self.assertEqual(problem, "")
        self.assertIn("unmeasured", detail)
        self.assertIn("skipped", verify.paging_crosscheck(b, "x", listed, WEND - 10, WEND)[0])
        # In check_g the mismatch is a problem of every g cell.
        b = FakeBackends()
        tid = b.add_trace(fixture("go", "ok"))
        b.search.append(((), [{"traceID": tid, "startTimeUnixNano": str(a * 10**9)}]))
        b.metrics = [{"samples": [{"timestampMs": str(a * 1000), "value": 9}]}]
        c = verify.check_g(b, make_run(pods={"go": [("p", WSTART)]}), "go", cache(b), {})
        self.assertTrue(all("count_over_time counts 9" in o.detail for o in c.values()))

    def test_low_edges_report_ratio_and_scope(self) -> None:
        b = CheckETest().edges(("demo-go-api", "demo-go-worker", "messaging_system", "false", 360))
        res = verify.check_e_edges(b, make_run(), "go", report())
        self.assertIn("messaging edge / linked = 1.00", res["e.edges"].detail)  # 360 / (3 hops x 120)
        self.assertIn("edges scoped by service name, not by run", res["e.edges"].detail)



class DE11Test(unittest.TestCase):
    """DE11 refutation fixes (2026-11-27)."""

    def test_db_client_exemplar_must_name_the_db_client_span(self) -> None:
        b = FakeBackends()
        tid = b.add_trace(fixture("go", "ok"))
        spans = spans_of("go", "ok")
        proc = next(s for s in spans if s.name == "demo.order.process")
        db = next(s for s in spans if s.name == "INSERT orders")
        run = make_run(instances=instances("go"), exemplar_storage=True)
        b.exemplars = [exemplar_series("inst-go-backend", (tid, db.span_id))]
        obs = verify.check_b(b, run, "go", "b.db_client", cache(b))
        self.assertEqual(obs.state, "pass", obs.detail)
        self.assertIn("must be a postgresql DB CLIENT span", obs.detail)  # MX20: by system
        # The parent span (A43: Go XSAM, .NET Npgsql) fails; the former xfail:A43 reason explains it
        # in the test copy, and the shipped file (Go passes since SM7) judges it FAIL.
        b.exemplars = [exemplar_series("inst-go-backend", (tid, proc.span_id), (tid, db.span_id))]
        obs = verify.check_b(b, run, "go", "b.db_client", cache(b))
        self.assertEqual(obs.state, "fail")
        self.assertEqual(obs.problems, ["1 of 2 resolved exemplar spans are not a DB CLIENT span "
                                        "of postgresql (db.system.name or db.system)"])
        self.assertEqual(xfail_report().cell("go", "b.db_client", obs), "XFAIL")
        self.assertEqual(report().cell("go", "b.db_client", obs), "FAIL")
        # Other b cells keep "a span of the trace".
        b.exemplars = [exemplar_series("inst-go-backend", (tid, proc.span_id))]
        self.assertEqual(verify.check_b(b, run, "go", "b.demo_order", cache(b)).state, "pass")
        # An unresolved pair is its own problem, not counted twice.
        b.exemplars = [exemplar_series("inst-go-backend", (tid, "00000000deadbeef"))]
        obs = verify.check_b(b, run, "go", "b.db_client", cache(b))
        self.assertEqual(obs.problems, ["1 (trace, span) pairs do not resolve after one retry"])

    def test_server_side_hits_must_be_confirmed(self) -> None:
        """Code review M1: a sentinel cell never PASSes while the server-side token search found
        traces the client-side scan could not fetch or did not confirm."""
        pods = {"go": [("demo-go-api-1", WSTART - 600)]}
        b = FakeBackends()
        tid = b.add_trace(fixture("go", "ok"))
        lost = f"{0xabc:032x}"  # found by the server-side search, fetches as None
        b.search.append((("event.exception.message",), [{"traceID": lost}]))
        b.search.append((("statusMessage",), []))
        b.search.append((("span.db.query.text",), []))
        b.search.append(((), [{"traceID": tid}]))
        c = verify.check_g(b, make_run("go", pods=pods), "go", cache(b), {})
        for cell in ("g.secret", "g.sentinel.db", "g.sentinel.app"):
            self.assertEqual(c[cell].state, "fail", (cell, c[cell].detail))
            self.assertIn("1 traces with a server-side token hit not fetchable", c[cell].problems)
        self.assertIn("server-side token search found traces (event) but the client-side scan found no hit",
                      c["g.sentinel.app"].problems)
        # A fetched trace the server flagged (db.query.text) but without a client-side hit fails
        # g.sentinel.db only; status / event hits confirmed in either sentinel cell are fine.
        b = FakeBackends()
        tid = b.add_trace(fixture("go", "ok"))
        b.search.append((("span.db.query.text",), [{"traceID": tid}]))
        b.search.append((("statusMessage",), []))
        b.search.append((("event.exception.message",), []))
        b.search.append(((), [{"traceID": tid}]))
        c = verify.check_g(b, make_run("go", pods=pods), "go", cache(b), {})
        self.assertEqual(c["g.sentinel.db"].problems,
                         ["server-side token search found traces (db.query.text) but the client-side "
                          "scan found no hit"])
        self.assertEqual(c["g.sentinel.app"].state, "pass", c["g.sentinel.app"].detail)
        self.assertEqual(c["g.secret"].state, "pass", c["g.secret"].detail)
        h = HygieneTest()
        c = h.run_g("go", "db_error")  # the token is in the DB span's event: confirmed
        self.assertFalse([p for p in c["g.sentinel.db"].problems if "server-side" in p])

    def test_check_c_needs_a_finite_bucket(self) -> None:
        c = CheckCTest()
        c.setUp()
        c.b.series = [s for s in c.b.series if s.get("le") in (None, "+Inf")]
        obs = verify.check_c(c.b, c.run, "go")
        self.assertEqual(obs.state, "fail")
        self.assertIn("le bounds none (no finite le bucket) != DE-D9", obs.detail)

    def test_servicegraph_lines(self) -> None:
        b = FakeBackends()
        b.prom_vec.append(("max by (job)(up)", [{"metric": {}, "value": [WEND, "1"]}]))
        b.prom_vec.append(("expired_edges", [{"metric": {}, "value": [WEND, "50"]}]))
        b.prom_vec.append(("total_edges", [{"metric": {}, "value": [WEND, "200"]}]))
        out = io.StringIO()
        verify.servicegraph_dropped(b, make_run(), report(out))
        text = out.getvalue()
        self.assertIn("dropped spans in the window 0 (series absent, gateway job up)", text)
        self.assertIn("expired edges in the window 50 of 200 (0.25), gateway-wide", text)
        down = FakeBackends()
        down.prom_vec.append(("max by (job)(up)", [{"metric": {}, "value": [WEND, "0"]}]))
        out = io.StringIO()
        verify.servicegraph_dropped(down, make_run(), report(out))
        self.assertIn("dropped spans in the window unmeasured", out.getvalue())
        self.assertIn("expired edges in the window unmeasured", out.getvalue())
        q = [c[1] for c in b.calls if c[0] == "prom"]
        self.assertTrue(any("increase(otelcol_connector_servicegraph_expired_edges[" in x for x in q), q)
        self.assertTrue(any("increase(otelcol_connector_servicegraph_expired_edges_total[" in x for x in q), q)
        self.assertTrue(any("increase(otelcol_connector_servicegraph_total_edges_total[" in x for x in q), q)

    def test_preflight_exemplar_filter(self) -> None:
        def deploy(name: str, env: list, env_from: bool = False) -> dict:
            c = {"name": "app", "env": env}
            if env_from:
                c["envFrom"] = [{"secretRef": {"name": "s"}}]
            return {"metadata": {"name": name}, "spec": {"template": {"spec": {"containers": [c]}}}}

        def kubectl_for(deployments: list):
            return lambda ctx, args: ({"items": deployments} if args[0] == "deployments"
                                      else pods_json(("demo-go-api-5f-abc", "")))
        secret = "s3cr3t-value"
        out = io.StringIO()
        rep = report(out)
        verify.demo_preflight(FakeBackends(), "k8s01", make_run(window_start=0), rep, kubectl=kubectl_for(
            [deploy("demo-go-api", [{"name": "OTEL_METRICS_EXEMPLAR_FILTER", "value": secret}])]))
        self.assertTrue(rep.failed())
        self.assertIn("OTEL_METRICS_EXEMPLAR_FILTER is set in ['demo-go-api/app']", out.getvalue())
        self.assertNotIn(secret, out.getvalue())  # env names only
        out = io.StringIO()
        rep = report(out)
        verify.demo_preflight(FakeBackends(), "k8s01", make_run(window_start=0), rep, kubectl=kubectl_for(
            [deploy("demo-go-api", [{"name": "OTEL_SERVICE_NAME", "value": "x"}], env_from=True),
             deploy("demo-go-backend", [])]))
        self.assertFalse(rep.failed(), out.getvalue())
        self.assertIn("unset in 2 app Deployment(s) (envFrom not read: ['demo-go-api/app'])", out.getvalue())

        def broken(ctx, args):
            if args[0] == "deployments":
                raise verify.QueryError("forbidden")
            return pods_json(("demo-go-api-5f-abc", ""))
        out = io.StringIO()
        rep = report(out)
        verify.demo_preflight(FakeBackends(), "k8s01", make_run(window_start=0), rep, kubectl=broken)
        self.assertFalse(rep.failed())
        self.assertIn("Deployments unreadable, OTEL_METRICS_EXEMPLAR_FILTER not checked", out.getvalue())
        out = io.StringIO()  # code review L2: no Deployment matched is "not checked", not "unset in 0"
        rep = report(out)
        verify.demo_preflight(FakeBackends(), "k8s01", make_run(window_start=0), rep, kubectl=kubectl_for([]))
        self.assertIn("OTEL_METRICS_EXEMPLAR_FILTER not checked: no app Deployment matched", out.getvalue())
        self.assertNotIn("unset in 0", out.getvalue())



# ── MX20: the demo leg's cells (messaging MQ-D25 item 8, MongoDB MG-D10) ──

SETTLE = {verify.MQ_SETTLEMENT: "nack", verify.MQ_REQUEUE: "false"}


def leg_backends(lang: str = "go", data: dict | None = None) -> tuple[FakeBackends, str]:
    b = FakeBackends()
    tid = b.add_trace(data if data is not None else leg_fixture(lang))
    b.search.append((('name="demo.drive"',), [{"traceID": tid, "startTimeUnixNano": str((WEND - 60) * 10**9)}]))
    return b, tid


class LegFixtureTest(unittest.TestCase):
    def test_committed_leg_fixtures_are_reproducible(self) -> None:
        for lang in verify.LANGS:
            self.assertEqual(leg_fixture(lang), build_leg_fixture(lang), lang)

    def test_leg_fixture_is_the_recorded_trace_plus_seven_spans(self) -> None:
        for lang in verify.LANGS:
            rec = {s.span_id: s for s in spans_of(lang, "ok")}
            leg = {s.span_id: s for s in leg_spans(lang)}
            self.assertEqual(set(leg) - set(rec), {leg_span_id(lang, r) for r in LEG_SPANS}, lang)
            self.assertEqual({k: leg[k] for k in rec}, rec, lang)
            for batch in leg_fixture(lang)["batches"]:
                self.assertEqual(verify._attrs(batch["resource"]["attributes"]).get("service.version"),
                                 FIXTURE_IMAGE)

    def test_mongo_scope_per_language(self) -> None:
        for lang in verify.LANGS:
            mongo = [s for s in leg_spans(lang) if s.is_mongo()]
            self.assertEqual({s.scope for s in mongo}, {verify.MONGO_SPAN_SCOPE[lang]}, lang)
        self.assertEqual(verify.MONGO_SPAN_SCOPE["dotnet"], "MongoDB.Driver")  # owner Q17


class LegTraceShapeTest(unittest.TestCase):
    """match_ok_trace items 14-20 (design "Expected trace", MX20)."""

    def miss(self, data: dict, lang: str = "go") -> list[str]:
        return verify.match_ok_trace(verify.parse_trace(data), lang)

    def test_one_link_per_process_span(self) -> None:
        tid = _b64(trace_hex(leg_fixture("go")))
        two = [{"traceId": tid, "spanId": _b64(leg_span_id("go", "kafka_send"))},
               {"traceId": tid, "spanId": _b64(leg_span_id("go", "relay"))}]
        self.assertEqual(self.miss(leg_regress("go", "kafka_process", links=two)),
                         ["15 Kafka CONSUMER (parent = the one link = PRODUCER)"])
        self.assertEqual(self.miss(leg_regress("go", "rabbitmq_process", links=[])),
                         ["18 RabbitMQ CONSUMER (parent = the one link = PRODUCER)"])

    def test_outbox_shape(self) -> None:
        relay = _b64(leg_span_id("go", "relay"))
        # The semconv shape (send under the relay) is not the R5 outbox shape.
        self.assertEqual(self.miss(leg_regress("go", "rabbitmq_publish", parentSpanId=relay)),
                         ["17 RabbitMQ PRODUCER publish (parent accept, the one link = relay)",
                          "18 RabbitMQ CONSUMER (parent = the one link = PRODUCER)"])
        self.assertEqual(self.miss(leg_regress("go", "rabbitmq_publish", links=[]))[0],
                         "17 RabbitMQ PRODUCER publish (parent accept, the one link = relay)")
        self.assertEqual(self.miss(leg_regress("go", "relay", name="relay"))[0], "16 demo.outbox.relay")

    def test_scope_system_and_names(self) -> None:
        self.assertEqual(self.miss(leg_regress("go", "kafka_send", scope="other")),
                         ["14 Kafka PRODUCER send", "15 Kafka CONSUMER (parent = the one link = PRODUCER)"])
        self.assertEqual(self.miss(leg_regress("go", "kafka_send", name="send demo:go:orders")),
                         ["14 Kafka PRODUCER send", "15 Kafka CONSUMER (parent = the one link = PRODUCER)"])
        self.assertEqual(self.miss(leg_regress("go", "kafka_process",
                                               attrs={"messaging.consumer.group.name": "demo-workers"})),
                         ["15 Kafka CONSUMER (parent = the one link = PRODUCER)"])

    def test_mongo_calls_under_process_with_their_scope_and_database(self) -> None:
        self.assertEqual(self.miss(leg_regress("go", "mongo_find", attrs={"db.namespace": "demo_go"})),
                         ["20 backend MongoDB find orders"])
        self.assertEqual(self.miss(leg_regress("dotnet", "mongo_update", scope=verify.MONGO_HELPER_SCOPE),
                                   "dotnet"),  # the scope group holds both calls
                         ["19 backend MongoDB update orders", "20 backend MongoDB find orders"])
        accept = _b64(next(s.span_id for s in leg_spans("go") if s.name == "demo.order.accept"))
        self.assertEqual(self.miss(leg_regress("go", "mongo_update", parentSpanId=accept)),
                         ["19 backend MongoDB update orders"])


class CheckMSpansTest(unittest.TestCase):
    def spans_obs(self, data: dict, system: str, lang: str = "go") -> verify.Obs:
        b, _ = leg_backends(lang, data)
        return verify.check_m_spans(b, make_run(lang), lang, system, cache(b))

    def test_pass_every_language(self) -> None:
        for lang in verify.LANGS:
            for system in verify.MQ_SYSTEMS:
                obs = self.spans_obs(leg_fixture(lang), system, lang)
                self.assertEqual(obs.state, "pass", (lang, system, obs.detail))
                self.assertIn(f"1 complete {system} hops", obs.detail)

    def test_pre_leg_trace_fails(self) -> None:
        obs = self.spans_obs(fixture("go", "ok"), "kafka")
        self.assertEqual(obs.state, "fail")
        self.assertEqual(obs.problems, ["1 of 1 ok traces lack a complete kafka hop (at most 1, and one complete)",
                                        "kafka: 0 send spans in an ok trace (want 1)",
                                        "kafka: 0 process spans in an ok trace (want 1)"])

    def test_one_stalled_hop(self) -> None:
        """The Kafka hop stalls (no send, no process) while Redis and RabbitMQ carry on: only
        m.kafka.spans fails."""
        data = leg_fixture("go")
        gone = {_b64(leg_span_id("go", r)) for r in ("kafka_send", "kafka_process")}
        for batch in data["batches"]:
            for group in batch["scopeSpans"]:
                group["spans"] = [x for x in group["spans"] if x["spanId"] not in gone]
        self.assertEqual(self.spans_obs(data, "kafka").state, "fail")
        self.assertEqual(self.spans_obs(data, "rabbitmq").state, "pass")
        self.assertEqual(verify.match_ok_trace(verify.parse_trace(data), "go"),
                         ["14 Kafka PRODUCER send", "15 Kafka CONSUMER (parent = the one link = PRODUCER)"])

    def test_shape_problems(self) -> None:
        tid = _b64(trace_hex(leg_fixture("go")))
        send = {"traceId": tid, "spanId": _b64(leg_span_id("go", "kafka_send"))}
        relay = _b64(leg_span_id("go", "relay"))
        cases = [
            (leg_regress("go", "kafka_process", links=[send, send]), "kafka", "kafka process: 2 links (want exactly 1)"),
            (leg_regress("go", "rabbitmq_publish", parentSpanId=relay), "rabbitmq",
             "rabbitmq send: parent is not demo.order.accept (MQ-D9: the stored context)"),
            (leg_regress("go", "rabbitmq_publish", links=[]), "rabbitmq",
             "rabbitmq send: links 0, want exactly the one link to demo.outbox.relay (MQ-D9)"),
            (leg_regress("go", "kafka_send", scope="other"), "kafka",
             "kafka send: scope 'other' (want 'StaffOps.OtelHelper.Kafka', MQ-D16)"),
            (leg_regress("go", "kafka_send", attrs={"server.address": "10.0.0.7"}), "kafka",
             "kafka send: server.address/port ('10.0.0.7', '9092') (want ('demo-kafka', '9092'), the configured address)"),
            (leg_regress("go", "kafka_process", attrs={"messaging.consumer.group.name": "demo-workers"}), "kafka",
             "kafka process: messaging.consumer.group.name='demo-workers' (want 'demo-workers-go')"),
            (leg_regress("go", "rabbitmq_process", attrs={"error.type": "x"}, status={"code": "STATUS_CODE_ERROR"}),
             "rabbitmq", "rabbitmq process: status error (want unset)"),
            (leg_regress("go", "kafka_process", attrs=SETTLE), "kafka",
             "kafka process: otelhelper.messaging.settlement on a Kafka span"),
            (leg_regress("go", "rabbitmq_process", attrs={verify.MQ_SETTLEMENT: "nack",
                                                          verify.MQ_REQUEUE: "true"}), "rabbitmq",
             "rabbitmq process: otelhelper.messaging.settlement='nack' otelhelper.messaging.requeue='true' "
             "(want nack, false; MQ-D12)"),
            (leg_regress("go", "rabbitmq_publish", attrs={"messaging.destination.name": "orders"}), "rabbitmq",
             "rabbitmq send: messaging.destination.name='orders' (want 'demo.go.orders.rabbitmq' in it)"),
            (leg_regress("go", "kafka_send", attrs={"messaging.kafka.message.key": "k"}), "kafka",
             "kafka send: a message key attribute (MQ-D15: off by default)"),
        ]
        for data, system, problem in cases:
            obs = self.spans_obs(data, system)
            self.assertEqual(obs.state, "fail", problem)
            self.assertIn(problem, obs.problems)
        # A nacked span in an ok trace is fine (every tenth message).
        self.assertEqual(self.spans_obs(leg_regress("go", "rabbitmq_process", attrs=SETTLE), "rabbitmq").state,
                         "pass")

    def test_nodata_error_and_one_shared_search(self) -> None:
        b = FakeBackends()
        self.assertEqual(verify.check_m_spans(b, make_run(), "go", "kafka", cache(b)).state, "nodata")
        b.fail = "search"
        self.assertEqual(verify.check_m_spans(b, make_run(), "go", "kafka", cache(b)).state, "error")
        b, tid = leg_backends()
        run = make_run()
        c = cache(b)
        verify.check_e_trace(b, run, "go", c)
        for system in verify.MQ_SYSTEMS:
            verify.check_m_spans(b, run, "go", system, c)
        self.assertEqual(sum(1 for k, q in b.calls if k == "search" and 'name="demo.drive"' in q), 1)
        b.traces[tid] = {"batches": []}
        b2, _ = leg_backends()
        b2.traces = {tid: {"batches": []}}
        obs = verify.check_m_spans(b2, make_run(), "go", "kafka", cache(b2))
        self.assertEqual((obs.state, obs.problems), ("fail", ["no ok trace fetchable"]))


class CheckMNackTest(unittest.TestCase):
    def nack_obs(self, data: dict | None, lang: str = "go") -> tuple[verify.Obs, FakeBackends]:
        b = FakeBackends()
        if data is not None:
            tid = b.add_trace(data)
            b.search.append(((f'span.{verify.MQ_SETTLEMENT}="nack"',), [{"traceID": tid}]))
        return verify.check_m_nack(b, make_run(lang), lang, cache(b)), b

    def test_pass_and_query(self) -> None:
        for lang in verify.LANGS:
            obs, b = self.nack_obs(leg_regress(lang, "rabbitmq_process", attrs=SETTLE), lang)
            self.assertEqual(obs.state, "pass", (lang, obs.detail))
            q = next(q for k, q in b.calls if k == "search")
            self.assertIn('span.messaging.system.name="rabbitmq"', q)
            self.assertIn(f'resource.service.name="demo-{lang}-worker"', q)

    def test_failures_and_nodata(self) -> None:
        obs, _ = self.nack_obs(leg_regress("go", "rabbitmq_process", attrs={**SETTLE, verify.MQ_REQUEUE: "true"}))
        self.assertEqual(obs.state, "fail")
        obs, _ = self.nack_obs(leg_regress("go", "rabbitmq_process", attrs={**SETTLE, "error.type": "nack"},
                                           status={"code": "STATUS_CODE_ERROR"}))
        self.assertIn("nacked process: status error (want unset)", obs.problems)
        obs, _ = self.nack_obs(leg_regress("go", "rabbitmq_process", attrs={**SETTLE, verify.MQ_SETTLEMENT: "reject"}))
        self.assertEqual(obs.state, "fail")
        obs, _ = self.nack_obs(leg_regress("go", "rabbitmq_process", attrs=SETTLE, links=[]))
        self.assertIn("nacked process: 0 links (want exactly 1)", obs.problems)
        obs, _ = self.nack_obs(leg_fixture("go"))  # the hit has no nacked span
        self.assertIn("no nacked process span in the fetched traces", obs.problems)
        self.assertEqual(self.nack_obs(None)[0].state, "nodata")
        b = FakeBackends()
        b.fail = "search"
        self.assertEqual(verify.check_m_nack(b, make_run(), "go", cache(b)).state, "error")


def mq_series(lang: str, system: str, **override: str) -> list[dict]:
    """Prometheus series (label sets) of the four MQ-D14 families of one language and system."""
    dest = verify.mq_destination(lang, system)
    host, port = verify.MQ_SERVER[system]
    out = []
    for fam, app, _ in verify.MQ_FAMILIES:
        base = {"job": f"dev-otel-libs/demo-{lang}-{app}", "instance": f"inst-{lang}-{app}",
                "otel_scope_name": verify.MQ_SCOPE[system], "messaging_system_name": system,
                "messaging_operation_name": verify.MQ_SEND_OP[system] if app == "api" else "process",
                "server_address": host, "server_port": port}
        if system == "kafka":
            base["messaging_destination_name"] = dest
            if app == "worker":
                base["messaging_consumer_group_name"] = verify.kafka_group(lang)
        else:
            base["messaging_destination_template"] = dest
        base.update(override)
        if fam in (verify.MQ_OP_DURATION, verify.MQ_PROCESS_DURATION):
            for le in [*map(str, verify.MQ_BUCKETS), "+Inf"]:
                out.append({**base, "__name__": f"{fam}_bucket", "le": le})
            out += [{**base, "__name__": f"{fam}_count"}, {**base, "__name__": f"{fam}_sum"}]
        else:
            out.append({**base, "__name__": fam})
    return out


def mq_ranges(*families: str, value: float = 20.0) -> dict[str, list[dict]]:
    out = {}
    for fam in families:
        metric = f"{fam}_count" if fam in (verify.MQ_OP_DURATION, verify.MQ_PROCESS_DURATION) else fam
        out[metric + "{"] = [{"metric": {}, "values": [[WSTART + 30, "1"], [WEND, str(value)]]}]
    return out


class CheckMMetricsTest(unittest.TestCase):
    FAMS = tuple(f for f, _, _ in verify.MQ_FAMILIES)

    def obs(self, series: list[dict], system: str = "kafka", ranges: dict | None = None,
            lang: str = "go") -> verify.Obs:
        b = FakeBackends()
        b.series = series
        b.ranges = mq_ranges(*self.FAMS) if ranges is None else ranges
        return verify.check_m_metrics(b, make_run(lang, instances=instances(lang)), lang, system)

    def test_pass(self) -> None:
        for lang in verify.LANGS:
            for system in verify.MQ_SYSTEMS:
                obs = self.obs(mq_series(lang, system), system, lang=lang)
                self.assertEqual(obs.state, "pass", (lang, system, obs.detail))

    def test_selector_is_per_system_and_non_error(self) -> None:
        b = FakeBackends()
        b.series = mq_series("go", "kafka")
        seen = []
        b.prom_query_range = lambda q, s, e, step: seen.append(q) or []
        verify.check_m_metrics(b, make_run(instances=instances("go")), "go", "kafka")
        # Every point is read; error points give the reported error_type share (review L5).
        self.assertTrue(all('messaging_system_name="kafka"' in q and "error_type" not in q for q in seen))
        self.assertEqual(len(seen), 4)

    def test_problems(self) -> None:
        cases = [
            (self.obs(mq_series("go", "rabbitmq", messaging_destination_name="demo.go.orders.rabbitmq:order"),
                      "rabbitmq"), "the composite destination name as a label"),
            (self.obs([m for m in mq_series("go", "kafka") if m.get("le") != "7.5"]), "bucket bounds"),
            (self.obs(mq_series("go", "kafka", messaging_consumer_group_name="demo-workers")),
             "messaging_consumer_group_name='demo-workers'"),
            (self.obs(mq_series("go", "kafka", messaging_destination_partition_id="0")), "unbounded labels"),
            (self.obs(mq_series("go", "kafka", otel_scope_name="x")), "scope 'x'"),
            (self.obs(mq_series("go", "kafka", server_address="10.0.0.1")), "server_address/port"),
            (self.obs(mq_series("go", "kafka"), ranges=mq_ranges(verify.MQ_OP_DURATION, verify.MQ_SENT,
                                                                 verify.MQ_PROCESS_DURATION)),
             "messaging_client_consumed_messages_total: no non-error increase in the window"),
            (self.obs([m for m in mq_series("go", "kafka") if not m["__name__"].startswith("messaging_process")]),
             "messaging_process_duration_seconds: no series of demo-go-worker"),
        ]
        for obs, needle in cases:
            self.assertEqual(obs.state, "fail", needle)
            self.assertTrue(any(needle in p for p in obs.problems), (needle, obs.problems))

    def test_other_system_series_are_ignored(self) -> None:
        obs = self.obs(mq_series("go", "rabbitmq"), "kafka", ranges={})
        self.assertEqual(obs.state, "nodata", obs.detail)

    def test_nodata_and_errors(self) -> None:
        b = FakeBackends()
        self.assertEqual(verify.check_m_metrics(b, make_run(), "go", "kafka").state, "nodata")
        self.assertEqual(verify.check_m_metrics(b, make_run(target_error="x"), "go", "kafka").state, "error")
        b.fail = "series"
        self.assertEqual(verify.check_m_metrics(b, make_run(instances=instances("go")), "go", "kafka").state,
                         "error")


class CheckMExemplarTest(unittest.TestCase):
    def setUp(self) -> None:
        self.b, self.tid = leg_backends()
        self.run = make_run(instances=instances("go"), exemplar_storage=True)

    def ex(self, system: str, send_role: str, proc_role: str, lang: str = "go") -> verify.Obs:
        self.b.exemplars = [exemplar_series(f"inst-{lang}-api", (self.tid, leg_span_id(lang, send_role))),
                            exemplar_series(f"inst-{lang}-worker", (self.tid, leg_span_id(lang, proc_role)))]
        return verify.check_m_exemplar(self.b, self.run, lang, system, cache(self.b))

    def test_pass_and_selectors(self) -> None:
        obs = self.ex("kafka", "kafka_send", "kafka_process")
        self.assertEqual(obs.state, "pass", obs.detail)
        qs = [q for k, q in self.b.calls if k == "exemplars"]
        self.assertTrue(qs[0].startswith("messaging_client_operation_duration_seconds_bucket{"))
        self.assertTrue(qs[1].startswith("messaging_process_duration_seconds_bucket{"))
        self.assertTrue(all('messaging_system_name="kafka"' in q for q in qs))
        self.assertEqual(self.ex("rabbitmq", "rabbitmq_publish", "rabbitmq_process").state, "pass")

    def test_wrong_span_fails(self) -> None:
        obs = self.ex("rabbitmq", "kafka_send", "rabbitmq_process")
        self.assertEqual(obs.state, "fail")
        self.assertIn("not the rabbitmq producer span of demo-go-api", obs.detail)
        redis = next(s.span_id for s in leg_spans("go") if s.name == "send demo:go:orders")
        self.b.exemplars = [exemplar_series("inst-go-api", (self.tid, redis))]
        self.assertEqual(verify.check_m_exemplar(self.b, self.run, "go", "kafka", cache(self.b)).state, "fail")
        self.b.exemplars = [exemplar_series("inst-go-api", (self.tid, "00000000deadbeef"))]
        obs = verify.check_m_exemplar(self.b, self.run, "go", "kafka", cache(self.b))
        self.assertIn("do not resolve after one retry", obs.detail)

    def test_node_na_is_strict(self) -> None:
        run = make_run("node", instances=instances("node"), exemplar_storage=True)
        b = FakeBackends()
        b.series = [{"__name__": "messaging_process_duration_seconds_bucket"}]
        obs = verify.check_m_exemplar(b, run, "node", "kafka", cache(b))
        self.assertEqual(report().cell("node", "m.kafka.exemplar", obs), "NA")
        b.series = []
        obs = verify.check_m_exemplar(b, run, "node", "kafka", cache(b))
        self.assertEqual(report().cell("node", "m.kafka.exemplar", obs), "FAIL")  # requires_series
        b2, tid = leg_backends("node")
        b2.exemplars = [exemplar_series("inst-node-api", (tid, leg_span_id("node", "kafka_send")))]
        obs = verify.check_m_exemplar(b2, run, "node", "kafka", cache(b2))
        self.assertEqual(report().cell("node", "m.kafka.exemplar", obs), "UNEXPECTED")

    def test_blocked_and_errors(self) -> None:
        self.assertEqual(verify.check_m_exemplar(self.b, make_run(exemplar_storage=False, instances=instances("go")),
                                                 "go", "kafka", cache(self.b)).state, "blocked")
        self.assertEqual(verify.check_m_exemplar(self.b, make_run(flags_error="x"), "go", "kafka",
                                                 cache(self.b)).state, "blocked")
        self.assertEqual(verify.check_m_exemplar(self.b, make_run(exemplar_storage=True), "go", "kafka",
                                                 cache(self.b)).state, "nodata")
        self.b.fail = "exemplars"
        self.assertEqual(verify.check_m_exemplar(self.b, self.run, "go", "kafka", cache(self.b)).state, "error")


def gauge_vec(lang: str, value: str, queue: str | None = None) -> list[dict]:
    return [{"metric": {"__name__": "otelhelper_rabbitmq_queue_messages", "instance": f"inst-{lang}-worker",
                        verify.GAUGE_QUEUE_LABEL: queue or verify.mq_dlq(lang)}, "value": [WEND, value]}]


class CheckMGaugeTest(unittest.TestCase):
    def gauge(self, vec: list[dict], broker: int | None = WEND - 2000, app: int | None = WEND - 1200,
              lang: str = "go") -> verify.Obs:
        b = FakeBackends()
        b.prom_vec.append(("otelhelper_rabbitmq_queue_messages", vec))
        run = make_run(lang, instances=instances(lang))
        if broker is not None:
            run.backing_starts["demo-rabbitmq"] = broker
        if app is not None:
            run.lang_latest[lang] = app
        return verify.check_m_gauge(b, run, lang)

    def test_full_after_eighteen_minutes(self) -> None:
        obs = self.gauge(gauge_vec("go", "10"))
        self.assertEqual(obs.state, "pass", obs.detail)
        self.assertIn("demo.go.orders.rabbitmq.dlq gauge 10; broker and run 1200s old", obs.detail)
        self.assertEqual(self.gauge(gauge_vec("go", "7")).state, "fail")
        # Review L1: 18 min (1080 s) is the boundary; at 15 min a run may still be filling.
        self.assertEqual(verify.GAUGE_FULL_AFTER, 1080)
        self.assertEqual(self.gauge(gauge_vec("go", "7"), app=WEND - 1080).state, "fail")
        self.assertEqual(self.gauge(gauge_vec("go", "7"), app=WEND - 1000).state, "pass")

    def test_duplicate_series_keep_the_max(self) -> None:
        # Review L2: a re-registered gauge gives two series for one queue.
        obs = self.gauge(gauge_vec("go", "4") + gauge_vec("go", "10"))
        self.assertEqual(obs.state, "pass", obs.detail)
        self.assertIn("2 series for demo.go.orders.rabbitmq.dlq, the max kept", obs.detail)

    def test_young_broker_or_run_reads_zero_to_ten(self) -> None:
        self.assertEqual(self.gauge(gauge_vec("go", "7"), app=WEND - 600).state, "pass")
        self.assertEqual(self.gauge(gauge_vec("go", "0"), broker=WEND - 300).state, "pass")  # a replaced broker
        self.assertEqual(self.gauge(gauge_vec("go", "11"), app=WEND - 600).state, "fail")
        self.assertEqual(self.gauge(gauge_vec("go", "7.5"), app=WEND - 600).state, "fail")
        obs = self.gauge(gauge_vec("go", "4"), broker=None)
        self.assertEqual(obs.state, "pass")
        self.assertIn("start of demo-rabbitmq unknown", obs.detail)

    def test_queues_and_nodata(self) -> None:
        obs = self.gauge(gauge_vec("go", "10") + gauge_vec("go", "3", "demo.go.orders.rabbitmq"))
        self.assertIn("points for other queues ['demo.go.orders.rabbitmq'] (want the dead-letter queue only)",
                      obs.problems)
        obs = self.gauge(gauge_vec("go", "3", "demo.go.orders.rabbitmq"))
        self.assertIn("no point for demo.go.orders.rabbitmq.dlq", obs.problems)
        self.assertEqual(self.gauge([]).state, "nodata")
        b = FakeBackends()
        self.assertEqual(verify.check_m_gauge(b, make_run(), "go").state, "nodata")
        self.assertEqual(verify.check_m_gauge(b, make_run(target_error="x"), "go").state, "error")
        b.fail = "prom"
        self.assertEqual(verify.check_m_gauge(b, make_run(instances=instances("go")), "go").state, "error")


class LegEdgeAndDbTest(unittest.TestCase):
    """e.edges' three-hop threshold and per-hop Tempo proof; e.edge.db's two nodes."""

    def edges(self, *rows, search=None) -> FakeBackends:
        b = CheckETest().edges(*rows)
        if search is not None:
            b.search = search + b.search
        return b

    def test_three_hop_threshold(self) -> None:
        self.assertAlmostEqual(verify.MESSAGING_EDGE_SHARE, 2.4)
        base = [("demo-go-worker", "demo-go-api", "", "false", 126), ("demo-go-api", "demo-go-backend", "", "false", 126)]
        for value, state in ((302, "fail"), (303, "pass")):  # 2.4 x 126 ok orders = 302.4
            b = self.edges(*base, ("demo-go-api", "demo-go-worker", "messaging_system", "false", value))
            self.assertEqual(verify.check_e_edges(b, make_run(), "go", report())["e.edges"].state, state, value)
        q = [q for k, q in b.calls if k == "search"]
        self.assertEqual([x.split("span.messaging.system.name=")[1].split(" ")[0] for x in q],
                         ['"redis"', '"kafka"', '"rabbitmq"'])

    def test_one_stalled_hop_fails_e_edges(self) -> None:
        # The Kafka hop stalls: two hops keep the shared edge at 2 per ok order and Tempo has
        # no linked Kafka CONSUMER span.
        base = [("demo-go-worker", "demo-go-api", "", "false", 126), ("demo-go-api", "demo-go-backend", "", "false", 126),
                ("demo-go-api", "demo-go-worker", "messaging_system", "false", 252)]
        b = self.edges(*base, search=[(('"kafka"', "link:spanID != nil"), [])])
        obs = verify.check_e_edges(b, make_run(), "go", report())["e.edges"]
        self.assertEqual(obs.state, "fail")
        self.assertIn("no kafka CONSUMER span with a link in Tempo", obs.problems)
        self.assertIn("messaging edge 252.0 < 2.4 x 126.0 expected ok orders (3 hops)", obs.problems)
        self.assertIn("redis=120 (0.95 per ok order) kafka=0 (0.00 per ok order) rabbitmq=120 (0.95 per ok order)",
                      obs.detail)

    def test_each_hop_needs_its_own_share(self) -> None:
        # Review MEDIUM-2: the aggregate passes (378 >= 302.4) while the Kafka hop lost half.
        base = [("demo-go-worker", "demo-go-api", "", "false", 126), ("demo-go-api", "demo-go-backend", "", "false", 126),
                ("demo-go-api", "demo-go-worker", "messaging_system", "false", 378)]
        b = self.edges(*base, search=[(('"kafka"', "link:spanID != nil"), [{"traceID": "a"}] * 63)])
        obs = verify.check_e_edges(b, make_run(), "go", report())["e.edges"]
        self.assertEqual(obs.problems, ["kafka linked CONSUMER traces 63 < 0.8 x 126.0 expected ok orders"])
        b = self.edges(*base, search=[(('"kafka"', "link:spanID != nil"), [{"traceID": "a"}] * 101)])
        self.assertEqual(verify.check_e_edges(b, make_run(), "go", report())["e.edges"].state, "pass")

    def test_a_mongo_edge_alone_fails_e_edge_db(self) -> None:
        mongo = ("demo-go-backend", "demo_mongo_go", "database", "false", 250)
        pg = ("demo-go-backend", "demo_go", "database", "false", 300)
        obs = verify.check_e_edges(self.edges(mongo), make_run(), "go", report())["e.edge.db"]
        self.assertEqual(obs.state, "fail")
        self.assertEqual(obs.problems, ["no connection_type=database edge to the PostgreSQL node demo_go"])
        obs = verify.check_e_edges(self.edges(pg), make_run(), "go", report())["e.edge.db"]
        self.assertEqual(obs.problems, ["no connection_type=database edge to the MongoDB node demo_mongo_go"])
        obs = verify.check_e_edges(self.edges(pg, mongo), make_run(), "go", report())["e.edge.db"]
        self.assertEqual(obs.state, "pass", obs.detail)
        self.assertIn("backend -> demo_go connection_type=database 300.0, backend -> demo_mongo_go "
                      "connection_type=database 250.0", obs.detail)
        # Another language's node or a virtual node does not count.
        obs = verify.check_e_edges(self.edges(pg, ("demo-go-backend", "demo_mongo_node", "database", "false", 9),
                                              ("demo-go-backend", "mongodb", "virtual_node", "false", 9)),
                                   make_run(), "go", report())["e.edge.db"]
        self.assertEqual(obs.state, "fail")


class LegExemplarDbTest(unittest.TestCase):
    """b.db_client and b.mongo_client: selector and exemplar span by db_system_name (MG-D10)."""

    def setUp(self) -> None:
        self.b, self.tid = leg_backends()
        self.run = make_run(instances=instances("go"), exemplar_storage=True)
        spans = leg_spans("go")
        self.pg = next(s.span_id for s in spans if s.name == "INSERT orders")
        self.mongo = leg_span_id("go", "mongo_update")

    def b_obs(self, cell: str, sid: str, lang: str = "go") -> verify.Obs:
        self.b.exemplars = [exemplar_series(f"inst-{lang}-backend", (self.tid, sid))]
        return verify.check_b(self.b, self.run, lang, cell, cache(self.b))

    def test_selectors(self) -> None:
        self.b_obs("b.db_client", self.pg)
        self.b_obs("b.mongo_client", self.mongo)
        qs = [q for k, q in self.b.calls if k == "exemplars"]
        self.assertIn('db_system_name="postgresql"', qs[0])
        self.assertIn('db_system_name="mongodb"', qs[1])
        self.assertEqual(list(verify.EXEMPLAR_CELLS)[:4], ["b.http_server", "b.rpc_server", "b.db_client",
                                                           "b.mongo_client"])

    def test_exemplar_span_system(self) -> None:
        self.assertEqual(self.b_obs("b.db_client", self.pg).state, "pass")
        self.assertEqual(self.b_obs("b.mongo_client", self.mongo).state, "pass")
        obs = self.b_obs("b.db_client", self.mongo)
        self.assertEqual(obs.problems, ["1 of 1 resolved exemplar spans are not a DB CLIENT span of postgresql "
                                        "(db.system.name or db.system)"])
        obs = self.b_obs("b.mongo_client", self.pg)
        self.assertEqual(obs.state, "fail")
        self.assertIn("must be a mongodb DB CLIENT span", obs.detail)

    def test_node_mongo_cell_is_na_with_series(self) -> None:
        e = verify.load_expected()
        self.assertEqual(e["node"]["b.mongo_client"]["expect"], "n/a:upstream-no-sdk-exemplars")
        self.assertTrue(e["node"]["b.mongo_client"]["requires_series"])


class LegExpectedAndPreflightTest(unittest.TestCase):
    def test_expected_cells(self) -> None:
        e = verify.load_expected()
        self.assertEqual(json.loads(verify.EXPECTED_JSON.read_text())["cells"], list(verify.DEMO_CELLS))
        for lang in verify.LANGS:
            for cell in (*verify.MQ_CELLS, "b.mongo_client"):
                want = ("n/a:upstream-no-sdk-exemplars" if lang == "node"
                        and (cell.endswith(".exemplar") or cell == "b.mongo_client") else "pass")
                self.assertEqual(e[lang][cell]["expect"], want, (lang, cell))
                self.assertEqual(e[lang][cell]["requires_series"], want != "pass", (lang, cell))

    def test_backing_pods_and_starts(self) -> None:
        self.assertEqual(verify.BACKING_PODS, "demo-postgres-.*|demo-redis-.*|demo-kafka-.*|demo-rabbitmq-.*|"
                                              "demo-mongo-.*")
        backing = {"items": [
            {"metadata": {"name": "demo-rabbitmq-6c9f7-x2k4p"}, "status": {
                "startTime": "1970-01-01T00:00:10Z",
                "containerStatuses": [{"state": {"running": {"startedAt": "1970-01-01T00:10:00Z"}}}]}},
            {"metadata": {"name": "demo-kafka-5d4-abcde"}, "status": {"startTime": "1970-01-01T00:00:20Z"}},
            {"metadata": {"name": "demo-go-api-5f-abc"}, "status": {"startTime": "1970-01-01T00:00:30Z"}}]}
        apps = pods_json(("demo-go-api-5f-abc", "1970-01-01T00:00:30Z"), ("demo-go-worker-5f-abc", "1970-01-01T00:01:00Z"))

        def kubectl(ctx, args):
            return backing if "app.kubernetes.io/name in" in args[-1] else apps
        out = io.StringIO()
        run = make_run(window_start=1000)
        verify.demo_preflight(FakeBackends(), "k8s01", run, report(out), kubectl=kubectl)
        self.assertEqual(run.backing_starts, {"demo-rabbitmq": 600, "demo-kafka": 20})
        self.assertEqual(run.lang_latest, {"go": 60})
        self.assertIn("preflight backing services (youngest pod start): demo-kafka=20 demo-rabbitmq=600; "
                      "none found for ['demo-postgres', 'demo-redis', 'demo-mongo']", out.getvalue())

        def broken(ctx, args):
            if "app.kubernetes.io/name in" in args[-1]:
                raise verify.QueryError("forbidden")
            return apps
        run = make_run(window_start=1000)
        verify.demo_preflight(FakeBackends(), "k8s01", run, report(out := io.StringIO()), kubectl=broken)
        self.assertEqual(run.backing_error, "forbidden")
        self.assertIn("preflight backing pods unreadable: forbidden", out.getvalue())

    def test_driver_reports_every_leg_cell(self) -> None:
        b = FakeBackends()
        rep = report()
        verify.verify_demo(b, "k8s01", make_run(), rep, cache=cache(b), kubectl=lambda c, a: {"items": []})
        for cell in (*verify.MQ_CELLS, "b.mongo_client"):
            self.assertEqual(rep.cells[("go", cell)], "FAIL", cell)  # empty backends: no data is FAIL
        names = list(verify.DEMO_CELLS)
        self.assertLess(names.index("e.edge.db"), names.index("m.kafka.spans"))
        self.assertLess(names.index("m.rabbitmq.gauge"), names.index("g.secret"))



class LegReviewFixesTest(unittest.TestCase):
    """Independent observability review of MX20 (2026-12-16): MEDIUM-1, L3, L5."""

    def spans_obs(self, datas: list[dict], system: str = "kafka") -> verify.Obs:
        b = FakeBackends()
        hits = []
        for i, data in enumerate(datas):
            data = copy.deepcopy(data)
            tid = f"{i + 1:032x}"
            for batch in data["batches"]:
                for group in batch["scopeSpans"]:
                    for span in group["spans"]:
                        span["traceId"] = _b64(tid)
                        for link in span.get("links") or []:
                            link["traceId"] = _b64(tid)
            b.traces[tid] = data
            hits.append({"traceID": tid, "startTimeUnixNano": str((WEND - 60) * 10**9)})
        b.search.append((('name="demo.drive"',), hits))
        return verify.check_m_spans(b, make_run(), "go", system, cache(b))

    def without(self, *roles: str) -> dict:
        data = leg_fixture("go")
        gone = {_b64(leg_span_id("go", r)) for r in roles}
        for batch in data["batches"]:
            for group in batch["scopeSpans"]:
                group["spans"] = [x for x in group["spans"] if x["spanId"] not in gone]
        return data

    def redelivered(self) -> dict:
        data = leg_fixture("go")
        for batch in data["batches"]:
            for group in batch["scopeSpans"]:
                twin = [copy.deepcopy(x) for x in group["spans"]
                        if x["spanId"] == _b64(leg_span_id("go", "kafka_process"))]
                for x in twin:
                    x["spanId"] = _b64("00000000000000aa")
                group["spans"] += twin
        return data

    def test_one_incomplete_hop_of_five_is_tolerated(self) -> None:
        good = leg_fixture("go")
        obs = self.spans_obs([good] * 4 + [self.without("kafka_process")])
        self.assertEqual(obs.state, "pass", obs.detail)
        self.assertIn("4 complete kafka hops, 1 incomplete", obs.detail)
        self.assertIn("tolerated: kafka: 0 process spans in an ok trace (want 1)", obs.detail)
        obs = self.spans_obs([good] * 4 + [self.redelivered()])  # a redelivery: two process spans
        self.assertEqual(obs.state, "pass", obs.detail)
        self.assertIn("kafka: 2 process spans", obs.detail)

    def test_two_incomplete_or_none_complete_fail(self) -> None:
        good, bad = leg_fixture("go"), self.without("kafka_send", "kafka_process")
        obs = self.spans_obs([good] * 3 + [bad] * 2)
        self.assertEqual(obs.state, "fail")
        self.assertEqual(obs.problems[0], "2 of 5 ok traces lack a complete kafka hop (at most 1, and one complete)")
        self.assertEqual(self.spans_obs([bad]).state, "fail")

    def test_a_shape_problem_in_one_trace_fails(self) -> None:
        tid = _b64(trace_hex(leg_fixture("go")))
        send = {"traceId": tid, "spanId": _b64(leg_span_id("go", "kafka_send"))}
        obs = self.spans_obs([leg_fixture("go")] * 4 + [leg_regress("go", "kafka_process", links=[send, send])])
        self.assertEqual(obs.state, "fail")
        self.assertEqual(obs.problems, ["kafka process: 2 links (want exactly 1)"])

    def test_rabbitmq_process_destination_is_the_full_composite(self) -> None:
        for wrong in ("demo.go.orders.rabbitmq", "demo.go.orders.rabbitmq:order",
                      "x:demo.go.orders.rabbitmq:order:demo.go.orders.rabbitmq"):
            obs = self.spans_obs([leg_regress("go", "rabbitmq_process", attrs={"messaging.destination.name": wrong})],
                                 "rabbitmq")
            self.assertIn(f"rabbitmq process: messaging.destination.name={wrong!r} "
                          "(want 'demo.go.orders.rabbitmq:order:demo.go.orders.rabbitmq')", obs.problems)

    def test_metrics_detail_reports_the_error_share(self) -> None:
        b = FakeBackends()
        b.series = mq_series("go", "kafka")
        b.ranges = mq_ranges(*CheckMMetricsTest.FAMS)
        b.ranges[verify.MQ_SENT + "{"] = [
            {"metric": {}, "values": [[WSTART + 30, "1"], [WEND, "19"]]},
            {"metric": {"error_type": "MESSAGE_TOO_LARGE"}, "values": [[WSTART + 30, "1"], [WEND, "2"]]}]
        obs = verify.check_m_metrics(b, make_run(instances=instances("go")), "go", "kafka")
        self.assertEqual(obs.state, "pass", obs.detail)
        self.assertIn("client_sent_messages_total=0.10", obs.detail)
        self.assertIn("error_type share", obs.detail)


if __name__ == "__main__":
    unittest.main()
