"""Tests for ``verify.py mongo`` (testing/k8s/mongoprobe.py), the MongoDB probe manifests
(testing/k8s/mongo/probe.sh render) and the probe image build script's input checks
(specs/mongodb-instrumentation MT7 and MT9e, design MG-D8).

Standard library unittest; no cluster, no Docker, no registry. The Tempo traces are built in
Tempo's /api/traces shape from the probe contract (testing/k8s/mongo/probe.sh header): a root span
``mongo.probe``, ``mongo.probe.step`` and ``mongo.probe.control`` spans and the MongoDB CLIENT spans
under them. Loki and Prometheus answers are built inline in their API shapes. They are predictions
until the first k8s01 run records real ones (MT7).
"""

from __future__ import annotations

import copy
import io
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
K8S = HERE.parent
sys.path.insert(0, str(K8S))
import mongoprobe  # noqa: E402
import verify  # noqa: E402

RUN = "mt7t1"
NOW = 1_800_000_000
ROOT_START = NOW - 600
ROOT_SECONDS = 30
TRACE = "0af7651916cd43dd8448eb211c80319c"
RS3_ADDRESS = "m.probe-mongo-rs3:27017,m.probe-mongo-rs3:27018,m.probe-mongo-rs3:27019"
ORDER = (("control", "reset"), ("step", "seed"), ("step", "find"), ("step", "cursor"),
         ("control", "retry_find"), ("step", "retry_find"), ("control", "failpoint_error"),
         ("step", "failpoint_error"), ("step", "duplicate_insert"), ("step", "duplicate_bulk"),
         ("step", "transaction"), ("step", "abort"), ("step", "change_stream"),
         ("control", "cancelled_find"), ("step", "cancelled_find"), ("step", "timeout"),
         ("control", "sensitive"), ("step", "sensitive"))
IDLE_GETMORES = 3
DOTNET_SENSITIVE_TYPE = "MongoDB.Driver.MongoCommandException"
SELECTION_TYPE = "pymongo.errors.ServerSelectionTimeoutError"
VIRTUAL = mongoprobe.VIRTUAL_MONGODB


def _kv(key: str, value) -> dict:
    if isinstance(value, int):
        return {"key": key, "value": {"intValue": str(value)}}
    return {"key": key, "value": {"stringValue": value}}


def _span(sid: str, parent: str, name: str, kind: int, attrs: dict, start: int, end: int,
          status: int = 0, events: list | None = None) -> dict:
    return {"traceId": TRACE, "spanId": sid, "parentSpanId": parent, "name": name, "kind": kind,
            "startTimeUnixNano": str(start), "endTimeUnixNano": str(end),
            "status": {"code": status, "message": ""},
            "attributes": [_kv(k, v) for k, v in attrs.items()],
            "events": [{"name": n, "attributes": [_kv(k, v) for k, v in a.items()]} for n, a in events or []]}


class TraceBuilder:
    """A passing probe trace of one variant (the MongoDB spans keep their ids in ``db_ids``)."""

    def __init__(self, variant: str) -> None:
        self.variant = variant
        self.lang, self.leg = mongoprobe.VARIANTS[variant]
        self.address = mongoprobe.RS1_ADDRESS if self.leg == "rs1" else RS3_ADDRESS
        self.coll = mongoprobe.collection_of(variant)
        self.next_id = 0
        self.clock = ROOT_START * 10**9
        self.app: list[dict] = []
        self.db: list[dict] = []
        self.pseudo: list[dict] = []
        self.db_ids: dict[str, list[str]] = {}

    def nid(self) -> str:
        self.next_id += 1
        return f"{self.next_id:016x}"

    def tick(self, ns: int = 10**7) -> int:
        self.clock += ns
        return self.clock

    def db_span(self, parent: str, where: str, op: str) -> None:
        """One MongoDB CLIENT span of step or control ``where``."""
        is_control = op == mongoprobe.CONTROL_OP
        ns = mongoprobe.ADMIN if is_control else mongoprobe.expected_namespace(where, op)
        attrs: dict = {"db.system.name": "mongodb", "db.system": "mongodb", "db.operation.name": op,
                       "server.address": self.address}
        coll = None
        if is_control or (self.lang, where) not in mongoprobe.PEERLESS:
            # The topology member (MG-D2, corrected 2026-12-11), never the socket IP.
            attrs["network.peer.address"] = mongoprobe.member_host(self.leg)
            attrs["network.peer.port"] = int(mongoprobe.MEMBER_PORTS[self.leg][-1])
        if ns:
            attrs["db.namespace"] = ns
            runcommand = not is_control and (self.lang, where) in mongoprobe.RUNCOMMAND_STEPS
            coll = self.coll if op in mongoprobe.COLLECTION_OPS and not runcommand else None
            if coll:
                attrs["db.collection.name"] = coll
        name = f"{op} {coll or ns}" if ns else f"{op} {self.address}"
        status, events, duration = 0, [], 10**7
        if not is_control:
            if where == "cursor":
                attrs[mongoprobe.CURSOR_KEY] = 4242
            if where in mongoprobe.FAILING:
                code = mongoprobe.FAILING[where]
                status = 2
                if code is None:
                    attrs["error.type"] = SELECTION_TYPE
                elif self.lang == "dotnet" and where == "sensitive":
                    attrs["error.type"] = DOTNET_SENSITIVE_TYPE
                else:
                    attrs["error.type"] = code
                    attrs["db.response.status_code"] = code
                events.append(("exception", {"exception.type": "SomeError"}))
            if where == "duplicate_bulk":
                attrs["db.operation.batch.size"] = 3
            if where == "retry_find":
                events.append((mongoprobe.ATTEMPT_EVENT, {
                    "error.type": "6", "db.response.status_code": "6",
                    "network.peer.address": mongoprobe.member_host(self.leg),
                    "network.peer.port": int(mongoprobe.MEMBER_PORTS[self.leg][0])}))
                duration = 250 * 10**6
        sid = self.nid()
        start = self.tick()
        self.db.append(_span(sid, parent, name, 3, attrs, start, self.tick(duration), status, events))
        # Controls share names with steps (retry_find, failpoint_error, cancelled_find, sensitive):
        # their spans are kept under "control <name>" so a step's mutation never hits its control.
        self.db_ids.setdefault(f"control {where}" if is_control else where, []).append(sid)

    def build(self) -> dict:
        root = self.nid()
        steps = dict(mongoprobe.steps_of(self.variant))
        order = list(ORDER) + ([("step", "selection")] if self.lang == "python" else [])
        for kind, name in order:
            sid = self.nid()
            key = mongoprobe.STEP_KEY if kind == "step" else mongoprobe.CONTROL_KEY
            span_name = mongoprobe.STEP_SPAN if kind == "step" else mongoprobe.CONTROL_SPAN
            self.app.append(_span(sid, root, span_name, 1, {key: name}, self.tick(), self.tick()))
            if kind == "control":
                self.db_span(sid, name, mongoprobe.CONTROL_OP)
                continue
            ops = list(steps[name])
            if name == "change_stream":
                ops += [mongoprobe.GETMORE] * IDLE_GETMORES
            parent = sid
            if self.lang == "dotnet" and name in ("transaction", "abort"):
                parent = self.nid()
                # INTERNAL, Unset (owner ruling 2026-12-11, run mt7a).
                self.pseudo.append(_span(parent, sid, mongoprobe.PSEUDO_SPAN, 1, {}, self.tick(), self.tick()))
            for op in ops:
                self.db_span(parent, name, op)
        self.app.insert(0, _span(root, "", mongoprobe.ROOT_SPAN, 1, {}, ROOT_START * 10**9, self.tick()))
        resource = {"attributes": [_kv("service.name", mongoprobe.svc(self.variant)), _kv("otel_libs.run", RUN)]}
        scope = mongoprobe.SPAN_SCOPE[self.lang]
        return {"batches": [{"resource": resource, "scopeSpans": [
            {"scope": {"name": "mongo-probe"}, "spans": self.app},
            {"scope": {"name": scope}, "spans": self.db + self.pseudo}]}]}


def built(variant: str = "go-rs1") -> tuple[TraceBuilder, dict]:
    tb = TraceBuilder(variant)
    return tb, tb.build()


def lay(data: dict, variant: str = "go-rs1") -> mongoprobe.Layout:
    return mongoprobe.layout(variant, verify.parse_trace(data), mongoprobe.span_times(data))


def db_spans(data: dict) -> list[dict]:
    return data["batches"][0]["scopeSpans"][1]["spans"]


def find_db(data: dict, sid: str) -> dict:
    return next(s for s in db_spans(data) if s["spanId"] == sid)


def set_attr(span: dict, key: str, value) -> None:
    span["attributes"] = [kv for kv in span["attributes"] if kv["key"] != key]
    if value is not None:
        span["attributes"].append(_kv(key, value))


def records_for(data: dict, variant: str) -> list[tuple[dict, str]]:
    """One ERROR record per ERROR MongoDB span (the sensitive one without a body), newest first."""
    layout = lay(data, variant)
    out = []
    for s in layout.all_db():
        if s.status != "error":
            continue
        line = "" if layout.where(s) == "sensitive" else "server error text"
        out.append(({"trace_id": TRACE, "span_id": s.span_id, "severity_number": "17", "flags": "01",
                     "db_system_name": "mongodb"}, line))
    return list(reversed(out))


def histogram_for(data: dict, variant: str) -> list[dict]:
    out = []
    for (err, ns), n in mongoprobe.trace_points(lay(data, variant)).items():
        m = {"__name__": "db_client_operation_duration_seconds_count", "db_system_name": "mongodb",
             "otel_scope_name": mongoprobe.HELPER_SCOPE, "instance": "inst-1"}
        if ns:
            m["db_namespace"] = ns
        if err:
            m["error_type"] = err
            if err.isdigit():
                m["db_response_status_code"] = err
        out.append({"metric": m, "value": [NOW, str(n)]})
    return out


def _edge_series(variant: str, counts: dict[tuple[str, str], int]) -> list[dict]:
    return [{"metric": {"client": mongoprobe.svc(variant), "server": srv, "connection_type": ct},
             "values": [[ROOT_START + 30, str(n)], [ROOT_START + 60, str(n)]]} for (srv, ct), n in counts.items()]


def edges_for(data: dict, variant: str, extra: dict | None = None, *, failed: bool = False,
              other: dict | None = None) -> list[dict]:
    """The connector's counters of a passing run: requests (or failed requests) per database node, plus
    the language's other edges (Python: its selection failure on the ``mongodb`` virtual node).
    ``extra`` replaces database nodes, ``other`` replaces (server, connection_type) edges."""
    counts: dict[tuple[str, str], int] = {}
    for s in lay(data, variant).all_db():
        node = mongoprobe.node_of(s, mongoprobe.Connector())
        if node and (not failed or s.status == "error"):
            counts[(node, "database")] = counts.get((node, "database"), 0) + 1
    lang = mongoprobe.lang_of(variant)
    counts.update((mongoprobe.OTHER_FAILED_EDGES if failed else mongoprobe.OTHER_EDGES).get(lang, {}))
    counts.update({(node, "database"): n for node, n in (extra or {}).items()})
    counts.update(other or {})
    return _edge_series(variant, counts)


class FakeBackends:
    """The reads mongoprobe makes, from canned answers; records every query."""

    def __init__(self, data: dict, variant: str = "go-rs1", *, records=None, hist=None, edges=None,
                 failed=None, exemplars=None, series=None, flags: str = "exemplar-storage", fail=None) -> None:
        self.records = records if records is not None else records_for(data, variant)
        self.hist = hist if hist is not None else histogram_for(data, variant)
        self.edges = edges if edges is not None else edges_for(data, variant)
        self.failed = failed if failed is not None else edges_for(data, variant, failed=True)
        self.exemplars = exemplars if exemplars is not None else []
        self.series = series if series is not None else []
        self.flags = flags
        self.fail = fail
        self.queries: list[str] = []

    def _maybe_fail(self) -> None:
        if self.fail:
            raise self.fail("backend down")

    def prom_status(self, which: str) -> dict:
        self._maybe_fail()
        return {"enable-feature": self.flags}

    def prom_query(self, q: str, at: int) -> list[dict]:
        self._maybe_fail()
        self.queries.append(q)
        if q.startswith("last_over_time(target_info"):
            return [{"metric": {"job": "mongo-probe-x", "instance": "inst-1"}, "value": [at, "1"]}]
        if q.startswith("max_over_time(db_client_operation_duration_seconds_count"):
            return self.hist
        if q.startswith("sum(increase(otelcol_connector_servicegraph_expired_edges"):
            return [{"metric": {}, "value": [at, "2"]}]
        raise AssertionError(f"unexpected query {q}")

    def prom_series(self, match: str, start: int, end: int) -> list[dict]:
        self._maybe_fail()
        return self.series

    def prom_exemplars(self, q: str, start: int, end: int) -> list[dict]:
        self._maybe_fail()
        self.queries.append(q)
        return self.exemplars

    def prom_query_range(self, q: str, start: int, end: int, step: int) -> list[dict]:
        self._maybe_fail()
        self.queries.append(q)
        if q.startswith(mongoprobe.FAILED_EDGE_METRIC + "{"):
            return self.failed
        if q.startswith("traces_service_graph_request_total{"):
            return self.edges
        raise AssertionError(f"unexpected range query {q}")

    def loki_lines(self, q: str, start: int, end: int, limit: int = 50) -> list[tuple[dict, str]]:
        self._maybe_fail()
        self.queries.append(q)
        return self.records


class FakeGuard:
    """soakextras.TempoGuard's interface over one canned trace; counts the reads."""

    def __init__(self, data: dict | None, start_s: int = ROOT_START, error: Exception | None = None) -> None:
        self.data = data
        self.start_s = start_s
        self.error = error
        self.reads = 0

    def search(self, q: str, start: int, end: int, limit: int) -> list[dict]:
        self.reads += 1
        if self.error:
            raise self.error
        if self.data is None:
            return []
        return [{"traceID": TRACE.lstrip("0"), "startTimeUnixNano": str(self.start_s * 10**9),
                 "durationMs": ROOT_SECONDS * 1000}]

    def trace(self, tid: str):
        self.reads += 1
        if self.error:
            raise self.error
        return self.data


class FakeReader:
    def __init__(self, cr: dict | None = None, error: Exception | None = None) -> None:
        self.cr = cr if cr is not None else {"spec": {"config": {"connectors": {
            "service_graph": {"database_name_attributes": ["db.name", "db.namespace"]}}}}}
        self.error = error

    def kget(self, args: list[str]) -> dict:
        if self.error:
            raise self.error
        return self.cr


def exemplar_answer(span_id: str, instance: str = "inst-1") -> list[dict]:
    return [{"seriesLabels": {"instance": instance},
             "exemplars": [{"labels": {"trace_id": TRACE, "span_id": span_id}, "value": "0.01"}]}]


class QuietReport(mongoprobe.MongoReport):
    def __init__(self) -> None:
        super().__init__(mongoprobe.load_expected(), out=io.StringIO())


class ExpectedFileTests(unittest.TestCase):
    def test_file_loads_with_every_variant_and_cell(self):
        e = mongoprobe.load_expected()
        self.assertEqual(sorted(e), sorted(mongoprobe.VARIANTS))
        for variant, cells in e.items():
            self.assertEqual(sorted(cells), sorted(mongoprobe.CELLS))
            want = "n/a:upstream-no-sdk-exemplars" if variant.startswith("node-") else "pass"
            self.assertEqual(cells["exemplar"]["expect"], want)

    def test_variants_cover_both_legs(self):
        self.assertEqual(len(mongoprobe.VARIANTS), 8)
        self.assertEqual(mongoprobe.VARIANTS["dotnet-rs3"], ("dotnet", "rs3"))


class TraceCellTests(unittest.TestCase):
    def cells(self, variant: str, data: dict) -> dict[str, verify.Obs]:
        layout = lay(data, variant)
        return {"span": mongoprobe.check_span(layout), "per_call": mongoprobe.check_per_call(layout),
                "attempt": mongoprobe.check_attempt(layout), "failure": mongoprobe.check_failure(layout)}

    def test_every_variant_passes_on_the_contract_trace(self):
        for variant in mongoprobe.VARIANTS:
            with self.subTest(variant=variant):
                _, data = built(variant)
                for cell, obs in self.cells(variant, data).items():
                    self.assertEqual(obs.state, verify.OBS_PASS, f"{cell}: {obs.detail}")

    def test_layout_counts_idle_getmores_and_dotnet_pseudo_spans(self):
        _, data = built("dotnet-rs1")
        layout = lay(data, "dotnet-rs1")
        self.assertEqual(layout.getmores_idle(), IDLE_GETMORES)
        self.assertEqual(len(layout.pseudo), 2)
        self.assertEqual(layout.outside, [])
        self.assertEqual(mongoprobe._ops(layout.db["transaction"]), ["insert", "update", "commitTransaction"])

    def test_dotnet_client_or_ok_pseudo_span_fails_per_call(self):
        # The driver's own shape (CLIENT, Ok) is what the helper rewrites: an old image fails here.
        for kind, status in ((3, 0), (1, 1)):
            with self.subTest(kind=kind, status=status):
                tb, data = built("dotnet-rs1")
                tb.pseudo[0]["kind"] = kind
                tb.pseudo[0]["status"]["code"] = status
                obs = mongoprobe.check_per_call(lay(data, "dotnet-rs1"))
                self.assertEqual(obs.state, verify.OBS_FAIL)
                self.assertIn("1 transaction pseudo spans not INTERNAL and Unset", obs.detail)

    def test_command_span_in_a_step_fails_per_call(self):
        tb, data = built()
        extra = copy.deepcopy(find_db(data, tb.db_ids["find"][0]))
        extra["spanId"] = "00000000000fffff"
        db_spans(data).append(extra)
        obs = mongoprobe.check_per_call(lay(data))
        self.assertEqual(obs.state, verify.OBS_FAIL)
        self.assertIn("find: operations ['find', 'find']", obs.detail)

    def test_span_outside_steps_and_missing_control_fail(self):
        tb, data = built()
        db_spans(data)[0]["parentSpanId"] = "0000000000000001"  # the reset control's command under the root
        obs = mongoprobe.check_per_call(lay(data))
        self.assertEqual(obs.state, verify.OBS_FAIL)
        self.assertIn("outside the steps and controls", obs.detail)
        self.assertIn("control reset: operations []", obs.detail)

    def test_span_shape_regressions(self):
        tb, data = built("go-rs1")
        s = find_db(data, tb.db_ids["find"][0])
        set_attr(s, "db.query.text", "{}")
        set_attr(s, "server.address", "10.0.0.7")
        s["name"] = "find"
        commit = find_db(data, tb.db_ids["transaction"][2])
        set_attr(commit, "db.namespace", "otelmongo_probe")
        obs = mongoprobe.check_span(lay(data))
        self.assertEqual(obs.state, verify.OBS_FAIL)
        for needle in ("db.query.text present", "server.address='10.0.0.7'", "name 'find'",
                       "db.namespace='otelmongo_probe' (want 'admin')"):
            self.assertIn(needle, obs.detail)

    def test_peer_is_the_topology_member_on_every_span(self):
        # M1 of run mt7a: Node.js reported the socket IP (10.244.73.207) where the others report the member.
        cases = (("node-rs3", "find", "network.peer.address", "10.244.73.207",
                  "find find: network.peer.address='10.244.73.207' (want 'm.probe-mongo-rs3', an IP, not the "
                  "topology member; MG-D2)"),
                 ("go-rs1", "seed", "network.peer.address", "m.probe-mongo-rs1:27017",
                  "seed delete: network.peer.address='m.probe-mongo-rs1:27017' (want 'm.probe-mongo-rs1', the "
                  "topology member"),
                 ("python-rs1", "cursor", "network.peer.address", None, "cursor find: network.peer.address=None"),
                 ("dotnet-rs3", "find", "network.peer.port", 27020, "find find: network.peer.port='27020' (want one of"),
                 ("go-rs1", "control reset", "network.peer.address", "::1",
                  "control reset configureFailPoint: network.peer.address='::1' (want 'm.probe-mongo-rs1', an IP"))
        for variant, where, key, value, needle in cases:
            with self.subTest(variant=variant, where=where, value=value):
                tb, data = built(variant)
                set_attr(find_db(data, tb.db_ids[where][0]), key, value)
                obs = mongoprobe.check_span(lay(data, variant))
                self.assertEqual(obs.state, verify.OBS_FAIL)
                self.assertIn(needle, obs.detail)
        _, data = built("go-rs3")
        self.assertIn("network.peer ['m.probe-mongo-rs3:27019']", mongoprobe.check_span(lay(data, "go-rs3")).detail)

    def test_peerless_spans_are_pinned(self):
        # Python's selection failure carries no peer; one that appears fails (the .NET sensitive command
        # has its peer since review L2, 2026-12-11, and is checked like Go's below).
        for variant, where in (("python-rs1", "selection"),):
            with self.subTest(variant=variant):
                tb, data = built(variant)
                set_attr(find_db(data, tb.db_ids[where][0]), "network.peer.address", "m.probe-mongo-rs1")
                obs = mongoprobe.check_span(lay(data, variant))
                self.assertEqual(obs.state, verify.OBS_FAIL)
                self.assertIn("['network.peer.address'] present (recorded without a peer", obs.detail)
        for variant in ("go-rs1", "dotnet-rs1"):  # the Go and .NET sensitive commands are not exempt
            with self.subTest(variant=variant):
                tb, data = built(variant)
                set_attr(find_db(data, tb.db_ids["sensitive"][0]), "network.peer.address", None)
                self.assertIn("sensitive createUser: network.peer.address=None",
                              mongoprobe.check_span(lay(data, variant)).detail)

    def test_go_timeout_is_a_runcommand_without_a_collection(self):
        tb, data = built("go-rs1")
        timeout = find_db(data, tb.db_ids["timeout"][0])
        self.assertEqual(timeout["name"], "find otelmongo_probe")
        self.assertEqual(mongoprobe.check_span(lay(data)).state, verify.OBS_PASS)
        set_attr(timeout, "db.collection.name", "items_go")
        timeout["name"] = "find items_go"
        obs = mongoprobe.check_span(lay(data))
        self.assertIn("timeout find: db.collection.name='items_go' (want None)", obs.detail)
        tb, data = built("node-rs1")  # elsewhere the timeout find names its collection
        self.assertEqual(find_db(data, tb.db_ids["timeout"][0])["name"], "find items_node")

    def test_attempt_event_peer_is_the_member(self):
        for value, needle in (("10.244.73.207", "an IP, not the topology member"), (None, "network.peer.address=None")):
            with self.subTest(value=value):
                tb, data = built("node-rs1")
                retry = find_db(data, tb.db_ids["retry_find"][0])
                event = next(e for e in retry["events"] if e["name"] == mongoprobe.ATTEMPT_EVENT)
                set_attr(event, "network.peer.address", value)
                obs = mongoprobe.check_attempt(lay(data, "node-rs1"))
                self.assertEqual(obs.state, verify.OBS_FAIL)
                self.assertIn(f"retry_find attempt event: network.peer.address={value!r}", obs.detail)
                self.assertIn(needle, obs.detail)

    def test_wrong_scope_fails(self):
        _, data = built("dotnet-rs1")
        data["batches"][0]["scopeSpans"][1]["scope"]["name"] = mongoprobe.HELPER_SCOPE
        obs = mongoprobe.check_span(lay(data, "dotnet-rs1"))
        self.assertEqual(obs.state, verify.OBS_FAIL)
        self.assertIn("want 'MongoDB.Driver'", obs.detail)

    def test_missing_cursor_id_fails(self):
        tb, data = built("dotnet-rs1")
        set_attr(find_db(data, tb.db_ids["cursor"][1]), mongoprobe.CURSOR_KEY, None)
        obs = mongoprobe.check_span(lay(data, "dotnet-rs1"))
        self.assertEqual(obs.state, verify.OBS_FAIL)
        self.assertIn("db.mongodb.cursor_id", obs.detail)

    def test_attempt_event_regressions(self):
        tb, data = built()
        retry = find_db(data, tb.db_ids["retry_find"][0])
        retry["events"] = [e for e in retry["events"] if e["name"] != mongoprobe.ATTEMPT_EVENT]
        self.assertIn("0 attempt events (want 1)", mongoprobe.check_attempt(lay(data)).detail)
        tb, data = built()
        other = find_db(data, tb.db_ids["find"][0])
        other["events"].append({"name": mongoprobe.ATTEMPT_EVENT, "attributes": []})
        self.assertIn("attempt events (want 0)", mongoprobe.check_attempt(lay(data)).detail)
        tb, data = built()
        retry = find_db(data, tb.db_ids["retry_find"][0])
        retry["endTimeUnixNano"] = str(int(retry["startTimeUnixNano"]) + 10**6)
        self.assertIn("want >= 0.2s", mongoprobe.check_attempt(lay(data)).detail)

    def test_failure_regressions(self):
        tb, data = built()
        set_attr(find_db(data, tb.db_ids["duplicate_insert"][0]), "error.type", "MongoError")
        set_attr(find_db(data, tb.db_ids["duplicate_bulk"][0]), "db.operation.batch.size", None)
        cancelled = find_db(data, tb.db_ids["cancelled_find"][0])
        cancelled["status"]["code"] = 2
        obs = mongoprobe.check_failure(lay(data))
        self.assertEqual(obs.state, verify.OBS_FAIL)
        for needle in ("duplicate_insert: error.type='MongoError'", "db.operation.batch.size=None",
                       "cancelled_find: 1 ERROR spans"):
            self.assertIn(needle, obs.detail)

    def test_every_timeout_needs_50_and_sensitive_needs_a_code(self):
        # M2 of run mt7a: the Go probe sends maxTimeMS itself; a client-side type is no longer accepted.
        for etype in ("context.deadlineExceededError", "go.mongodb.org/mongo-driver/v2/mongo.CommandError"):
            with self.subTest(etype=etype):
                tb, data = built("go-rs1")
                timeout = find_db(data, tb.db_ids["timeout"][0])
                set_attr(timeout, "error.type", etype)
                set_attr(timeout, "db.response.status_code", None)
                obs = mongoprobe.check_failure(lay(data))
                self.assertEqual(obs.state, verify.OBS_FAIL)
                self.assertIn(f"timeout: error.type={etype!r} (want '50')", obs.detail)
        tb, data = built("go-rs1")
        set_attr(find_db(data, tb.db_ids["sensitive"][0]), "db.response.status_code", None)
        self.assertIn("sensitive: db.response.status_code=None", mongoprobe.check_failure(lay(data)).detail)
        tb, data = built("node-rs1")
        set_attr(find_db(data, tb.db_ids["timeout"][0]), "error.type", "MongoServerError")
        self.assertIn("timeout: error.type='MongoServerError'", mongoprobe.check_failure(lay(data, "node-rs1")).detail)

    def test_no_db_span_is_nodata(self):
        _, data = built()
        data["batches"][0]["scopeSpans"][1]["spans"] = []
        layout = lay(data)
        for check in (mongoprobe.check_span, mongoprobe.check_attempt, mongoprobe.check_failure):
            self.assertEqual(check(layout).state, verify.OBS_NODATA)


class RecordTests(unittest.TestCase):
    def test_one_record_per_failure_and_loki_to_tempo(self):
        _, data = built()
        layout = lay(data)
        recs = mongoprobe.Records(lines=records_for(data, "go-rs1"))
        self.assertEqual(mongoprobe.check_record(recs, layout).state, verify.OBS_PASS)
        cache = verify.TraceCache(FakeGuardTempo(data))
        obs = mongoprobe.check_loki_tempo(recs, cache, "go-rs1")
        self.assertEqual(obs.state, verify.OBS_PASS, obs.detail)

    def test_missing_extra_and_sensitive_text_fail(self):
        _, data = built()
        layout = lay(data)
        lines = records_for(data, "go-rs1")
        sensitive = next(i for i, (lb, _) in enumerate(lines) if layout.where(
            next(s for s in layout.all_db() if s.span_id == lb["span_id"])) == "sensitive")
        lines[sensitive] = (lines[sensitive][0], "createUser failed")
        # Newest first: the last line is the oldest failure's (failpoint_error) record.
        lines = lines[:-1] + [({"trace_id": TRACE, "span_id": layout.db["find"][0].span_id,
                                "severity_number": "17"}, "x")]
        obs = mongoprobe.check_record(mongoprobe.Records(lines=lines), layout)
        self.assertEqual(obs.state, verify.OBS_FAIL)
        self.assertIn("failpoint_error: 0 ERROR records at the span", obs.detail)
        self.assertIn("sensitive: the record has a body", obs.detail)
        self.assertIn("records at spans that did not fail", obs.detail)

    def test_query_error_and_no_sampled_record(self):
        _, data = built()
        layout = lay(data)
        self.assertEqual(mongoprobe.check_record(mongoprobe.Records(error="down"), layout).state, verify.OBS_ERROR)
        unsampled = [({**lb, "flags": "00"}, ln) for lb, ln in records_for(data, "go-rs1")]
        obs = mongoprobe.check_loki_tempo(mongoprobe.Records(lines=unsampled), verify.TraceCache(None), "go-rs1")
        self.assertEqual(obs.state, verify.OBS_NODATA)


class FakeGuardTempo:
    """A Backends-like object with tempo_trace only (TraceCache's reader)."""

    def __init__(self, data: dict) -> None:
        self.data = data

    def tempo_trace(self, tid: str):
        return self.data


class MetricTests(unittest.TestCase):
    WIN = mongoprobe.Window(run=RUN, start=ROOT_START - 60, end=ROOT_START + ROOT_SECONDS + 150, now=NOW)
    PAIRS = {("mongo-probe-x", "inst-1")}

    def test_histogram_one_point_per_span(self):
        _, data = built("python-rs3")
        b = FakeBackends(data, "python-rs3")
        obs = mongoprobe.check_histogram(b, self.WIN, "python-rs3", self.PAIRS, lay(data, "python-rs3"))
        self.assertEqual(obs.state, verify.OBS_PASS, obs.detail)

    def test_histogram_regressions(self):
        _, data = built()
        hist = histogram_for(data, "go-rs1")
        hist[0]["value"][1] = "99"
        hist[1]["metric"]["network_peer_address"] = "10.0.0.7"
        obs = mongoprobe.check_histogram(FakeBackends(data, hist=hist), self.WIN, "go-rs1", self.PAIRS, lay(data))
        self.assertEqual(obs.state, verify.OBS_FAIL)
        self.assertIn("99 points", obs.detail)
        self.assertIn("network_peer_address", obs.detail)
        self.assertEqual(mongoprobe.check_histogram(FakeBackends(data), self.WIN, "go-rs1", set(), lay(data)).state,
                         verify.OBS_NODATA)

    def test_edge_counts_one_request_per_span_by_node(self):
        _, data = built()
        out = QuietReport()
        obs = mongoprobe.check_edge(FakeBackends(data), self.WIN, lay(data), mongoprobe.Connector(), out)
        self.assertEqual(obs.state, verify.OBS_PASS, obs.detail)
        self.assertIn("admin=+", obs.detail)
        self.assertIn("otelmongo_probe=+", obs.detail)

    def test_edge_off_by_one_and_unexpected_node_fail(self):
        _, data = built()
        edges = edges_for(data, "go-rs1", extra={"admin": 99, "mongodb": 1})
        obs = mongoprobe.check_edge(FakeBackends(data, edges=edges), self.WIN, lay(data), mongoprobe.Connector(),
                                    QuietReport())
        self.assertEqual(obs.state, verify.OBS_FAIL)
        self.assertIn("requests node admin: +99 (want +7)", obs.detail)
        self.assertIn("requests unexpected database node mongodb: +1 (want +0)", obs.detail)

    def test_python_selection_is_exactly_one_failed_request_to_the_mongodb_virtual_node(self):
        # L4 of run mt7a: asserted, not recorded; every other language has no such edge.
        _, data = built("python-rs1")
        rep = QuietReport()
        obs = mongoprobe.check_edge(FakeBackends(data, "python-rs1"), self.WIN, lay(data, "python-rs1"),
                                    mongoprobe.Connector(), rep)
        self.assertEqual(obs.state, verify.OBS_PASS, obs.detail)
        self.assertIn("mongodb[virtual_node]=+1/1 failed", obs.detail)
        self.assertIn("shared virtual node 'mongodb'", rep.out.getvalue())
        for edges, failed, needle in (
                ({VIRTUAL: 0}, None, "requests edge mongodb[virtual_node] that is not a database edge: +0 (want +1)"),
                ({VIRTUAL: 2}, {VIRTUAL: 2}, "requests edge mongodb[virtual_node] that is not a database edge: +2"),
                (None, {VIRTUAL: 0}, "failed edge mongodb[virtual_node] that is not a database edge: +0 (want +1)")):
            with self.subTest(edges=edges, failed=failed):
                b = FakeBackends(data, "python-rs1",
                                 edges=edges_for(data, "python-rs1", other=edges) if edges else None,
                                 failed=edges_for(data, "python-rs1", failed=True, other=failed) if failed else None)
                obs = mongoprobe.check_edge(b, self.WIN, lay(data, "python-rs1"), mongoprobe.Connector(), QuietReport())
                self.assertEqual(obs.state, verify.OBS_FAIL)
                self.assertIn(needle, obs.detail)

    def test_other_edges_are_zero_for_go_node_and_dotnet(self):
        # M3 / H1 of run mt7a: a .NET `unknown` virtual node (the transaction span) or any other edge fails.
        for variant in ("go-rs3", "node-rs1", "dotnet-rs1", "dotnet-rs3"):
            with self.subTest(variant=variant):
                _, data = built(variant)
                self.assertEqual(mongoprobe.check_edge(FakeBackends(data, variant), self.WIN, lay(data, variant),
                                                       mongoprobe.Connector(), QuietReport()).state, verify.OBS_PASS)
                b = FakeBackends(data, variant, edges=edges_for(data, variant, other={("unknown", "virtual_node"): 2}))
                obs = mongoprobe.check_edge(b, self.WIN, lay(data, variant), mongoprobe.Connector(), QuietReport())
                self.assertEqual(obs.state, verify.OBS_FAIL)
                self.assertIn("requests edge unknown[virtual_node] that is not a database edge: +2 (want +0)",
                              obs.detail)

    def test_failed_edges_are_one_per_error_span_five_per_variant(self):
        _, data = built("go-rs1")
        self.assertIn("failed otelmongo_probe=+5",
                      mongoprobe.check_edge(FakeBackends(data), self.WIN, lay(data), mongoprobe.Connector(),
                                            QuietReport()).detail)
        for extra, needle in (({"otelmongo_probe": 4}, "failed node otelmongo_probe: +4 (want +5)"),
                              ({"admin": 1}, "failed unexpected database node admin: +1 (want +0)")):
            with self.subTest(extra=extra):
                b = FakeBackends(data, failed=edges_for(data, "go-rs1", extra, failed=True))
                obs = mongoprobe.check_edge(b, self.WIN, lay(data), mongoprobe.Connector(), QuietReport())
                self.assertEqual(obs.state, verify.OBS_FAIL)
                self.assertIn(needle, obs.detail)
        # A failing step that is not ERROR: the database nodes lose one failed request.
        tb, data = built("go-rs1")
        find_db(data, tb.db_ids["duplicate_insert"][0])["status"]["code"] = 0
        obs = mongoprobe.check_edge(FakeBackends(data), self.WIN, lay(data), mongoprobe.Connector(), QuietReport())
        self.assertIn("4 ERROR spans on database nodes (want 5", obs.detail)

    def test_a_span_without_a_node_fails_outside_python(self):
        tb, data = built("node-rs1")
        set_attr(find_db(data, tb.db_ids["find"][0]), "db.namespace", None)
        obs = mongoprobe.check_edge(FakeBackends(data, "node-rs1"), self.WIN, lay(data, "node-rs1"),
                                    mongoprobe.Connector(), QuietReport())
        self.assertEqual(obs.state, verify.OBS_FAIL)
        self.assertIn("1 CLIENT span(s) without db.name/db.namespace ['find items_node']", obs.detail)

    def test_edge_query_error(self):
        _, data = built()
        obs = mongoprobe.check_edge(FakeBackends(data, fail=verify.QueryError), self.WIN, lay(data),
                                    mongoprobe.Connector(), QuietReport())
        self.assertEqual(obs.state, verify.OBS_ERROR)

    def test_exemplar_must_name_an_operation_span(self):
        tb, data = built()
        cache = verify.TraceCache(FakeGuardTempo(data))
        b = FakeBackends(data, exemplars=exemplar_answer(tb.db_ids["find"][0]))
        obs = mongoprobe.check_exemplar(b, self.WIN, "go-rs1", self.PAIRS, cache, True, "")
        self.assertEqual(obs.state, verify.OBS_PASS, obs.detail)
        root = data["batches"][0]["scopeSpans"][0]["spans"][0]["spanId"]
        b = FakeBackends(data, exemplars=exemplar_answer(root))
        obs = mongoprobe.check_exemplar(b, self.WIN, "go-rs1", self.PAIRS, cache, True, "")
        self.assertIn("not a MongoDB operation span", obs.detail)
        self.assertEqual(mongoprobe.check_exemplar(b, self.WIN, "go-rs1", self.PAIRS, cache, False, "").state,
                         verify.OBS_BLOCKED)


class ConnectorTests(unittest.TestCase):
    def test_reads_the_mapping_config(self):
        conn = mongoprobe.read_connector(FakeReader({"spec": {"config": {"connectors": {
            "servicegraph/db": {"database_name_attributes": ["db.namespace"]}}}}}))
        self.assertEqual(conn.attributes, ("db.namespace",))
        self.assertIn("servicegraph/db", conn.source)

    def test_reads_the_text_config_in_both_list_forms(self):
        flow = "connectors:\n  servicegraph:\n    database_name_attributes: [db.name, \"db.namespace\"]\n"
        block = "connectors:\n  servicegraph:\n    database_name_attributes:\n      - db.namespace\n      - db.name\n"
        self.assertEqual(mongoprobe.read_connector(FakeReader({"spec": {"config": flow}})).attributes,
                         ("db.name", "db.namespace"))
        self.assertEqual(mongoprobe.read_connector(FakeReader({"spec": {"config": block}})).attributes,
                         ("db.namespace", "db.name"))

    def test_absent_or_unreadable_assumes_the_default(self):
        for reader in (FakeReader({"spec": {"config": {"connectors": {"servicegraph": {}}}}}),
                       FakeReader({"spec": {"config": {}}}), FakeReader({"spec": {"config": "x: 1\n"}}),
                       FakeReader(error=RuntimeError("forbidden"))):
            with self.subTest(reader=reader.cr):
                self.assertEqual(mongoprobe.read_connector(reader).attributes, mongoprobe.DEFAULT_DB_NAME_ATTRIBUTES)

    def test_node_follows_the_list_order(self):
        _, data = built()
        span = lay(data).db["find"][0]
        self.assertEqual(mongoprobe.node_of(span, mongoprobe.Connector()), "otelmongo_probe")
        self.assertIsNone(mongoprobe.node_of(span, mongoprobe.Connector(attributes=("peer.service",))))


class ForeignQueryError(Exception):
    """Stands for __main__.QueryError when verify.py runs as a script."""


QueryError = ForeignQueryError  # main_mongo reads it from the Backends' module (this one)


class MainTests(unittest.TestCase):
    def args(self, **kw):
        base = dict(run=RUN, variants=["go-rs1"], window=3600, settle=120, expected=mongoprobe.EXPECTED,
                    min_interval=6.0, context="k8s01")
        base.update(kw)
        return type("Args", (), base)()

    def run_main(self, b, guard, **kw) -> tuple[int, str]:
        out = io.StringIO()
        saved = sys.stdout
        sys.stdout = out
        try:
            code = mongoprobe.main_mongo(b, self.args(**kw), NOW, guard=guard, reader=FakeReader())
        finally:
            sys.stdout = saved
        return code, out.getvalue()

    def test_all_cells_pass_end_to_end(self):
        tb, data = built()
        b = FakeBackends(data, exemplars=exemplar_answer(tb.db_ids["find"][0]))
        guard = FakeGuard(data)
        code, out = self.run_main(b, guard)
        self.assertEqual(code, 0, out)
        self.assertIn("verify mongo: PASS 9; OK", out)
        self.assertEqual(guard.reads, 2)  # one search, one trace; records and exemplars hit the cache
        self.assertIn("database_name_attributes ['db.name', 'db.namespace']", out)
        self.assertIn(f"{IDLE_GETMORES} getMore span(s)", out)

    def test_dotnet_states_the_pseudo_spans_and_expired_edges(self):
        tb, data = built("dotnet-rs3")
        b = FakeBackends(data, "dotnet-rs3", exemplars=exemplar_answer(tb.db_ids["find"][0]))
        code, out = self.run_main(b, FakeGuard(data), variants=["dotnet-rs3"])
        self.assertEqual(code, 0, out)
        self.assertIn("2 .NET transaction pseudo span(s)", out)
        self.assertIn("gateway-wide expired edges", out)

    def test_node_exemplar_is_na_while_the_series_exist(self):
        _, data = built("node-rs1")
        b = FakeBackends(data, "node-rs1", series=[{"__name__": "db_client_operation_duration_seconds_bucket"}])
        code, out = self.run_main(b, FakeGuard(data), variants=["node-rs1"])
        self.assertEqual(code, 0, out)
        self.assertRegex(out, r"NA\s+node-rs1 exemplar")

    def test_missing_trace_fails_every_cell(self):
        _, data = built()
        code, out = self.run_main(FakeBackends(data), FakeGuard(None))
        self.assertEqual(code, 1)
        self.assertRegex(out, r"FAIL\s+go-rs1 edge: no probe trace of mongo-probe-go-rs1")

    def test_verified_too_early_blocks_the_metric_cells(self):
        tb, data = built()
        code, out = self.run_main(FakeBackends(data), FakeGuard(data, start_s=NOW - 60))
        self.assertEqual(code, 1)
        for cell in mongoprobe.METRIC_CELLS:
            self.assertRegex(out, rf"BLOCKED\s+go-rs1 {cell}: verified too early")

    def test_guard_stop_and_foreign_query_error(self):
        _, data = built()
        code, out = self.run_main(FakeBackends(data), FakeGuard(data, error=RuntimeError("stopped")))
        self.assertEqual(code, 1)
        self.assertIn("Tempo read error: RuntimeError: stopped", out)
        code, out = self.run_main(FakeBackends(data, fail=ForeignQueryError), FakeGuard(data))
        self.assertEqual(code, 1)
        self.assertIn(ForeignQueryError, mongoprobe.QUERY_ERRORS)

    def test_usage_errors(self):
        _, data = built()
        for kw in ({"settle": 60}, {"window": 0}, {"min_interval": 1.0}, {"min_interval": float("nan")},
                   {"expected": Path("/nonexistent/expected.json")}):
            with self.subTest(kw=kw):
                saved, sys.stderr = sys.stderr, io.StringIO()
                try:
                    code = mongoprobe.main_mongo(FakeBackends(data), self.args(**kw), NOW, guard=FakeGuard(data),
                                                 reader=FakeReader())
                finally:
                    sys.stderr = saved
                self.assertEqual(code, 2)

    def test_cli_registers_the_mode(self):
        parser = verify.argparse.ArgumentParser()
        sub = parser.add_subparsers(dest="mode")
        mongoprobe.add_parser(sub)
        args = parser.parse_args(["mongo", "--run", RUN, "--variants", "go-rs1,dotnet-rs3"])
        self.assertEqual(args.variants, ["go-rs1", "dotnet-rs3"])
        self.assertEqual(args.window, 3600)
        saved, sys.stderr = sys.stderr, io.StringIO()
        try:
            with self.assertRaises(SystemExit):
                parser.parse_args(["mongo", "--run", RUN, "--variants", "go"])
        finally:
            sys.stderr = saved

    def test_root_query(self):
        self.assertEqual(mongoprobe.root_query("go-rs1", "r1"),
                         '{resource.service.name="mongo-probe-go-rs1" && resource.otel_libs.run="r1" '
                         '&& name="mongo.probe"}')


class ScriptTests(unittest.TestCase):
    """probe.sh render and the input checks of probe.sh and build-mongoprobe.sh (no cluster, no Docker)."""

    PROBE = K8S / "mongo" / "probe.sh"
    BUILD = K8S / "build-mongoprobe.sh"

    def sh(self, script: Path, *args: str, **env: str) -> subprocess.CompletedProcess:
        full = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "TAG": "abc1234", "RUN": RUN, **env}
        return subprocess.run(["bash", str(script), *args], capture_output=True, text=True, env=full,
                              timeout=60, check=False)

    def render(self, **env: str) -> str:
        proc = self.sh(self.PROBE, "render", **env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout

    def test_render_pins_mongo_and_runs_two_small_legs(self):
        out = self.render()
        self.assertRegex(out, r"image: docker\.io/library/mongo:8\.0\.40@sha256:[0-9a-f]{64}")
        self.assertNotIn(":latest", out)
        self.assertEqual(set(re.findall(r"namespace: (\S+)", out)), {"dev-otel-libs"})
        self.assertEqual(len(re.findall(r"^kind: Deployment", out, re.M)), 2)
        self.assertEqual(len(re.findall(r"- --setParameter=enableTestCommands=1", out)), 4)  # 1 + 3 members
        self.assertEqual(len(re.findall(r"emptyDir: \{sizeLimit: 2Gi\}", out)), 4)
        self.assertIn("clusterIP: None", out)
        self.assertIn('value: "mongodb://m.probe-mongo-rs3:27017,m.probe-mongo-rs3:27018,'
                      'm.probe-mongo-rs3:27019/?replicaSet=rs3"', out)
        for cpu, mem in re.findall(r"requests: \{cpu: (\d+)m, memory: (\d+)Mi\}", out):
            self.assertLessEqual(int(cpu), 25)
            self.assertLessEqual(int(mem), 192)

    def test_render_one_job_per_language_and_leg(self):
        out = self.render()
        jobs = re.findall(r"name: mongoprobe-([a-z0-9-]+)-" + RUN + r"\n", out)
        self.assertEqual(sorted(jobs), sorted(mongoprobe.VARIANTS))
        for name in jobs:
            self.assertLessEqual(len(f"mongoprobe-{name}-{RUN}"), 63)
        self.assertIn("image: harbor.staffops.space/development/otel-libs-mongoprobe-dotnet:abc1234", out)
        self.assertIn("{name: OTEL_SERVICE_NAME, value: mongo-probe-python-rs3}", out)
        self.assertIn('otel_libs.run=mt7t1,otel_libs.leg=rs1"}', out)
        self.assertIn("{name: MONGO_DATABASE, value: otelmongo_probe}", out)
        self.assertNotIn("SEMCONV", out)

    def test_render_one_leg(self):
        out = self.render(LEGS="rs1", LANGS="go")
        self.assertEqual(len(re.findall(r"^kind: Job", out, re.M)), 1)
        self.assertNotIn("probe-mongo-rs3", out)

    def test_probe_input_checks(self):
        for args, env, needle in ((("render",), {"LEGS": "rs5"}, "unknown leg"),
                                  (("render",), {"LANGS": "ruby"}, "unknown language"),
                                  (("render",), {"RUN": "Bad_Run"}, "RUN"),
                                  (("render",), {"TAG": "latest"}, "latest"),
                                  (("render",), {"KEEP_JOBS": "2"}, "KEEP_JOBS"),
                                  (("up",), {}, "takes one leg")):
            with self.subTest(args=args, env=env):
                proc = self.sh(self.PROBE, *args, **env)
                self.assertEqual(proc.returncode, 2, proc.stderr)
                self.assertIn(needle, proc.stderr)
        self.assertEqual(self.sh(self.PROBE, "nonsense").returncode, 2)

    def test_build_script_input_checks(self):
        for args, env, needle in ((("ruby",), {}, "unknown target"),
                                  (("go",), {"TAG": "latest"}, "latest"),
                                  (("go",), {"PUSH": "2"}, "PUSH"),
                                  (("go",), {"MIN_FREE_GB": "x"}, "MIN_FREE_GB")):
            with self.subTest(args=args, env=env):
                proc = self.sh(self.BUILD, *args, **env)
                self.assertEqual(proc.returncode, 2, proc.stderr)
                self.assertIn(needle, proc.stderr)


if __name__ == "__main__":
    unittest.main()
