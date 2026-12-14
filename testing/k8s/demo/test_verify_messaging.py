"""Tests for ``verify.py messaging`` (testing/k8s/messagingprobe.py), the messaging probe manifests
(testing/k8s/messaging/probe.sh render) and the probe image build script's input checks
(specs/messaging-instrumentation MX15, design MQ-D22).

Standard library unittest; no cluster, no Docker, no registry. The Tempo traces are built in
Tempo's /api/traces shape from the probe contract (testing/k8s/messagingprobe.py header): the
producer's root ``mq.probe``, its ``mq.probe.step`` spans, the helper's send spans under them and
the consumer's process spans under the sends; link-only and ring traces of their own. Loki and
Prometheus answers are built inline in their API shapes. They are predictions until the first
k8s01 run records real ones (MX15).
"""

from __future__ import annotations

import copy
import io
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
import messagingprobe as mp  # noqa: E402
import verify  # noqa: E402

RUN = "mx15t1"
NOW = 1_800_000_000
ROOT_START = NOW - 900
ROOT_SECONDS = 20
DELAY = 40


def _kv(key: str, value) -> dict:
    if isinstance(value, bool):
        return {"key": key, "value": {"boolValue": value}}
    if isinstance(value, int):
        return {"key": key, "value": {"intValue": str(value)}}
    return {"key": key, "value": {"stringValue": value}}


class Tempo:
    """Traces in Tempo's /api/traces shape, one batch per span (its own resource)."""

    def __init__(self) -> None:
        self.traces: dict[str, list[dict]] = {}
        self.next_id = 0
        self.clock = ROOT_START * 10**9

    def nid(self) -> str:
        self.next_id += 1
        return f"{self.next_id:016x}"

    def tid(self) -> str:
        self.next_id += 1
        return f"{self.next_id:032x}"

    def span(self, trace: str, service: str, name: str, kind: int, parent: str = "", attrs: dict | None = None,
             scope: str = "mq-probe", status: int = 0, links: list | None = None, seconds: float = 0.01) -> str:
        sid = self.nid()
        self.clock += 10**7
        start = self.clock
        span = {"traceId": trace, "spanId": sid, "parentSpanId": parent, "name": name, "kind": kind,
                "startTimeUnixNano": str(start), "endTimeUnixNano": str(start + int(seconds * 1e9)),
                "status": {"code": status, "message": ""},
                "attributes": [_kv(k, v) for k, v in (attrs or {}).items()],
                "links": [{"traceId": t, "spanId": s} for t, s in links or []]}
        batch = {"resource": {"attributes": [_kv("service.name", service), _kv("otel_libs.run", RUN)]},
                 "scopeSpans": [{"scope": {"name": scope}, "spans": [span]}]}
        self.traces.setdefault(trace, []).append(batch)
        return sid

    def data(self, trace: str) -> dict:
        return {"batches": copy.deepcopy(self.traces[trace])}


def msg_attrs(system: str, op: str, dest: str, **extra) -> dict:
    host, port = mp.SERVER[system]
    a = {"messaging.system.name": system, "messaging.operation.name": op,
         "messaging.operation.type": "send" if op in ("send", "publish") else "process",
         "messaging.destination.name": dest, "server.address": host, "server.port": int(port)}
    a.update(extra)
    return a


class Leg:
    """A passing language leg: the producer trace and the two link-only traces."""

    def __init__(self, variant: str = "go-kafka") -> None:
        self.variant = variant
        self.system = mp.system_of(variant)
        self.t = Tempo()
        self.trace = self.t.tid()
        self.ids: dict[str, list[tuple[str, str]]] = {}  # step -> [(send id, process id or "")]
        self.link_traces: list[str] = []
        t, system, v = self.t, self.system, variant
        prod, cons = mp.svc(v, "producer"), mp.svc(v, "consumer")
        scope = mp.SCOPE[system]
        root = t.span(self.trace, prod, mp.ROOT_SPAN, 1)
        for step, n in mp.STEPS[system]:
            st = t.span(self.trace, prod, mp.STEP_SPAN, 1, root, {mp.STEP_KEY: step})
            dest = mp.destination(RUN, v, step)
            err = mp.SEND_ERRORS[system].get(step)
            for _ in range(n):
                extra = {}
                if system == "kafka" and not err and step != "acks0":
                    extra = {"messaging.destination.partition.id": "0", "messaging.kafka.offset": 7}
                if err:
                    extra["error.type"] = err
                name_dest = dest
                rdest = dest if system == "kafka" else f"amq.default:{dest}"
                send = t.span(self.trace, prod, f"{mp.SEND_OP[system]} {name_dest}", 4, st,
                              msg_attrs(system, mp.SEND_OP[system], rdest, **extra), scope, 2 if err else 0)
                proc = ""
                if step in mp.CONSUMED[system]:
                    pa = msg_attrs(system, "process", dest)
                    if system == "kafka":
                        pa["messaging.consumer.group.name"] = mp.group(RUN, v, "consumer")
                    if step == "fail":
                        pa["error.type"] = mp.HANDLER_ERROR
                    if step == "nack":
                        pa[mp.SETTLEMENT] = "nack"
                        pa[mp.REQUEUE] = False
                    proc = t.span(self.trace, cons, f"process {dest}", 5, send, pa, scope,
                                  2 if step == "fail" else 0, [(self.trace, send)],
                                  seconds=DELAY + 0.5 if step == "delayed" else 0.01)
                    if step == "rpc":
                        reply = t.span(self.trace, cons, "publish amq.default", 4, proc,
                                       msg_attrs(system, "publish", "amq.default:amq.gen-abc"), scope)
                        t.span(self.trace, prod, "process", 5, reply,
                               msg_attrs(system, "process", "amq.gen-abc",
                                         **{"messaging.destination.anonymous": True}), scope,
                               links=[(self.trace, reply)])
                if step == "linkonly":
                    lt = t.tid()
                    la = msg_attrs(system, "process", dest)
                    if system == "kafka":
                        la["messaging.consumer.group.name"] = mp.group(RUN, v, "linkonly")
                    t.span(lt, mp.svc(v, "linkonly"), f"process {dest}", 5, "", la, scope, links=[(self.trace, send)])
                    self.link_traces.append(lt)
                self.ids.setdefault(step, []).append((send, proc))

    def proc_id(self, step: str) -> str:
        return self.ids[step][0][1]


def ring_traces(variant: str, messages: int = 2) -> tuple[Tempo, list[str]]:
    t = Tempo()
    system = mp.system_of(variant)
    scope = mp.SCOPE[system]
    out = []
    for i in range(messages):
        tr = t.tid()
        out.append(tr)
        prev = t.span(tr, mp.svc(variant, "go"), mp.RING_ROOT, 1, "", {mp.RING_KEY: i + 1})
        prev = t.span(tr, mp.svc(variant, "go"), f"{mp.SEND_OP[system]} mq.{RUN}.ring.0", 4, prev,
                      msg_attrs(system, mp.SEND_OP[system], f"mq.{RUN}.ring.0"), scope)
        for hop, g in enumerate(("dotnet", "python", "node", "go")):
            dest = f"mq.{RUN}.ring.{hop}"
            proc = t.span(tr, mp.svc(variant, g), f"process {dest}", 5, prev, msg_attrs(system, "process", dest),
                          scope, links=[(tr, prev)])
            prev = proc
            if g != "go":
                out_dest = f"mq.{RUN}.ring.{hop + 1}"
                prev = t.span(tr, mp.svc(variant, g), f"{mp.SEND_OP[system]} {out_dest}", 4, proc,
                              msg_attrs(system, mp.SEND_OP[system], out_dest), scope)
    return t, out


def records_for(leg: Leg) -> list[tuple[dict, str]]:
    cons = mp.svc(leg.variant, "consumer")
    fail = leg.proc_id("fail")
    return [
        ({"service_name": cons, "messaging_system_name": leg.system, "error_type": mp.UNSAMPLED_ERROR,
          "trace_id": "ab" * 16, "span_id": "cd" * 8, "severity_number": "17", "flags": "0"}, "handler failed"),
        ({"service_name": cons, "messaging_system_name": leg.system, "error_type": mp.HANDLER_ERROR,
          "trace_id": leg.trace, "span_id": fail, "severity_number": "17", "flags": "01"}, "handler failed"),
        ({"service_name": cons, "severity_number": "9"}, "plain log line"),
    ]


def series_for(leg: Leg) -> list[dict]:
    v, system = leg.variant, leg.system
    host, port = mp.SERVER[system]
    out = []
    for role in ("producer", "consumer", "linkonly", "producer-off"):
        base = {"job": mp.svc(v, role), "instance": f"inst-{role}", "messaging_system_name": system,
                "server_address": host, "server_port": port, "otel_scope_name": mp.SCOPE[system],
                "messaging_destination_name" if system == "kafka" else "messaging_destination_template":
                    mp.destination(RUN, v, "send")}
        fams = (mp.OP_DURATION, mp.SENT) if role.startswith("producer") else (mp.PROCESS_DURATION, mp.CONSUMED_MESSAGES)
        for fam in fams:
            if fam.endswith("_total"):
                out.append({"__name__": fam, **base})
            else:
                for le in [*(str(b) for b in mp.BUCKETS), "+Inf"]:
                    out.append({"__name__": f"{fam}_bucket", "le": le, **base})
                out.append({"__name__": f"{fam}_count", **base})
    if system == "rabbitmq":
        out.append({"__name__": "otelhelper_rabbitmq_queue_messages", "job": mp.svc(v, "consumer"),
                    "instance": "inst-consumer", mp.QUEUE_LABEL: f"{mp.prefix(RUN, v)}.dlq", mp.VHOST_LABEL: mp.VHOST})
    return out


def count_vectors(leg: Leg) -> dict[str, list[dict]]:
    """max_over_time answers per metric of a passing leg (one series per role and error.type)."""
    out: dict[str, list[dict]] = {}
    metric = {mp.OP_DURATION: f"{mp.OP_DURATION}_count", mp.PROCESS_DURATION: f"{mp.PROCESS_DURATION}_count",
              mp.SENT: mp.SENT, mp.CONSUMED_MESSAGES: mp.CONSUMED_MESSAGES}
    for (role, fam, err), n in mp.want_counts(leg.system).items():
        m = {"job": mp.svc(leg.variant, role), "instance": f"inst-{role}"}
        if err:
            m["error_type"] = err
        out.setdefault(metric[fam], []).append({"metric": m, "value": [NOW, str(n)]})
    return out


def edge_series(want: dict[tuple[str, str], int]) -> list[dict]:
    return [{"metric": {"client": c, "server": s, "connection_type": mp.EDGE_TYPE},
             "values": [[ROOT_START + 30, str(n)], [ROOT_START + 60, str(n)]]} for (c, s), n in want.items()]


class FakeBackends:
    """The reads messagingprobe makes, from canned answers; records every query."""

    def __init__(self, leg: Leg | None = None, variant: str = "go-kafka", *, records=None, series=None, counts=None,
                 edges=None, failed=None, gauge=None, exemplars=None, span_metrics=None, flags="exemplar-storage",
                 fail=None) -> None:
        self.variant = leg.variant if leg else variant
        self.records = records if records is not None else (records_for(leg) if leg else [])
        self.series = series if series is not None else (series_for(leg) if leg else [])
        self.counts = counts if counts is not None else (count_vectors(leg) if leg else {})
        want, want_failed = mp.want_edges(self.variant)
        self.edges = edges if edges is not None else edge_series(want)
        self.failed = failed if failed is not None else edge_series(want_failed)
        self.gauge = 3 if gauge is None else (None if gauge == "none" else gauge)
        self.exemplars = exemplars or {}
        self.span_metrics = span_metrics if span_metrics is not None else self._span_metrics(leg)
        self.flags = flags
        self.fail = fail
        self.queries: list[str] = []

    def _span_metrics(self, leg: Leg | None) -> list[dict]:
        if leg is None:
            return []
        v = leg.variant
        out = [{"__name__": mp.SPAN_METRICS, "service_name": mp.svc(v, "consumer"),
                "span_name": f"process {mp.destination(RUN, v, 'fail')}", "status_code": "STATUS_CODE_ERROR",
                "span_kind": "SPAN_KIND_CONSUMER"}]
        for step in mp.SEND_ERRORS[leg.system]:
            out.append({"__name__": mp.SPAN_METRICS, "service_name": mp.svc(v, "producer"),
                        "span_name": f"{mp.SEND_OP[leg.system]} {mp.destination(RUN, v, step)}",
                        "status_code": "STATUS_CODE_ERROR", "span_kind": "SPAN_KIND_PRODUCER"})
        return out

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
            return [{"metric": {"job": r, "instance": f"inst-{r.rsplit('-', 1)[-1] if 'ring' in r else r}",
                                "service_name": mp.svc(self.variant, r) if not mp.is_ring(self.variant) else r},
                     "value": [at, "1"]} for r in mp.roles(self.variant)] if not mp.is_ring(self.variant) else [
                {"metric": {"job": mp.svc(self.variant, g), "instance": f"inst-{g}",
                            "service_name": mp.svc(self.variant, g)}, "value": [at, "1"]} for g in mp.RING_LANGS]
        m = re.match(r"max_over_time\((\w+)\{", q)
        if m:
            return self.counts.get(m.group(1), [])
        if q.startswith("last_over_time({__name__=~"):
            if self.gauge is None:
                return []
            return [{"metric": {mp.QUEUE_LABEL: f"{mp.prefix(RUN, self.variant)}.dlq", mp.VHOST_LABEL: mp.VHOST},
                     "value": [at, str(self.gauge)]}]
        if q.startswith("sum(increase(otelcol_connector_servicegraph_expired_edges"):
            return [{"metric": {}, "value": [at, "4"]}]
        raise AssertionError(f"unexpected query {q}")

    def prom_series(self, match: str, start: int, end: int) -> list[dict]:
        self._maybe_fail()
        self.queries.append(match)
        if match.startswith("{__name__=~"):
            return self.series
        if match.startswith(mp.SPAN_METRICS):
            return self.span_metrics
        if match.startswith(mp.EDGE_METRIC):
            return [s["metric"] for s in self.edges]
        if "_bucket{" in match:
            return [{"__name__": "x"}]
        raise AssertionError(f"unexpected series match {match}")

    def prom_exemplars(self, q: str, start: int, end: int) -> list[dict]:
        self._maybe_fail()
        self.queries.append(q)
        return self.exemplars.get(q.split("{", 1)[0], [])

    def prom_query_range(self, q: str, start: int, end: int, step: int) -> list[dict]:
        self._maybe_fail()
        self.queries.append(q)
        if q.startswith(mp.FAILED_EDGE_METRIC + "{"):
            return self.failed
        if q.startswith(mp.EDGE_METRIC + "{"):
            return self.edges
        raise AssertionError(f"unexpected range query {q}")

    def loki_lines(self, q: str, start: int, end: int, limit: int = 50) -> list[tuple[dict, str]]:
        self._maybe_fail()
        self.queries.append(q)
        return self.records


class FakeGuard:
    """soakextras.TempoGuard's interface over canned traces; counts the reads."""

    def __init__(self, tempo: Tempo | None, hits: dict[str, list[str]] | None = None, start_s: int = ROOT_START,
                 error: Exception | None = None) -> None:
        self.tempo = tempo
        self.hits = hits or {}
        self.start_s = start_s
        self.error = error
        self.reads = 0

    def search(self, q: str, start: int, end: int, limit: int) -> list[dict]:
        self.reads += 1
        if self.error:
            raise self.error
        for needle, traces in self.hits.items():
            if needle in q:
                return [{"traceID": tr, "startTimeUnixNano": str((self.start_s + i) * 10**9),
                         "durationMs": ROOT_SECONDS * 1000} for i, tr in enumerate(traces)]
        return []

    def trace(self, tid: str):
        self.reads += 1
        if self.error:
            raise self.error
        if self.tempo is None or tid not in self.tempo.traces:
            return None
        return self.tempo.data(tid)


def leg_guard(leg: Leg, **kw) -> FakeGuard:
    v = leg.variant
    return FakeGuard(leg.t, {f'"{mp.svc(v, "producer")}"': [leg.trace],
                             f'"{mp.svc(v, "linkonly")}"': leg.link_traces}, **kw)


class FakeReader:
    def __init__(self, cr: dict | None = None, error: Exception | None = None) -> None:
        self.cr = cr if cr is not None else {"spec": {"config": {
            "connectors": {"service_graph": {"store": {"ttl": "2s", "max_items": 1000}},
                           "span_metrics": {"dimensions": [{"name": "messaging.system.name"}]}},
            "processors": {"tail_sampling": {"decision_wait": "30s", "num_traces": 50000,
                                             "policies": [{"name": "errors"}]},
                           "batch": {"timeout": "5s"}, "memory_limiter": {}}}}}
        self.error = error

    def kget(self, args: list[str]) -> dict:
        if self.error:
            raise self.error
        return self.cr


def layout_of(leg: Leg) -> mp.Layout:
    data = leg.t.data(leg.trace)
    lay = mp.layout(leg.variant, RUN, verify.parse_trace(data), mp.mongoprobe.span_times(data))
    for lt in leg.link_traces:
        lay.linkonly += [s for s in verify.parse_trace(leg.t.data(lt)) if s.kind == "consumer"]
    return lay


def find(lay: mp.Layout, pred) -> verify.Span:
    return next(s for s in lay.spans + lay.linkonly if pred(s))


class ExpectedFileTests(unittest.TestCase):
    def test_file_loads_with_every_variant_and_cell(self):
        e = mp.load_expected()
        self.assertEqual(sorted(e), sorted(mp.VARIANTS))
        for variant, cells in e.items():
            self.assertEqual(sorted(cells), sorted(mp.CELLS))
            for cell, entry in cells.items():
                reason = mp.not_applicable(variant, cell)
                self.assertEqual(entry["expect"], "pass" if reason is None else f"n/a:{reason}", (variant, cell))

    def test_na_reasons_are_slugs_with_text(self):
        for v in mp.VARIANTS:
            for c in mp.CELLS:
                r = mp.not_applicable(v, c)
                if r is not None:
                    self.assertRegex(r, r"^[a-z0-9][a-z0-9-]*$")
                    self.assertIn(r, mp.NA_TEXT)
        self.assertEqual(mp.not_applicable("node-kafka", "acks0"), "kafkajs-acks0-no-partition")
        self.assertIsNone(mp.not_applicable("dotnet-kafka", "acks0"))
        self.assertEqual(mp.not_applicable("go-kafka", "gauge"), "rabbitmq-only")


class TraceCellTests(unittest.TestCase):
    def test_every_language_leg_passes_on_the_contract_trace(self):
        for variant in mp.VARIANTS:
            if mp.is_ring(variant):
                continue
            with self.subTest(variant=variant):
                leg = Leg(variant)
                lay = layout_of(leg)
                checks = [mp.check_send(lay), mp.check_process(lay), mp.check_linkonly(lay),
                          mp.check_delayed(lay, DELAY), mp.check_server(lay.messaging(), leg.system)]
                if leg.system == "kafka":
                    checks.append(mp.check_acks0(lay))
                else:
                    checks += [mp.check_rpc(lay), mp.check_closed_channel(lay)]
                for obs in checks:
                    self.assertEqual(obs.state, verify.OBS_PASS, obs.detail)

    def test_send_regressions(self):
        leg = Leg("go-kafka")
        lay = layout_of(leg)
        send = find(lay, lambda s: s.span_id == leg.ids["send"][0][0])
        send.attrs["messaging.kafka.message.key"] = "k"
        del send.attrs["messaging.kafka.offset"]
        err = find(lay, lambda s: s.span_id == leg.ids["broker_error"][0][0])
        err.attrs["error.type"] = "_MSG_TIMED_OUT"
        err.message = "broker said something"
        obs = mp.check_send(lay)
        self.assertEqual(obs.state, verify.OBS_FAIL)
        for needle in ("message key", "no messaging.kafka.offset", "MESSAGE_TOO_LARGE", "status description"):
            self.assertIn(needle, obs.detail)

    def test_send_count_and_scope(self):
        leg = Leg("python-rabbitmq")
        lay = layout_of(leg)
        lay.sends["send"].pop()
        lay.sends["fail"][0].scope = "pika"
        obs = mp.check_send(lay)
        self.assertIn("send: 2 send spans (want 3)", obs.detail)
        self.assertIn("scope 'pika'", obs.detail)

    def test_process_needs_parent_link_status_and_settlement(self):
        leg = Leg("dotnet-rabbitmq")
        lay = layout_of(leg)
        fail = find(lay, lambda s: s.span_id == leg.proc_id("fail"))
        fail.status = "unset"
        nack = find(lay, lambda s: s.span_id == leg.proc_id("nack"))
        nack.attrs[mp.REQUEUE] = "true"
        ok = find(lay, lambda s: s.span_id == leg.ids["send"][0][1])
        ok.links = []
        obs = mp.check_process(lay)
        self.assertEqual(obs.state, verify.OBS_FAIL)
        self.assertIn("fail process: status unset (want error)", obs.detail)
        self.assertIn("(want nack, false; MQ-D12)", obs.detail)
        self.assertIn("no link to its send span", obs.detail)

    def test_kafka_process_needs_the_group(self):
        leg = Leg("node-kafka")
        lay = layout_of(leg)
        find(lay, lambda s: s.span_id == leg.proc_id("send")).attrs["messaging.consumer.group.name"] = "other"
        self.assertIn("messaging.consumer.group.name='other'", mp.check_process(lay).detail)

    def test_linkonly_must_not_be_a_child_and_must_link_once(self):
        leg = Leg("go-rabbitmq")
        lay = layout_of(leg)
        first = lay.linkonly[0]
        first.parent_id = leg.ids["linkonly"][0][0]
        first.links = []
        obs = mp.check_linkonly(lay)
        self.assertIn("child of its send span", obs.detail)
        self.assertIn("0 link(s), 0 to a linkonly send", obs.detail)
        lay.linkonly = []
        self.assertEqual(mp.check_linkonly(lay).state, verify.OBS_FAIL)
        self.assertEqual(mp.check_linkonly(lay, "boom").state, verify.OBS_ERROR)

    def test_delayed_must_last_the_delay(self):
        lay = layout_of(Leg("go-kafka"))
        self.assertEqual(mp.check_delayed(lay, DELAY).state, verify.OBS_PASS)
        self.assertIn("want at least the 80s delay", mp.check_delayed(lay, 80).detail)

    def test_server_address_is_the_bootstrap_not_the_listener(self):
        lay = layout_of(Leg("dotnet-kafka"))
        lay.all_sends()[0].attrs["server.address"] = "broker.probe-kafka.dev-otel-libs.svc.cluster.local"
        obs = mp.check_server(lay.messaging(), "kafka", [{"__name__": mp.SENT, "server_address": "10.0.0.1",
                                                           "server_port": "9092"}])
        self.assertIn("(the advertised listener)", obs.detail)
        self.assertIn("server_address='10.0.0.1'", obs.detail)
        self.assertEqual(mp.check_server([], "kafka").state, verify.OBS_NODATA)

    def test_acks0_offset_must_be_absent(self):
        leg = Leg("go-kafka")
        lay = layout_of(leg)
        find(lay, lambda s: s.span_id == leg.ids["acks0"][0][0]).attrs["messaging.kafka.offset"] = "3"
        self.assertIn("under acks 0 (want none)", mp.check_acks0(lay).detail)

    def test_rpc_reply_shape(self):
        leg = Leg("node-rabbitmq")
        lay = layout_of(leg)
        lay.reply_sends[0].name = "publish amq.gen-abc"
        lay.reply_procs[0].attrs["messaging.destination.name"] = ""
        obs = mp.check_rpc(lay, [{"messaging_operation_name": "process", "messaging_destination_template": "amq.gen-x"}])
        self.assertIn("want 'publish amq.default'", obs.detail)
        self.assertIn("want amq.gen-..., MX14 H1", obs.detail)
        self.assertIn("carries the amq.gen- queue", obs.detail)

    def test_closed_channel_needs_channel_error(self):
        leg = Leg("python-rabbitmq")
        lay = layout_of(leg)
        lay.sends["closed_channel"][0].attrs["error.type"] = "_OTHER"
        self.assertIn("want 'channel-error'", mp.check_closed_channel(lay).detail)

    def test_missing_root_and_step_are_problems(self):
        leg = Leg("go-kafka")
        data = leg.t.data(leg.trace)
        spans = [s for s in verify.parse_trace(data) if s.name != mp.ROOT_SPAN]
        lay = mp.layout(leg.variant, RUN, spans)
        self.assertIn("0 root spans", mp.check_send(lay).detail)


class RecordTests(unittest.TestCase):
    def test_records_pass_and_absence_fails(self):
        leg = Leg("go-kafka")
        lay = layout_of(leg)
        recs = mp.Records(lines=records_for(leg))
        self.assertEqual(mp.check_record(recs, lay).state, verify.OBS_PASS)
        extra = recs.lines + [({"service_name": mp.svc(leg.variant, "producer"), "messaging_system_name": "kafka",
                                "error_type": "MESSAGE_TOO_LARGE"}, "")]
        obs = mp.check_record(mp.Records(lines=extra), lay)
        self.assertIn("other messaging record", obs.detail)
        obs = mp.check_record(mp.Records(lines=recs.lines[:1]), lay)
        self.assertIn("0 ProbeHandlerError records", obs.detail)
        self.assertEqual(mp.check_record(mp.Records(error="x"), lay).state, verify.OBS_ERROR)

    def test_records_of_another_run_are_ignored(self):
        leg = Leg("go-kafka")
        lines = records_for(leg) + [({"service_name": "x", "messaging_system_name": "kafka", "error_type": "Other",
                                      "otel_libs_run": "older"}, "")]
        self.assertEqual(mp.check_record(mp.Records(lines=lines), layout_of(leg)).state, verify.OBS_PASS)

    def test_unsampled_control(self):
        leg = Leg("dotnet-kafka")
        lay = layout_of(leg)
        guard = leg_guard(leg)
        tempo = mp.GuardedTempo(guard)
        cache = verify.TraceCache(tempo, sleep=lambda s: None)
        recs = mp.Records(lines=records_for(leg))
        obs = mp.check_unsampled(recs, lay, cache, tempo, RUN, ROOT_START, NOW)
        self.assertEqual(obs.state, verify.OBS_PASS, obs.detail)
        sampled = copy.deepcopy(recs.lines)
        sampled[0][0]["flags"] = "1"
        sampled[0][0]["trace_id"] = leg.trace
        obs = mp.check_unsampled(mp.Records(lines=sampled), lay, cache, tempo, RUN, ROOT_START, NOW)
        self.assertIn("sampled flag is on", obs.detail)
        self.assertIn("producer's sampled trace", obs.detail)
        self.assertIn("is in Tempo", obs.detail)
        guard.hits[f'"{mp.svc(leg.variant, "producer-off")}"'] = ["ff" * 16]
        obs = mp.check_unsampled(recs, lay, cache, tempo, RUN, ROOT_START, NOW)
        self.assertIn("trace(s) of mq-dotnet-kafka-producer-off in Tempo", obs.detail)
        obs = mp.check_unsampled(mp.Records(lines=recs.lines[1:]), lay, cache, tempo, RUN, ROOT_START, NOW)
        self.assertEqual(obs.state, verify.OBS_FAIL)


WIN = mp.Window(run=RUN, start=ROOT_START - 60, end=NOW - 200, now=NOW)


class MetricTests(unittest.TestCase):
    def pairs(self, variant: str) -> dict:
        return mp.instances(FakeBackends(variant=variant), WIN, variant)

    def test_metrics_pass_for_both_systems(self):
        for variant in ("go-kafka", "dotnet-rabbitmq"):
            with self.subTest(variant=variant):
                leg = Leg(variant)
                b = FakeBackends(leg)
                pairs = mp.instances(b, WIN, variant)
                obs = mp.check_metrics(mp.read_series(b, WIN, pairs), mp.read_counts(b, WIN, pairs), leg.system, pairs)
                self.assertEqual(obs.state, verify.OBS_PASS, obs.detail)

    def test_metric_regressions(self):
        leg = Leg("go-rabbitmq")
        b = FakeBackends(leg)
        pairs = mp.instances(b, WIN, leg.variant)
        series = mp.read_series(b, WIN, pairs)
        series = [s for s in series if not (s["__name__"].endswith("_bucket") and s.get("le") == "7.5")]
        series.append({"__name__": mp.SENT, "job": "j", "instance": "inst-producer", "messaging_kafka_offset": "1",
                       "messaging_destination_template": "amq.gen-x"})
        counts = mp.read_counts(b, WIN, pairs)
        counts[("producer", mp.SENT, "not-found")] = 2.0
        obs = mp.check_metrics(series, counts, leg.system, pairs)
        for needle in ("unbounded labels ['messaging_kafka_offset']", "is not a template", "want the 14 of MQ-D14",
                       "producer messaging_client_sent_messages_total error_type=not-found: 2 (want 1)"):
            self.assertIn(needle, obs.detail)
        self.assertEqual(mp.check_metrics([], {}, "kafka", pairs).state, verify.OBS_NODATA)

    def test_want_counts(self):
        k = mp.want_counts("kafka")
        self.assertEqual(k[("producer", mp.SENT, "")], 8)
        self.assertEqual(k[("producer", mp.SENT, "MESSAGE_TOO_LARGE")], 1)
        self.assertEqual(k[("consumer", mp.CONSUMED_MESSAGES, "")], 7)
        self.assertEqual(k[("consumer", mp.PROCESS_DURATION, "")], 5)
        r = mp.want_counts("rabbitmq")
        self.assertEqual(r[("producer", mp.SENT, "")], 9)
        self.assertEqual(r[("consumer", mp.CONSUMED_MESSAGES, "")], 8)
        self.assertEqual(r[("consumer", mp.SENT, "")], 1)
        self.assertEqual(r[("producer", mp.CONSUMED_MESSAGES, "")], 1)

    def test_gauge(self):
        variant = "python-rabbitmq"
        pairs = self.pairs(variant)
        dlq = f"{mp.prefix(RUN, variant)}.dlq"
        ok = mp.check_gauge(FakeBackends(variant=variant), WIN, variant, pairs, {dlq: 3})
        self.assertEqual(ok.state, verify.OBS_PASS, ok.detail)
        self.assertEqual(mp.check_gauge(FakeBackends(variant=variant), WIN, variant, pairs, None).state,
                         verify.OBS_BLOCKED)
        bad = mp.check_gauge(FakeBackends(variant=variant, gauge=2), WIN, variant, pairs, {dlq: 3})
        self.assertIn("gauge 2 != messages_ready 3", bad.detail)
        self.assertEqual(mp.check_gauge(FakeBackends(variant=variant, gauge="none"), WIN, variant, pairs, {dlq: 3}).state,
                         verify.OBS_FAIL)

    def test_load_queues(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "q.json"
            p.write_text('[{"name": "a", "messages_ready": 3}]', encoding="utf-8")
            self.assertEqual(mp.load_queues(p), ({"a": 3}, ""))
            p.write_text("nope", encoding="utf-8")
            self.assertIsNone(mp.load_queues(p)[0])
        self.assertEqual(mp.load_queues(None), (None, ""))

    def test_edges(self):
        leg = Leg("go-rabbitmq")
        self.assertEqual(mp.check_edge(FakeBackends(leg), WIN, leg.variant).state, verify.OBS_PASS)
        want, _ = mp.want_edges(leg.variant)
        more = dict(want)
        more[(mp.svc(leg.variant, "producer"), mp.svc(leg.variant, "consumer"))] += 1
        obs = mp.check_edge(FakeBackends(leg, edges=edge_series(more)), WIN, leg.variant)
        self.assertIn("the delayed message formed an edge", obs.detail)
        less = {k: v for k, v in want.items() if k[1] != mp.svc(leg.variant, "linkonly")}
        obs = mp.check_edge(FakeBackends(leg, edges=edge_series(less)), WIN, leg.variant)
        self.assertIn("mq-go-rabbitmq-linkonly: +0 (want +2)", obs.detail)
        self.assertEqual(mp.check_edge(FakeBackends(leg, edges=[]), WIN, leg.variant).state, verify.OBS_NODATA)
        self.assertEqual(mp.check_edge(FakeBackends(leg, fail=verify.QueryError), WIN, leg.variant).state,
                         verify.OBS_ERROR)

    def test_span_metrics(self):
        leg = Leg("go-kafka")
        lay = layout_of(leg)
        self.assertEqual(mp.check_span_metrics(FakeBackends(leg), WIN, leg.variant, lay).state, verify.OBS_PASS)
        obs = mp.check_span_metrics(FakeBackends(leg, span_metrics=FakeBackends(leg).span_metrics[:1]), WIN,
                                    leg.variant, lay)
        self.assertIn("no STATUS_CODE_ERROR series", obs.detail)

    def test_exemplars(self):
        leg = Leg("go-kafka")
        cache = verify.TraceCache(mp.GuardedTempo(leg_guard(leg)), sleep=lambda s: None)
        ex = {f"{mp.OP_DURATION}_bucket": [{"seriesLabels": {}, "exemplars": [
                  {"labels": {"trace_id": leg.trace, "span_id": leg.ids["send"][0][0]}}]}],
              f"{mp.PROCESS_DURATION}_bucket": [{"seriesLabels": {}, "exemplars": [
                  {"labels": {"trace_id": leg.trace, "span_id": leg.ids["send"][0][1]}}]}]}
        pairs = self.pairs(leg.variant)
        obs = mp.check_exemplar(FakeBackends(leg, exemplars=ex), WIN, leg.variant, pairs, cache, True, "")
        self.assertEqual(obs.state, verify.OBS_PASS, obs.detail)
        wrong = copy.deepcopy(ex)
        wrong[f"{mp.PROCESS_DURATION}_bucket"][0]["exemplars"][0]["labels"]["span_id"] = leg.ids["send"][0][0]
        obs = mp.check_exemplar(FakeBackends(leg, exemplars=wrong), WIN, leg.variant, pairs, cache, True, "")
        self.assertIn("not a consumer span", obs.detail)
        obs = mp.check_exemplar(FakeBackends(leg), WIN, leg.variant, pairs, cache, True, "")
        self.assertEqual((obs.state, obs.series), (verify.OBS_NODATA, True))
        self.assertEqual(mp.check_exemplar(FakeBackends(leg), WIN, leg.variant, pairs, cache, False, "").state,
                         verify.OBS_BLOCKED)


class SentinelTests(unittest.TestCase):
    def test_clean_leg_passes_and_the_vhost_is_only_allowed_on_the_gauge(self):
        leg = Leg("go-rabbitmq")
        lay = layout_of(leg)
        series = series_for(leg)
        obs = mp.check_sentinel(leg.variant, lay.spans, mp.Records(lines=records_for(leg)), series, "")
        self.assertEqual(obs.state, verify.OBS_PASS, obs.detail)
        self.assertIn("vhost on the gauge 1", obs.detail)
        bad = series + [{"__name__": mp.SENT, VHOST_LABEL: mp.VHOST}]
        obs = mp.check_sentinel(leg.variant, lay.spans, mp.Records(), bad, "")
        self.assertIn(f"Prometheus {mp.SENT} label {VHOST_LABEL}", obs.detail)

    def test_hits_in_spans_records_and_series_never_print_the_value(self):
        leg = Leg("node-kafka")
        lay = layout_of(leg)
        lay.spans[3].attrs["messaging.kafka.message.key"] = "parity-secret-key"
        recs = mp.Records(lines=[({"service_name": "s", "x": "parity-secret-header"}, "parity-secret-payload")])
        obs = mp.check_sentinel(leg.variant, lay.spans, recs, [{"__name__": "m", "url": "amqp://parity-secret-user@h"}],
                                "")
        self.assertEqual(obs.state, verify.OBS_FAIL)
        for needle in ("attr messaging.kafka.message.key", "Loki s record body", "Loki s label x", "Prometheus m label url"):
            self.assertIn(needle, obs.detail)
        self.assertNotIn("parity-secret-key", obs.detail)
        self.assertNotIn("amqp://", obs.detail)

    def test_rabbitmq_leg_needs_the_gauge_vhost(self):
        leg = Leg("go-rabbitmq")
        obs = mp.check_sentinel(leg.variant, layout_of(leg).spans, mp.Records(), [], "")
        self.assertIn("the gauge carries no", obs.detail)
        self.assertEqual(mp.check_sentinel(leg.variant, [], mp.Records(), [], "").state, verify.OBS_NODATA)
        self.assertEqual(mp.check_sentinel(leg.variant, [], mp.Records(error="x"), [], "").state, verify.OBS_ERROR)


VHOST_LABEL = mp.VHOST_LABEL


class RingTests(unittest.TestCase):
    def test_ring_trace_passes_and_breaks(self):
        for variant in ("ring-kafka", "ring-rabbitmq"):
            with self.subTest(variant=variant):
                t, ids = ring_traces(variant)
                traces = [verify.parse_trace(t.data(i)) for i in ids]
                obs = mp.check_ring_trace(variant, RUN, traces, 2)
                self.assertEqual(obs.state, verify.OBS_PASS, obs.detail)
                self.assertIn("2 complete chains", obs.detail)
        t, ids = ring_traces("ring-kafka")
        traces = [verify.parse_trace(t.data(i)) for i in ids]
        broken = next(s for s in traces[0] if s.service == "mq-python-kafka-ring" and s.kind == "consumer")
        broken.links = []
        obs = mp.check_ring_trace("ring-kafka", RUN, traces, 2)
        self.assertIn("python: no 'process mq.mx15t1.ring.1'", obs.detail)
        self.assertIn("1 ring traces (want 2)", mp.check_ring_trace("ring-kafka", RUN, traces[1:], 2).detail)
        self.assertEqual(mp.check_ring_trace("ring-kafka", RUN, [], 2).state, verify.OBS_NODATA)

    def test_ring_edges(self):
        v = "ring-rabbitmq"
        b = FakeBackends(variant=v, edges=edge_series(mp.ring_want(v, 2)), failed=[])
        self.assertEqual(mp.check_ring_edge(b, WIN, v, 2).state, verify.OBS_PASS)
        short = FakeBackends(variant=v, edges=edge_series(mp.ring_want(v, 1)), failed=[])
        self.assertIn("+1 (want +2)", mp.check_ring_edge(short, WIN, v, 2).detail)
        self.assertEqual(set(mp.ring_want(v, 2)), {("mq-go-rabbitmq-ring", "mq-dotnet-rabbitmq-ring"),
                                                   ("mq-dotnet-rabbitmq-ring", "mq-python-rabbitmq-ring"),
                                                   ("mq-python-rabbitmq-ring", "mq-node-rabbitmq-ring"),
                                                   ("mq-node-rabbitmq-ring", "mq-go-rabbitmq-ring")})


class SettingsTests(unittest.TestCase):
    def test_gateway_settings_recorded(self):
        lines = mp.gateway_settings(FakeReader())
        text = "\n".join(lines)
        self.assertIn('"decision_wait": "30s"', text)
        self.assertIn('"policies": ["errors"]', text)
        self.assertIn('"ttl": "2s"', text)
        self.assertIn('"dimensions": ["messaging.system.name"]', text)
        self.assertIn('"timeout": "5s"', text)
        self.assertNotIn("memory_limiter", text)
        self.assertIn("unreadable", mp.gateway_settings(FakeReader(error=RuntimeError("no")))[0])
        self.assertIn("text", mp.gateway_settings(FakeReader(cr={"spec": {"config": "a: b"}}))[0])


class ForeignQueryError(Exception):
    """Stands for __main__.QueryError when verify.py runs as a script."""


QueryError = ForeignQueryError  # main_messaging reads it from the Backends' module (this one)


class MainTests(unittest.TestCase):
    def args(self, **kw):
        base = dict(run=RUN, variants=["go-kafka"], window=5400, settle=120, delay=DELAY, ring_messages=2,
                    queues_file=None, expected=mp.EXPECTED, min_interval=6.0, context="k8s01")
        base.update(kw)
        return type("Args", (), base)()

    def run_main(self, b, guard, **kw) -> tuple[int, str]:
        out = io.StringIO()
        saved = sys.stdout
        sys.stdout = out
        try:
            code = mp.main_messaging(b, self.args(**kw), NOW, guard=guard, reader=FakeReader())
        finally:
            sys.stdout = saved
        return code, out.getvalue()

    def exemplars(self, leg: Leg) -> dict:
        return {f"{mp.OP_DURATION}_bucket": [{"seriesLabels": {}, "exemplars": [
                    {"labels": {"trace_id": leg.trace, "span_id": leg.ids["send"][0][0]}}]}],
                f"{mp.PROCESS_DURATION}_bucket": [{"seriesLabels": {}, "exemplars": [
                    {"labels": {"trace_id": leg.trace, "span_id": leg.ids["send"][0][1]}}]}]}

    def test_kafka_leg_end_to_end(self):
        leg = Leg("go-kafka")
        code, out = self.run_main(FakeBackends(leg, exemplars=self.exemplars(leg)), leg_guard(leg))
        self.assertEqual(code, 0, out)
        self.assertIn("verify messaging: NA 5, PASS 13; OK", out)
        self.assertIn("decision_wait", out)
        self.assertIn("Tempo metrics-generator: not run on k8s01", out)

    def test_rabbitmq_leg_end_to_end_with_the_queue_snapshot(self):
        leg = Leg("dotnet-rabbitmq")
        with tempfile.TemporaryDirectory() as d:
            q = Path(d) / "q.json"
            q.write_text(f'[{{"name": "{mp.prefix(RUN, leg.variant)}.dlq", "messages_ready": 3}}]', encoding="utf-8")
            code, out = self.run_main(FakeBackends(leg, exemplars=self.exemplars(leg)), leg_guard(leg),
                                      variants=[leg.variant], queues_file=q)
        self.assertEqual(code, 0, out)
        self.assertIn("verify messaging: NA 3, PASS 15; OK", out)

    def test_node_exemplar_is_na_while_the_series_exist(self):
        leg = Leg("node-kafka")
        code, out = self.run_main(FakeBackends(leg), leg_guard(leg), variants=[leg.variant])
        self.assertEqual(code, 0, out)
        self.assertRegex(out, r"NA\s+node-kafka exemplar")
        self.assertRegex(out, r"NA\s+node-kafka acks0")

    def test_ring_end_to_end(self):
        v = "ring-kafka"
        t, ids = ring_traces(v)
        guard = FakeGuard(t, {'"mq-go-kafka-ring"': ids})
        b = FakeBackends(variant=v, edges=edge_series(mp.ring_want(v, 2)), failed=[], series=[])
        code, out = self.run_main(b, guard, variants=[v])
        self.assertEqual(code, 0, out)
        self.assertIn("verify messaging: NA 14, PASS 4; OK", out)

    def test_missing_trace_and_too_early(self):
        leg = Leg("go-kafka")
        code, out = self.run_main(FakeBackends(leg), FakeGuard(None))
        self.assertEqual(code, 1)
        self.assertRegex(out, r"FAIL\s+go-kafka send: no producer trace")
        code, out = self.run_main(FakeBackends(leg), leg_guard(leg, start_s=NOW - 60))
        self.assertEqual(code, 1)
        for cell in ("metrics", "edge", "span_metrics"):
            self.assertRegex(out, rf"BLOCKED\s+go-kafka {cell}: verified too early")

    def test_guard_stop_and_foreign_query_error(self):
        leg = Leg("go-kafka")
        code, out = self.run_main(FakeBackends(leg), leg_guard(leg, error=RuntimeError("stopped")))
        self.assertEqual(code, 1)
        self.assertIn("Tempo read error: RuntimeError: stopped", out)
        code, out = self.run_main(FakeBackends(leg, fail=ForeignQueryError), leg_guard(leg))
        self.assertEqual(code, 1)
        self.assertIn(ForeignQueryError, mp.QUERY_ERRORS)

    def test_usage_errors(self):
        leg = Leg("go-kafka")
        for kw in ({"settle": 60}, {"window": 0}, {"delay": 0}, {"ring_messages": 11}, {"min_interval": 1.0},
                   {"min_interval": float("nan")}, {"expected": Path("/nonexistent/expected.json")}):
            with self.subTest(kw=kw):
                saved, sys.stderr = sys.stderr, io.StringIO()
                try:
                    code = mp.main_messaging(FakeBackends(leg), self.args(**kw), NOW, guard=leg_guard(leg),
                                             reader=FakeReader())
                finally:
                    sys.stderr = saved
                self.assertEqual(code, 2)

    def test_cli_registers_the_mode(self):
        parser = verify.argparse.ArgumentParser()
        sub = parser.add_subparsers(dest="mode")
        mp.add_parser(sub)
        args = parser.parse_args(["messaging", "--run", RUN, "--variants", "go-kafka,ring-rabbitmq",
                                  "--queues-file", "/tmp/q.json"])
        self.assertEqual(args.variants, ["go-kafka", "ring-rabbitmq"])
        self.assertEqual(args.window, 5400)
        self.assertEqual(args.queues_file, Path("/tmp/q.json"))
        saved, sys.stderr = sys.stderr, io.StringIO()
        try:
            with self.assertRaises(SystemExit):
                parser.parse_args(["messaging", "--run", RUN, "--variants", "go"])
        finally:
            sys.stderr = saved

    def test_root_query(self):
        self.assertEqual(mp.root_query("go-kafka", "r1", "producer", mp.ROOT_SPAN),
                         '{resource.service.name="mq-go-kafka-producer" && resource.otel_libs.run="r1" '
                         '&& name="mq.probe"}')


class ScriptTests(unittest.TestCase):
    """probe.sh render and the input checks of probe.sh and build-messagingprobe.sh (no cluster, no Docker)."""

    PROBE = K8S / "messaging" / "probe.sh"
    BUILD = K8S / "build-messagingprobe.sh"

    def sh(self, script: Path, *args: str, **env: str) -> subprocess.CompletedProcess:
        full = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "TAG": "abc1234", "RUN": RUN, **env}
        return subprocess.run(["bash", str(script), *args], capture_output=True, text=True, env=full,
                              timeout=60, check=False)

    def render(self, **env: str) -> str:
        proc = self.sh(self.PROBE, "render", **env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout

    def test_render_pins_the_brokers(self):
        out = self.render()
        self.assertRegex(out, r"image: docker\.io/apache/kafka:4\.4\.0@sha256:[0-9a-f]{64}")
        self.assertRegex(out, r"image: docker\.io/library/rabbitmq:4\.4\.1-alpine@sha256:[0-9a-f]{64}")
        self.assertNotIn(":latest", out)
        self.assertEqual(set(re.findall(r"namespace: (\S+)", out)), {"dev-otel-libs"})
        self.assertEqual(len(re.findall(r"^kind: Deployment", out, re.M)), 2)
        self.assertIn('value: "PLAINTEXT://broker.probe-kafka.dev-otel-libs.svc.cluster.local:9092"', out)
        self.assertIn("name: probe-kafka-bootstrap", out)
        self.assertIn('{name: KAFKA_HEAP_OPTS, value: "-Xmx384m -Xms384m"}', out)
        self.assertIn('{name: KAFKA_AUTO_CREATE_TOPICS_ENABLE, value: "false"}', out)
        self.assertIn("{name: RABBITMQ_DEFAULT_VHOST, value: parity-secret-vhost}", out)
        self.assertNotIn("kind: Secret", out)
        self.assertEqual(len(re.findall(r"emptyDir:", out)), 5 + 10 * 5)

    def test_render_one_job_per_leg_four_containers_each(self):
        out = self.render()
        jobs = re.findall(r"name: mqprobe-([a-z0-9-]+)-" + RUN + r"\n", out)
        self.assertEqual(sorted(jobs), sorted(mp.VARIANTS))
        for name in jobs:
            self.assertLessEqual(len(f"mqprobe-{name}-{RUN}"), 63)
        for doc in out.split("\n---\n"):
            if "kind: Job" in doc:
                self.assertEqual(len(re.findall(r"^        - name: \S+\n          image: ", doc, re.M)), 4)
        self.assertIn("image: harbor.staffops.space/development/otel-libs-mqprobe-dotnet:abc1234", out)
        self.assertIn('command: ["/usr/local/bin/rabbitmqprobe"]', out)
        self.assertIn("{name: OTEL_SERVICE_NAME, value: mq-python-kafka-producer-off}", out)
        self.assertEqual(out.count("{name: OTEL_TRACES_SAMPLER, value: always_off}"), 8)
        self.assertIn("{name: OTEL_SERVICE_NAME, value: mq-node-rabbitmq-ring}", out)
        self.assertIn('otel_libs.run=mx15t1,otel_libs.leg=go-kafka,otel_libs.role=linkonly"}', out)
        self.assertIn('{name: KAFKA_BOOTSTRAP, value: "probe-kafka-bootstrap:9092"}', out)
        self.assertIn("secretKeyRef: {name: probe-rabbitmq, key: password}", out)
        self.assertNotRegex(out, r"RABBITMQ_PASSWORD, value")

    def test_render_one_leg(self):
        out = self.render(LEGS="ring-kafka")
        self.assertEqual(len(re.findall(r"^kind: Job", out, re.M)), 1)
        self.assertIn('{name: PROBE_RING_IN, value: "3"}', out)

    def test_probe_input_checks(self):
        for env, needle in (({"LEGS": "ruby-kafka"}, "unknown leg"), ({"LANGS": "ruby"}, "unknown language"),
                            ({"RUN": "Bad_Run"}, "RUN"), ({"TAG": "latest"}, "latest"),
                            ({"KEEP_JOBS": "2"}, "KEEP_JOBS"), ({"DELAY_S": "999"}, "DELAY_S"),
                            ({"RING_MESSAGES": "0"}, "RING_MESSAGES")):
            with self.subTest(env=env):
                proc = self.sh(self.PROBE, "render", **env)
                self.assertEqual(proc.returncode, 2, proc.stderr)
                self.assertIn(needle, proc.stderr)
        self.assertEqual(self.sh(self.PROBE, "nonsense").returncode, 2)

    def test_build_script_input_checks(self):
        for args, env, needle in ((("ruby",), {}, "unknown target"), (("go",), {"TAG": "latest"}, "latest"),
                                  (("go",), {"PUSH": "2"}, "PUSH"), (("go",), {"MIN_FREE_GB": "x"}, "MIN_FREE_GB")):
            with self.subTest(args=args, env=env):
                proc = self.sh(self.BUILD, *args, **env)
                self.assertEqual(proc.returncode, 2, proc.stderr)
                self.assertIn(needle, proc.stderr)


if __name__ == "__main__":
    unittest.main()
