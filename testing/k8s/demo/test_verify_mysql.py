"""Tests for ``verify.py mysql`` (testing/k8s/mysqlprobe.py), the MySQL probe
manifests (testing/k8s/mysql/probe.sh render) and the probe image build script's
input checks (specs/semconv-v1.45 SM11, design SV-D9).

Standard library unittest; no cluster, no Docker, no registry. The Tempo traces
are built in Tempo's /api/traces shape (``batches`` / ``scopeSpans``) from the
probe's contract: one root span ``mysql.probe``, one ``mysql.probe.step`` per
statement and the DB CLIENT spans under them. Loki and Prometheus answers are
built inline in their API shapes. They are predictions until the first k8s01
run records real ones (SM11 phase 2).
"""

from __future__ import annotations

import copy
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
K8S = HERE.parent
sys.path.insert(0, str(K8S))
import mysqlprobe  # noqa: E402
import verify  # noqa: E402

RUN = "sm11t1"
NOW = 1_800_000_000
WIN = mysqlprobe.Window(run=RUN, start=NOW - 120 - 1800, end=NOW - 120, now=NOW)
TRACE = "0af7651916cd43dd8448eb211c80319c"
SUMMARIES = {"create": "CREATE TABLE probe_x", "insert": "INSERT probe_x", "select": "SELECT probe_x",
             "duplicate": "INSERT probe_x", "syntax": "SELECT probe_x"}


def _kv(key: str, value) -> dict:
    if isinstance(value, int):
        return {"key": key, "value": {"intValue": str(value)}}
    return {"key": key, "value": {"stringValue": value}}


def _span(sid: str, parent: str, name: str, kind: int, attrs: dict, status: int = 0,
          message: str = "", events: list | None = None) -> dict:
    return {"traceId": TRACE, "spanId": sid, "parentSpanId": parent, "name": name, "kind": kind,
            "status": {"code": status, "message": message},
            "attributes": [_kv(k, v) for k, v in attrs.items()],
            "events": [{"name": n, "attributes": [_kv(k, v) for k, v in a.items()]} for n, a in events or []]}


def db_attrs(step: str) -> dict:
    attrs = {"db.system.name": "mysql", "db.namespace": "probe", "server.address": "probe-mysql",
             "server.port": 3307, "db.query.summary": SUMMARIES[step]}
    if step in mysqlprobe.FAILING:
        code = mysqlprobe.FAILING[step]
        attrs.update({"error.type": code, "db.response.status_code": code})
    return attrs


def probe_trace(variant: str = "go", scope: str | None = None) -> dict:
    """A Tempo answer of a passing probe run of ``variant``."""
    lang = mysqlprobe.VARIANTS[variant]
    scope = scope or mysqlprobe.SPAN_SCOPE[lang]
    app = [_span("0000000000000001", "", "mysql.probe", 1, {})]
    db = []
    for i, step in enumerate(mysqlprobe.STEPS, start=2):
        step_id = f"{i:016x}"
        app.append(_span(step_id, "0000000000000001", "mysql.probe.step", 1, {"probe.step": step}))
        failing = step in mysqlprobe.FAILING
        db.append(_span(f"{i + 100:016x}", step_id, SUMMARIES[step], 3, db_attrs(step),
                        status=2 if failing else 0,
                        events=[("exception", {"exception.type": "MySQLError"})] if failing else None))
    resource = {"attributes": [_kv("service.name", mysqlprobe.svc(variant)), _kv("otel_libs.run", RUN)]}
    return {"batches": [{"resource": resource, "scopeSpans": [
        {"scope": {"name": "mysql-probe"}, "spans": app},
        {"scope": {"name": scope}, "spans": db}]}]}


def spans_of(data: dict) -> list[verify.Span]:
    return verify.parse_trace(data)


def db_span_dicts(data: dict) -> list[dict]:
    return data["batches"][0]["scopeSpans"][1]["spans"]


def lay(data: dict, variant: str = "go") -> mysqlprobe.Layout:
    return mysqlprobe.layout(variant, spans_of(data), mysqlprobe.value_types(data))


class FakeBackends:
    """The reads mysqlprobe makes, from canned answers; records every query."""

    def __init__(self, *, loki_errors: int = 1, hist: list[dict] | None = None, exemplars: list[dict] | None = None,
                 series: list[dict] | None = None, edges: list[dict] | None = None, flags: str = "exemplar-storage",
                 instance: str = "inst-1", fail: type[Exception] | None = None) -> None:
        self.loki_errors = loki_errors
        self.hist = hist if hist is not None else histogram_vector()
        self.exemplars = exemplars if exemplars is not None else []
        self.series = series if series is not None else []
        self.edges = edges if edges is not None else edge_matrix()
        self.flags = flags
        self.instance = instance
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
            return [{"metric": {"job": "mysql-probe-x", "instance": self.instance}, "value": [at, "1"]},
                    {"metric": {"job": "mysql-probe-x"}, "value": [at, "1"]}] if self.instance else []
        if q.startswith("max_over_time(db_client_operation_duration_seconds_count"):
            return self.hist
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
        return self.edges

    def loki_lines(self, q: str, start: int, end: int, limit: int = 50) -> list[tuple[dict, str]]:
        self._maybe_fail()
        self.queries.append(q)
        return [({"severity_number": "17"}, "error")] * self.loki_errors + [({"severity_number": "9"}, "info")]


class FakeGuard:
    """soakextras.TempoGuard's interface over canned traces; counts the reads."""

    def __init__(self, traces: dict[str, dict], error: Exception | None = None, start_ns: str = "1") -> None:
        self.traces = traces  # variant -> Tempo answer
        self.error = error
        self.start_ns = start_ns  # startTimeUnixNano of the root trace in the search answer
        self.reads = 0
        self.searches: list[tuple[int, int]] = []

    def search(self, q: str, start: int, end: int, limit: int) -> list[dict]:
        self.reads += 1
        if self.error:
            raise self.error
        self.searches.append((start, end))
        variant = re.search(r'service\.name="mysql-probe-([a-z0-9-]+)"', q).group(1)
        if variant not in self.traces:
            return []
        return [{"traceID": TRACE.lstrip("0") + "", "startTimeUnixNano": self.start_ns}]

    def trace(self, tid: str):
        self.reads += 1
        if self.error:
            raise self.error
        # One trace per test: the last variant searched.
        return next(iter(self.traces.values()), None)


def histogram_vector(ok: float = 3, dup: float = 1, syn: float = 1, **extra) -> list[dict]:
    base = {"__name__": "db_client_operation_duration_seconds_count", "db_system_name": "mysql",
            "otel_scope_name": "StaffOps.OtelHelper.Sql", "instance": "inst-1", **extra}
    return [{"metric": dict(base), "value": [NOW, str(ok)]},
            {"metric": {**base, "error_type": "1062", "db_response_status_code": "1062"}, "value": [NOW, str(dup)]},
            {"metric": {**base, "error_type": "1064", "db_response_status_code": "1064"}, "value": [NOW, str(syn)]}]


def edge_matrix(connection_type: str = "database", values=None) -> list[dict]:
    values = values if values is not None else [[WIN.start + 30, "5"], [WIN.start + 60, "5"]]
    return [{"metric": {"client": "mysql-probe-go", "server": "probe", "connection_type": connection_type},
             "values": values}]


def exemplar_answer(span_id: str = f"{102:016x}", instance: str = "inst-1") -> list[dict]:
    return [{"seriesLabels": {"instance": instance},
             "exemplars": [{"labels": {"trace_id": TRACE, "span_id": span_id}, "value": "0.01"}]}]


class ExpectedFileTests(unittest.TestCase):
    def test_file_loads_with_every_variant_and_cell(self):
        e = mysqlprobe.load_expected()
        self.assertEqual(sorted(e), sorted(mysqlprobe.VARIANTS))
        for cells in e.values():
            self.assertEqual(list(cells), list(mysqlprobe.CELLS))
        self.assertEqual(e["node"]["exemplar"]["expect"], "n/a:upstream-no-sdk-exemplars")
        self.assertTrue(e["node"]["exemplar"]["requires_series"])
        self.assertEqual(e["go"]["per_call"]["expect"], "pass")

    def test_cells_list_must_match_the_checker(self):
        data = json.loads(mysqlprobe.EXPECTED.read_text())
        for mutate, needle in (
            (lambda d: d["cells"].pop(), "'cells'"),
            (lambda d: d["expected"].pop("node"), "no cells"),
            (lambda d: d["expected"].__setitem__("ruby", {}), "unknown languages"),
            (lambda d: d["expected"]["go"].__setitem__("span", "maybe"), "bad expectation"),
            (lambda d: d["expected"]["go"].__setitem__("span", "xfail:SM11"), "needs 'reason'"),
        ):
            bad = copy.deepcopy(data)
            mutate(bad)
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "expected.json"
                path.write_text(json.dumps(bad))
                with self.assertRaisesRegex(ValueError, re.escape(needle)):
                    mysqlprobe.load_expected(path)

    def test_demo_loader_defaults_unchanged(self):
        # The generalized loader keeps the demo's cells and languages as defaults.
        self.assertEqual(sorted(verify.load_expected()), sorted(verify.LANGS))


class LayoutTests(unittest.TestCase):
    def test_passing_trace_splits_one_db_span_per_step(self):
        out = lay(probe_trace())
        self.assertEqual(out.problems, [])
        self.assertEqual(sorted(out.steps), sorted(mysqlprobe.STEPS))
        self.assertEqual({k: len(v) for k, v in out.db.items()}, dict.fromkeys(mysqlprobe.STEPS, 1))
        self.assertEqual(out.outside, [])
        self.assertEqual([s for s, _ in out.failing_spans()], ["duplicate", "syntax"])

    def test_missing_root_and_step_reported(self):
        data = probe_trace()
        spans = data["batches"][0]["scopeSpans"][0]["spans"]
        data["batches"][0]["scopeSpans"][0]["spans"] = [s for s in spans if s["name"] != "mysql.probe"
                                                        and not (s["name"] == "mysql.probe.step"
                                                                 and s["attributes"][0]["value"]["stringValue"] == "syntax")]
        out = lay(data)
        self.assertIn("0 root spans 'mysql.probe' (want 1)", out.problems)
        self.assertTrue(any("missing: ['syntax']" in p for p in out.problems))
        # The syntax DB span lost its step: it is outside the steps now.
        self.assertEqual(len(out.outside), 1)

    def test_other_services_are_ignored(self):
        data = probe_trace()
        other = copy.deepcopy(data["batches"][0])
        other["resource"]["attributes"][0]["value"]["stringValue"] = "mysql-probe-node"
        data["batches"].append(other)
        out = lay(data)
        self.assertEqual(out.problems, [])
        self.assertEqual(sum(len(v) for v in out.db.values()), 5)


class TraceCheckTests(unittest.TestCase):
    def test_every_trace_cell_passes_on_the_contract_trace(self):
        for variant in mysqlprobe.VARIANTS:
            with self.subTest(variant=variant):
                out = lay(probe_trace(variant), variant)
                for check in (mysqlprobe.check_span, mysqlprobe.check_per_call, mysqlprobe.check_failure):
                    obs = check(out)
                    self.assertEqual(obs.state, verify.OBS_PASS, (check.__name__, obs.detail))

    def test_span_attribute_scope_and_name_regressions(self):
        cases = [
            ("server.port", lambda s: s["attributes"].__setitem__(3, _kv("server.port", 3306)), "server.port='3306'"),
            ("namespace", lambda s: s["attributes"].__setitem__(1, _kv("db.namespace", "")), "db.namespace=''"),
            ("legacy system", lambda s: s["attributes"].__setitem__(0, _kv("db.system", "mysql")), "db.system.name=None"),
            ("name", lambda s: s.__setitem__("name", "mysql"), "!= db.query.summary"),
        ]
        for label, mutate, needle in cases:
            with self.subTest(label):
                data = probe_trace()
                mutate(db_span_dicts(data)[1])
                obs = mysqlprobe.check_span(lay(data))
                self.assertEqual(obs.state, verify.OBS_FAIL)
                self.assertTrue(any(needle in p for p in obs.problems), obs.problems)

    def test_name_must_start_with_the_operation_without_a_summary(self):
        data = probe_trace()
        span = db_span_dicts(data)[0]
        span["attributes"] = [a for a in span["attributes"] if a["key"] != "db.query.summary"]
        span["name"] = "probe"
        obs = mysqlprobe.check_span(lay(data))
        self.assertTrue(any("does not start with CREATE" in p for p in obs.problems), obs.problems)

    def test_server_port_must_be_an_otlp_int(self):
        # MySqlConnector 2.x wrote net.peer.port as text and the helper copied it (sm11a, 2026-12-10):
        # verify.Span flattens both to "3307", so the raw OTLP type is checked.
        data = probe_trace("dotnet-mc26")
        db_span_dicts(data)[0]["attributes"][3] = {"key": "server.port", "value": {"stringValue": "3307"}}
        obs = mysqlprobe.check_span(lay(data, "dotnet-mc26"))
        self.assertEqual(obs.state, verify.OBS_FAIL)
        self.assertIn("create: server.port is stringValue (want intValue; semconv int)", obs.problems)
        # Without the raw types (a caller that has only parsed spans) only the value is compared.
        self.assertEqual(mysqlprobe.check_span(mysqlprobe.layout("dotnet-mc26", spans_of(data))).state,
                         verify.OBS_PASS)

    def test_value_types_reads_every_span(self):
        types = mysqlprobe.value_types(probe_trace())
        self.assertEqual(types[f"{102:016x}"]["server.port"], "intValue")
        self.assertEqual(types[f"{102:016x}"]["db.system.name"], "stringValue")
        self.assertEqual(types["0000000000000001"], {})

    def test_wrong_scope_fails(self):
        obs = mysqlprobe.check_span(lay(probe_trace("go", scope="github.com/XSAM/otelsql")))
        self.assertTrue(any("scope 'github.com/XSAM/otelsql'" in p for p in obs.problems))
        # .NET keeps the driver's ActivitySource (Q9): the helper's name is wrong there.
        obs = mysqlprobe.check_span(lay(probe_trace("dotnet-mc30", scope="StaffOps.OtelHelper.Sql"), "dotnet-mc30"))
        self.assertTrue(any("want 'MySqlConnector'" in p for p in obs.problems))

    def test_no_db_span_is_nodata(self):
        data = probe_trace()
        data["batches"][0]["scopeSpans"][1]["spans"] = []
        out = lay(data)
        self.assertEqual(mysqlprobe.check_span(out).state, verify.OBS_NODATA)
        self.assertEqual(mysqlprobe.check_failure(out).state, verify.OBS_NODATA)
        per_call = mysqlprobe.check_per_call(out)
        self.assertEqual(per_call.state, verify.OBS_FAIL)
        self.assertIn("create: 0 DB CLIENT spans", per_call.detail)

    def test_per_call_extra_span_in_a_step_and_outside(self):
        data = probe_trace("python-sqlalchemy")
        db = db_span_dicts(data)
        # A pre-ping or driver span under the insert step, and a connect span under the root.
        extra = copy.deepcopy(db[1])
        extra["spanId"], extra["name"] = f"{900:016x}", "SELECT"
        connect = copy.deepcopy(db[0])
        connect["spanId"], connect["parentSpanId"], connect["name"] = f"{901:016x}", "0000000000000001", "connect"
        db.extend([extra, connect])
        obs = mysqlprobe.check_per_call(lay(data, "python-sqlalchemy"), )
        self.assertEqual(obs.state, verify.OBS_FAIL)
        self.assertTrue(any(p.startswith("insert: 2 DB CLIENT spans") for p in obs.problems), obs.problems)
        self.assertTrue(any("outside the steps: ['connect']" in p for p in obs.problems), obs.problems)

    def test_failure_regressions(self):
        def described(s):
            s["status"]["message"] = "Duplicate entry '1' for key 'PRIMARY'"

        def wrong_code(s):
            s["attributes"] = [a for a in s["attributes"] if a["key"] != "db.response.status_code"]

        def detail_event(s):
            s["events"] = [{"name": "exception", "attributes": [_kv("exception.type", "E"),
                                                                _kv("exception.message", "Duplicate entry")]}]

        def unset(s):
            s["status"] = {"code": 0, "message": ""}

        cases = [(described, "status description present"),
                 (wrong_code, "db.response.status_code=None (want '1062')"),
                 (detail_event, "exception events"),
                 (unset, "duplicate: 0 ERROR DB spans")]
        for mutate, needle in cases:
            with self.subTest(needle):
                data = probe_trace()
                mutate(db_span_dicts(data)[3])
                obs = mysqlprobe.check_failure(lay(data))
                self.assertEqual(obs.state, verify.OBS_FAIL)
                self.assertTrue(any(needle in p for p in obs.problems), obs.problems)

    def test_error_on_a_successful_statement_fails(self):
        data = probe_trace()
        db_span_dicts(data)[2]["status"]["code"] = 2
        obs = mysqlprobe.check_failure(lay(data))
        self.assertTrue(any("select: an ERROR DB span" in p for p in obs.problems), obs.problems)

    def test_no_exception_event_is_fine(self):
        # MySqlConnector 3.0 writes none (B39); Python statement spans record none.
        data = probe_trace("dotnet-mc30")
        for s in db_span_dicts(data):
            s["events"] = []
        self.assertEqual(mysqlprobe.check_failure(lay(data, "dotnet-mc30")).state, verify.OBS_PASS)


class RecordTests(unittest.TestCase):
    def test_one_error_record_per_failure(self):
        b = FakeBackends(loki_errors=1)
        obs = mysqlprobe.check_record(b, WIN, lay(probe_trace()))
        self.assertEqual(obs.state, verify.OBS_PASS, obs.detail)
        loki = [q for q in b.queries if q.startswith("{service_name=")]
        self.assertEqual(len(loki), 2)
        self.assertIn(f'| trace_id="{TRACE}"', loki[0])
        self.assertIn(f'| span_id="{105:016x}"', loki[0])

    def test_zero_or_two_records_fail(self):
        for n in (0, 2):
            with self.subTest(n=n):
                obs = mysqlprobe.check_record(FakeBackends(loki_errors=n), WIN, lay(probe_trace()))
                self.assertEqual(obs.state, verify.OBS_FAIL)
                self.assertIn(f"duplicate: {n} ERROR records", obs.problems[0])

    def test_no_failing_span_is_nodata_and_query_error_is_error(self):
        data = probe_trace()
        for s in db_span_dicts(data):
            s["status"]["code"] = 0
        self.assertEqual(mysqlprobe.check_record(FakeBackends(), WIN, lay(data)).state, verify.OBS_NODATA)
        obs = mysqlprobe.check_record(FakeBackends(fail=verify.QueryError), WIN, lay(probe_trace()))
        self.assertEqual(obs.state, verify.OBS_ERROR)


class HistogramTests(unittest.TestCase):
    PAIRS = {("mysql-probe-x", "inst-1")}

    def test_one_point_per_statement_passes(self):
        obs = mysqlprobe.check_histogram(FakeBackends(), WIN, "go", self.PAIRS)
        self.assertEqual(obs.state, verify.OBS_PASS, obs.detail)
        self.assertIn("ok=3 1062=1 1064=1", obs.detail)

    def test_regressions(self):
        cases = [
            (histogram_vector(db_operation_name="INSERT"), "db_operation_name='INSERT'"),
            (histogram_vector(ok=4), "without error_type: 4 points (want 3)"),
            (histogram_vector(syn=0), 'error_type="1064": 0 points'),
            (histogram_vector(otel_scope_name="MySqlConnector"), "series under scope 'MySqlConnector'"),
        ]
        for vec, needle in cases:
            with self.subTest(needle):
                obs = mysqlprobe.check_histogram(FakeBackends(hist=vec), WIN, "go", self.PAIRS)
                self.assertEqual(obs.state, verify.OBS_FAIL)
                self.assertTrue(any(needle in p for p in obs.problems), obs.problems)

    def test_status_code_must_equal_error_type(self):
        vec = histogram_vector()
        vec[1]["metric"]["db_response_status_code"] = "1064"
        obs = mysqlprobe.check_histogram(FakeBackends(hist=vec), WIN, "go", self.PAIRS)
        self.assertTrue(any("error_type='1062' with db_response_status_code='1064'" in p for p in obs.problems))

    def test_two_instances_and_unknown_codes_are_reported(self):
        vec = histogram_vector() + [{"metric": {"error_type": "1146", "db_response_status_code": "1146"},
                                     "value": [NOW, "1"]}]
        obs = mysqlprobe.check_histogram(FakeBackends(hist=vec), WIN, "go",
                                         self.PAIRS | {("mysql-probe-x", "inst-2")})
        self.assertTrue(any("2 instances" in p for p in obs.problems))
        self.assertTrue(any("unexpected error_type values ['1146']" in p for p in obs.problems))

    def test_no_instance_or_series_is_nodata(self):
        self.assertEqual(mysqlprobe.check_histogram(FakeBackends(), WIN, "go", set()).state, verify.OBS_NODATA)
        self.assertEqual(mysqlprobe.check_histogram(FakeBackends(hist=[]), WIN, "go", self.PAIRS).state,
                         verify.OBS_NODATA)
        self.assertEqual(mysqlprobe.check_histogram(FakeBackends(fail=verify.QueryError), WIN, "go",
                                                    self.PAIRS).state, verify.OBS_ERROR)

    def test_instances_ignore_series_without_instance(self):
        b = FakeBackends()
        self.assertEqual(mysqlprobe.instances(b, WIN, "go"), {("mysql-probe-x", "inst-1")})
        self.assertIn('target_info{otel_libs_run="sm11t1",service_name="mysql-probe-go"}[1800s]', b.queries[0])


class ExemplarTests(unittest.TestCase):
    PAIRS = {("mysql-probe-x", "inst-1")}

    def cache(self, data: dict) -> verify.TraceCache:
        return verify.TraceCache(mysqlprobe.GuardedTempo(FakeGuard({"go": data})), sleep=lambda s: None)

    def test_exemplar_naming_a_db_span_passes(self):
        obs = mysqlprobe.check_exemplar(FakeBackends(exemplars=exemplar_answer()), WIN, "go", self.PAIRS,
                                        self.cache(probe_trace()), True, "")
        self.assertEqual(obs.state, verify.OBS_PASS, obs.detail)

    def test_exemplar_naming_a_step_span_fails(self):
        obs = mysqlprobe.check_exemplar(FakeBackends(exemplars=exemplar_answer(span_id=f"{2:016x}")), WIN, "go",
                                        self.PAIRS, self.cache(probe_trace()), True, "")
        self.assertEqual(obs.state, verify.OBS_FAIL)
        self.assertIn("not a DB CLIENT span of mysql-probe-go", obs.problems[0])

    def test_unresolved_exemplar_fails_after_one_retry(self):
        obs = mysqlprobe.check_exemplar(FakeBackends(exemplars=exemplar_answer(span_id=f"{999:016x}")), WIN, "go",
                                        self.PAIRS, self.cache(probe_trace()), True, "")
        self.assertTrue(any("do not resolve after one retry" in p for p in obs.problems), obs.problems)

    def test_other_instances_are_ignored_and_none_is_nodata(self):
        b = FakeBackends(exemplars=exemplar_answer(instance="other"), series=[{"__name__": "x"}])
        obs = mysqlprobe.check_exemplar(b, WIN, "node", self.PAIRS, self.cache(probe_trace()), True, "")
        self.assertEqual(obs.state, verify.OBS_NODATA)
        self.assertTrue(obs.series)

    def test_blocked_without_exemplar_storage(self):
        args = (FakeBackends(), WIN, "go", self.PAIRS, self.cache(probe_trace()))
        self.assertEqual(mysqlprobe.check_exemplar(*args, False, "").state, verify.OBS_BLOCKED)
        self.assertEqual(mysqlprobe.check_exemplar(*args, None, "boom").state, verify.OBS_BLOCKED)
        self.assertEqual(mysqlprobe.check_exemplar(FakeBackends(), WIN, "go", set(), self.cache(probe_trace()),
                                                   True, "").state, verify.OBS_NODATA)


class EdgeTests(unittest.TestCase):
    def test_database_edge_with_requests_passes(self):
        b = FakeBackends()
        obs = mysqlprobe.check_edge(b, WIN, "go")
        self.assertEqual(obs.state, verify.OBS_PASS, obs.detail)
        self.assertIn('traces_service_graph_request_total{client="mysql-probe-go"}', b.queries[0])

    def test_series_born_in_the_window_counts(self):
        # A counter that appears with its final value (the probe runs once) has requests.
        obs = mysqlprobe.check_edge(FakeBackends(edges=edge_matrix(values=[[WIN.start + 30, "5"]])), WIN, "go")
        self.assertEqual(obs.state, verify.OBS_PASS)

    def test_no_database_edge_fails_and_none_is_nodata(self):
        self.assertEqual(mysqlprobe.check_edge(FakeBackends(edges=edge_matrix("")), WIN, "go").state, verify.OBS_FAIL)
        self.assertEqual(mysqlprobe.check_edge(FakeBackends(edges=[]), WIN, "go").state, verify.OBS_NODATA)
        self.assertEqual(mysqlprobe.check_edge(FakeBackends(fail=verify.QueryError), WIN, "go").state,
                         verify.OBS_ERROR)


class MetricWindowTests(unittest.TestCase):
    def test_no_root_keeps_the_window(self):
        self.assertIs(mysqlprobe.metric_window(WIN, None), WIN)

    def test_root_before_the_window_end_keeps_its_end(self):
        got = mysqlprobe.metric_window(WIN, WIN.end - 600)
        self.assertEqual((got.start, got.end), (WIN.start, WIN.end))

    def test_root_after_the_window_end_moves_it(self):
        # sm11a: the last Jobs ran less than a flush and a scrape before the window end; the
        # window now ends FLUSH_AND_SCRAPE after their root span.
        root = WIN.end - 40
        got = mysqlprobe.metric_window(WIN, root)
        self.assertEqual(got.end, root + mysqlprobe.FLUSH_AND_SCRAPE)
        self.assertLessEqual(got.end, WIN.now)

    def test_too_early_is_none(self):
        self.assertIsNone(mysqlprobe.metric_window(WIN, WIN.now - mysqlprobe.FLUSH_AND_SCRAPE + 1))

    def test_root_older_than_the_window_widens_its_start(self):
        got = mysqlprobe.metric_window(WIN, WIN.start - 300)
        self.assertEqual(got.start, WIN.start - 360)


class ForeignQueryError(Exception):
    """Stands for __main__.QueryError when verify.py runs as a script."""


QueryError = ForeignQueryError  # main_mysql reads it from the Backends' module (this one)


class ScriptBackends(FakeBackends):
    pass


class MainTests(unittest.TestCase):
    def args(self, **kw):
        base = dict(run=RUN, variants=["go"], window=1800, settle=120, expected=mysqlprobe.EXPECTED,
                    min_interval=6.0, context="k8s01")
        base.update(kw)
        return type("Args", (), base)()

    def run_main(self, b, guard, **kw) -> tuple[int, str]:
        out = io.StringIO()
        saved = sys.stdout
        sys.stdout = out
        try:
            code = mysqlprobe.main_mysql(b, self.args(**kw), NOW, guard=guard)
        finally:
            sys.stdout = saved
        return code, out.getvalue()

    def test_all_cells_pass_end_to_end(self):
        guard = FakeGuard({"go": probe_trace()})
        b = FakeBackends(exemplars=exemplar_answer())
        code, out = self.run_main(b, guard)
        self.assertEqual(code, 0, out)
        self.assertIn("verify mysql: PASS 7; OK", out)
        self.assertEqual(guard.reads, 2)  # one search, one trace; the exemplar trace is cached

    def test_node_exemplar_is_na_while_the_series_exist(self):
        guard = FakeGuard({"node": probe_trace("node")})
        b = FakeBackends(series=[{"__name__": "db_client_operation_duration_seconds_bucket"}],
                         edges=edge_matrix())
        code, out = self.run_main(b, guard, variants=["node"])
        self.assertEqual(code, 0, out)
        self.assertRegex(out, r"NA\s+node exemplar")
        code, out = self.run_main(FakeBackends(series=[]), FakeGuard({"node": probe_trace("node")}),
                                  variants=["node"])
        self.assertEqual(code, 1)

    def test_missing_trace_fails_trace_cells(self):
        # No exemplars either: an unresolvable one would wait the TraceCache retry (60 s).
        code, out = self.run_main(FakeBackends(), FakeGuard({}))
        self.assertEqual(code, 1)
        self.assertRegex(out, r"FAIL\s+go span: no probe trace of mysql-probe-go")

    def test_verified_too_early_blocks_the_metric_cells(self):
        start_ns = str((NOW - 30) * 10**9)  # the probe started 30 s ago
        guard = FakeGuard({"go": probe_trace()}, start_ns=start_ns)
        code, out = self.run_main(FakeBackends(exemplars=exemplar_answer()), guard)
        self.assertEqual(code, 1)
        for cell in ("histogram", "exemplar", "edge"):
            self.assertRegex(out, rf"BLOCKED\s+go {cell}: verified too early")
        self.assertRegex(out, r"PASS\s+go span")
        # The root search runs to now, not to the window end.
        self.assertEqual(guard.searches[0][1], NOW)

    def test_late_root_moves_the_metric_window(self):
        # The probe started 200 s ago: its window ends 150 s later, 80 s after now - settle.
        guard = FakeGuard({"go": probe_trace()}, start_ns=str((NOW - 200) * 10**9))
        b = FakeBackends(exemplars=exemplar_answer())
        code, out = self.run_main(b, guard)
        self.assertEqual(code, 0, out)
        self.assertIn(f"go: metric window [{WIN.start}, {NOW - 200 + mysqlprobe.FLUSH_AND_SCRAPE}]", out)

    def test_guard_stop_is_an_error_not_a_crash(self):
        code, out = self.run_main(FakeBackends(), FakeGuard({"go": probe_trace()}, error=RuntimeError("stopped")))
        self.assertEqual(code, 1)
        self.assertIn("Tempo read error: RuntimeError: stopped", out)

    def test_query_error_of_the_backends_module_is_caught(self):
        # As a script, the Backends raise __main__.QueryError: main_mysql adds that class.
        b = ScriptBackends(fail=ForeignQueryError)
        code, out = self.run_main(b, FakeGuard({"go": probe_trace()}))
        self.assertEqual(code, 1)
        self.assertIn("query error: backend down", out)
        self.assertIn(ForeignQueryError, mysqlprobe.QUERY_ERRORS)

    def test_usage_errors(self):
        for kw in ({"settle": 60}, {"window": 0}, {"min_interval": 1.0}, {"min_interval": float("nan")},
                   {"expected": Path("/nonexistent/expected.json")}):
            with self.subTest(kw=kw):
                err = io.StringIO()
                saved = sys.stderr
                sys.stderr = err
                try:
                    code = mysqlprobe.main_mysql(FakeBackends(), self.args(**kw), NOW, guard=FakeGuard({}))
                finally:
                    sys.stderr = saved
                self.assertEqual(code, 2, err.getvalue())

    def test_cli_registers_the_mode(self):
        parser = verify.argparse.ArgumentParser()
        sub = parser.add_subparsers(dest="mode")
        mysqlprobe.add_parser(sub)
        args = parser.parse_args(["mysql", "--run", RUN, "--variants", "go,node"])
        self.assertEqual(args.variants, ["go", "node"])
        self.assertEqual(args.window, 1800)
        saved, sys.stderr = sys.stderr, io.StringIO()
        try:
            with self.assertRaises(SystemExit):
                parser.parse_args(["mysql", "--run", RUN, "--variants", "ruby"])
        finally:
            sys.stderr = saved

    def test_root_query(self):
        self.assertEqual(mysqlprobe.root_query("go", "r1"),
                         '{resource.service.name="mysql-probe-go" && resource.otel_libs.run="r1" '
                         '&& name="mysql.probe"}')


class ScriptTests(unittest.TestCase):
    """probe.sh render and the input checks of probe.sh and build-mysqlprobe.sh (no cluster, no Docker)."""

    PROBE = K8S / "mysql" / "probe.sh"
    BUILD = K8S / "build-mysqlprobe.sh"

    def sh(self, script: Path, *args: str, **env: str) -> subprocess.CompletedProcess:
        full = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "TAG": "abc1234", "RUN": RUN, **env}
        return subprocess.run(["bash", str(script), *args], capture_output=True, text=True, env=full,
                              timeout=60, check=False)

    def render(self) -> str:
        proc = self.sh(self.PROBE, "render")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout

    def test_render_pins_mysql_and_hides_secrets(self):
        out = self.render()
        self.assertRegex(out, r"image: docker\.io/library/mysql:8\.4\.11@sha256:[0-9a-f]{64}")
        self.assertIn('root: "<generated>"', out)
        self.assertIn('password: "<generated>"', out)
        self.assertNotIn(":latest", out)
        self.assertEqual(set(re.findall(r"namespace: (\S+)", out)), {"dev-otel-libs"})
        self.assertIn("emptyDir: {sizeLimit: 1Gi}", out)
        self.assertIn("port: 3307", out)
        self.assertNotRegex(out, r"(?i)value: .*password=")  # passwords are files, never env values

    def test_render_one_job_per_variant_with_small_requests(self):
        out = self.render()
        jobs = re.findall(r"name: mysqlprobe-([a-z0-9-]+)-" + RUN, out)
        self.assertEqual(sorted(set(jobs)), sorted(mysqlprobe.VARIANTS))
        for name in jobs:
            self.assertLessEqual(len(f"mysqlprobe-{name}-{RUN}"), 63)
        self.assertEqual(len(re.findall(r"kind: Job", out)), len(mysqlprobe.VARIANTS))
        for cpu, mem in re.findall(r"requests: \{cpu: (\d+)m, memory: (\d+)Mi\}", out):
            self.assertLessEqual(int(cpu), 50)
            self.assertLessEqual(int(mem), 192)
        self.assertIn("image: harbor.staffops.space/development/otel-libs-mysqlprobe-dotnet30:abc1234", out)
        self.assertIn("{name: PROBE_VARIANT, value: mysqlclient}", out)
        self.assertIn('{name: OTEL_RESOURCE_ATTRIBUTES, value: "deployment.environment.name=dev,otel_libs.run=sm11t1"}', out)

    def test_probe_input_checks(self):
        for env, needle in (({"VARIANTS": "ruby"}, "unknown variant"),
                            ({"RUN": "Bad_Run"}, "RUN"),
                            ({"TAG": "latest"}, "latest"),
                            ({"MAX_PARALLEL": "4"}, "at most 2-3 new pods"),
                            ({"MAX_PARALLEL": "0"}, "positive whole numbers")):
            with self.subTest(env=env):
                proc = self.sh(self.PROBE, "render", **env)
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
