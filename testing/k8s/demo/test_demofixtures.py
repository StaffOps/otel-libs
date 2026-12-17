"""Tests for ``verify.py record`` (specs/demo-environment DE20): the read-only
fixture record path. Standard library unittest; no cluster access."""

from __future__ import annotations

import argparse
import contextlib
import copy
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import demofixtures  # noqa: E402
import soakextras  # noqa: E402
import verify  # noqa: E402

FIXTURES = HERE / "fixtures"
VERSION = "ac417bc"  # the demo image tag of the committed fixtures (test_verify_demo.FIXTURE_IMAGE)


def fixture(lang: str, scen: str) -> dict:
    """The recorded trace (run mx18c; the ok trace holds the MX20 demo leg)."""
    return json.loads((FIXTURES / f"tempo-{lang}-{scen}.json").read_text())


def pre_leg(lang: str) -> dict:
    """The recorded ok trace without the demo leg's spans (images before MX19)."""
    data = fixture(lang, "ok")
    kafka, rabbit = verify.mq_destination(lang, "kafka"), verify.mq_destination(lang, "rabbitmq")
    leg = {f"send {kafka}", f"process {kafka}", verify.OUTBOX_RELAY, f"publish {rabbit}",
           f"process {rabbit}", "update orders", "find orders"}
    for batch in data["batches"]:
        for group in batch["scopeSpans"]:
            group["spans"] = [x for x in group["spans"] if x["name"] not in leg]
    return data


class FakeTempo:
    """soakextras.Sources double: searches answer the recorded fixtures' trace ids,
    traces by id, tempo-0 memory from ``mem``; counts reads."""

    def __init__(self, lang: str = "go", missing: str | None = None, mem: float = 1e9) -> None:
        self.reads: list[tuple[str, str]] = []
        self.traces = {}
        self.ids = {}
        self.missing = missing
        self.mem = mem
        self.mem_reads = 0
        for scen in demofixtures.SCENARIOS:
            data = fixture(lang, scen)
            tid = verify.parse_trace(data)[0].trace_id
            self.traces[tid] = data
            self.ids[scen] = tid

    def tempo_search(self, q: str, start: int, end: int, limit: int = 20) -> list[dict]:
        self.reads.append(("search", q))
        scen = q.split("span.demo.scenario=")[1].strip('"}')
        if scen == self.missing:
            return []
        return [{"traceID": "0" * 32, "startTimeUnixNano": "1"},
                {"traceID": self.ids[scen], "startTimeUnixNano": "9"}]

    def tempo_trace(self, trace_id: str) -> dict | None:
        self.reads.append(("trace", trace_id))
        return self.traces.get(trace_id)

    def prom(self, q: str, at: float) -> list[dict]:
        self.mem_reads += 1
        return [{"metric": {"cluster": "k8s01"}, "value": [at, str(self.mem)]}]


class FakeClock:
    def __init__(self) -> None:
        self.t = 100.0
        self.slept: list[float] = []

    def clock(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.slept.append(s)
        self.t += s


def guard(src: FakeTempo, clock: FakeClock | None = None) -> soakextras.TempoGuard:
    c = clock or FakeClock()
    return soakextras.TempoGuard(src, 10.0, clock=c.clock, sleep=c.sleep, wall=lambda: 1_000.0)


def args(**kw) -> argparse.Namespace:
    base = {"run": "20261116t1812", "lang": "go", "out": None, "min_interval": 6.0, "dry_run": False,
            "since": 3600, "context": "k8s01", "service_version": VERSION}
    return argparse.Namespace(**{**base, **kw})


class RecordTest(unittest.TestCase):
    def test_cut_strings_walks_dicts_and_lists(self):
        data = {"a": "x" * 300, "b": [{"c": "y" * 241}, 5, None], "d": "short"}
        out = demofixtures.cut_strings(data)
        self.assertEqual(len(out["a"]), 240)
        self.assertEqual(len(out["b"][0]["c"]), 240)
        self.assertEqual(out["b"][1:], [5, None])
        self.assertEqual(out["d"], "short")
        self.assertEqual(len(data["a"]), 300, "the input is not changed")

    def test_record_reads_through_tempo_guard_sequentially_and_throttled(self):
        src, c = FakeTempo(), FakeClock()
        traces = demofixtures.record(guard(src, c), "go", "20261116t1812", 0, 10)
        self.assertEqual(list(traces), list(demofixtures.SCENARIOS))
        self.assertEqual([r[0] for r in src.reads], ["search", "trace"] * 4)
        self.assertEqual(c.slept, [6.0] * 7, "at most 10 Tempo reads per minute")
        self.assertEqual(src.mem_reads, 1, "tempo-0 memory read before the batch")
        self.assertIn('resource.service.name="demo-go-worker"', src.reads[0][1])
        self.assertIn('resource.otel_libs.run="20261116t1812"', src.reads[0][1])
        self.assertEqual(src.reads[1][1], src.ids["ok"], "the hit with the latest start")

    def test_record_stops_at_the_tempo_memory_line(self):
        with self.assertRaisesRegex(demofixtures.RecordError, "stop line"):
            demofixtures.record(guard(FakeTempo(mem=3.5 * 2**30)), "go", "r", 0, 10)

    def test_record_refuses_a_gap_or_an_incomplete_trace(self):
        with self.assertRaisesRegex(demofixtures.RecordError, "db_error: no trace"):
            demofixtures.record(guard(FakeTempo(missing="db_error")), "go", "r", 0, 10)
        gone = FakeTempo()
        gone.traces.clear()
        with self.assertRaisesRegex(demofixtures.RecordError, "not found"):
            demofixtures.record(guard(gone), "go", "r", 0, 10)
        wrong = FakeTempo()
        wrong.traces[wrong.ids["ok"]] = fixture("go", "unhandled")
        with self.assertRaisesRegex(demofixtures.RecordError, "ok: trace .* no demo.drive"):
            demofixtures.record(guard(wrong), "go", "r", 0, 10)
        partial = FakeTempo()
        data = copy.deepcopy(fixture("go", "ok"))
        data["batches"] = [b for b in data["batches"]
                           if not any(a.get("value", {}).get("stringValue") == "demo-go-backend"
                                      for a in b["resource"]["attributes"])]
        partial.traces[partial.ids["ok"]] = data
        with self.assertRaisesRegex(demofixtures.RecordError, "lacks .*demo-go-backend"):
            demofixtures.record(guard(partial), "go", "r", 0, 10)

    def with_version(self, data: dict, version: str | None, batches=None) -> dict:
        data = copy.deepcopy(data)
        for i, batch in enumerate(data["batches"]):
            if batches is not None and i not in batches:
                continue
            attrs = [a for a in batch["resource"]["attributes"] if a["key"] != "service.version"]
            if version is not None:
                attrs.append({"key": "service.version", "value": {"stringValue": version}})
            batch["resource"]["attributes"] = attrs
        return data

    def test_record_narrows_the_search_to_the_service_version(self):
        src = FakeTempo()
        demofixtures.record(guard(src), "go", "r", 0, 10, VERSION)
        searches = [q for kind, q in src.reads if kind == "search"]
        self.assertEqual(len(searches), 4)
        self.assertTrue(all(f'resource.service.version="{VERSION}"' in q for q in searches))
        self.assertNotIn("service.version", demofixtures.scenario_query("go", "r", "ok"))

    def test_record_skips_a_newer_trace_of_another_image(self):
        src = FakeTempo()
        old = self.with_version(fixture("go", "ok"), "7080d19")
        old_id = "a" * 32
        src.traces[old_id] = old
        real = src.ids["ok"]

        def search(q, start, end, limit=20):
            src.reads.append(("search", q))
            self.assertEqual(limit, demofixtures.SEARCH_LIMIT)
            scen = q.split("span.demo.scenario=")[1].strip('"}')
            return [{"traceID": src.ids[scen], "startTimeUnixNano": "5"},
                    {"traceID": old_id, "startTimeUnixNano": "9"}] if scen == "ok" else \
                [{"traceID": src.ids[scen], "startTimeUnixNano": "9"}]
        src.tempo_search = search
        traces = demofixtures.record(guard(src), "go", "r", 0, 10, VERSION)
        self.assertEqual(verify.parse_trace(traces["ok"])[0].trace_id, real)
        self.assertEqual([r[1] for r in src.reads[:3]][1:], [old_id, real], "newest first, the old image skipped")

    def test_record_refuses_when_no_hit_carries_the_version_everywhere(self):
        src = FakeTempo()
        ids = [f"{i:032x}" for i in range(1, 6)]
        mixed = self.with_version(fixture("go", "ok"), "7080d19", batches={0})  # one batch of an old pod
        unset = self.with_version(fixture("go", "ok"), None)
        for i, tid in enumerate(ids):
            src.traces[tid] = mixed if i % 2 else unset
        src.tempo_search = lambda q, start, end, limit=20: (
            src.reads.append(("search", q)) or [{"traceID": t, "startTimeUnixNano": str(i)} for i, t in enumerate(ids)])
        with self.assertRaisesRegex(demofixtures.RecordError, f"ok: no trace with service.version {VERSION} .* 3 newest"):
            demofixtures.record(guard(src), "go", "r", 0, 10, VERSION)
        self.assertEqual([kind for kind, _ in src.reads], ["search"] + ["trace"] * demofixtures.MAX_CANDIDATES)
        self.assertEqual([t for kind, t in src.reads if kind == "trace"], ids[::-1][:3], "newest start first")

    def test_trace_versions_reads_every_batch(self):
        self.assertEqual(set(demofixtures.trace_versions(fixture("go", "ok"))), {VERSION})
        self.assertEqual(demofixtures.trace_versions(self.with_version(fixture("go", "unhandled"), None))[0], None)
        self.assertEqual(demofixtures.trace_versions({}), [])

    def test_default_service_version_is_the_demo_tag(self):
        ok = mock.Mock(returncode=0, stdout="ce368ed\n", stderr="")
        with mock.patch.object(demofixtures.subprocess, "run", return_value=ok) as run:
            self.assertEqual(demofixtures.default_service_version(), "ce368ed")
        self.assertEqual(run.call_args[0][0], ["bash", str(demofixtures.DEMO_TAG)])
        bad = mock.Mock(returncode=2, stdout="", stderr="demo-tag: not in a git checkout")
        with mock.patch.object(demofixtures.subprocess, "run", return_value=bad):
            with self.assertRaisesRegex(demofixtures.RecordError, "not in a git checkout; pass --service-version"):
                demofixtures.default_service_version()
        with mock.patch.object(demofixtures.subprocess, "run", side_effect=OSError("no bash")):
            with self.assertRaisesRegex(demofixtures.RecordError, "no bash"):
                demofixtures.default_service_version()

    def test_main_record_uses_the_demo_tag_unless_given(self):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(demofixtures, "default_service_version", return_value="abc1234") as dv, \
                contextlib.redirect_stdout(out):
            self.assertEqual(demofixtures.main_record(None, args(dry_run=True, service_version=None), 10_000), 0)
        dv.assert_called_once()
        self.assertIn('resource.service.version="abc1234"', out.getvalue())
        with mock.patch.object(demofixtures, "default_service_version",
                               side_effect=demofixtures.RecordError("demo-tag.sh: boom")), \
                contextlib.redirect_stderr(err):
            self.assertEqual(demofixtures.main_record(None, args(service_version=None), 10_000), 2)
        self.assertIn("demo-tag.sh: boom", err.getvalue())

    def test_required_spans_of_ok_name_the_demo_leg(self):
        # MX20 (messaging MQ-D25 items 3-5, MongoDB MG-D10).
        want = {("demo-go-api", "send demo.go.orders.kafka"), ("demo-go-worker", "process demo.go.orders.kafka"),
                ("demo-go-api", "demo.outbox.relay"), ("demo-go-api", "publish demo.go.orders.rabbitmq"),
                ("demo-go-worker", "process demo.go.orders.rabbitmq"), ("demo-go-backend", "update orders"),
                ("demo-go-backend", "find orders")}
        self.assertLessEqual(want, demofixtures.required_spans("go", "ok"))
        for scen in ("business_error", "db_error", "unhandled"):
            self.assertFalse(want & demofixtures.required_spans("go", scen), scen)

    def test_record_refuses_an_ok_trace_of_before_the_leg(self):
        src = FakeTempo()
        src.traces[src.ids["ok"]] = pre_leg("go")  # images without the leg
        with self.assertRaisesRegex(demofixtures.RecordError, "ok: trace .* lacks .*send demo.go.orders.kafka"):
            demofixtures.record(guard(src), "go", "r", 0, 10)

    def test_every_recorded_fixture_holds_its_required_span_set(self):
        for lang in verify.LANGS:
            for scen in demofixtures.SCENARIOS:
                spans = verify.parse_trace(fixture(lang, scen))
                have = {(s.service, s.name) for s in spans}
                self.assertLessEqual(demofixtures.required_spans(lang, scen), have, f"{lang} {scen}")

    def test_main_record_writes_parseable_fixtures_atomically(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = demofixtures.main_record(None, args(out=Path(tmp)), 1_000_000, guard=guard(FakeTempo()))
            self.assertEqual(rc, 0)
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()),
                             sorted(f"tempo-go-{s}.json" for s in demofixtures.SCENARIOS), "no .tmp left")
            for scen in demofixtures.SCENARIOS:
                path = Path(tmp) / f"tempo-go-{scen}.json"
                self.assertTrue(path.read_text().endswith("\n"))
                self.assertEqual(verify.parse_trace(json.loads(path.read_text())),
                                 verify.parse_trace(fixture("go", scen)))
            self.assertEqual(verify.TRANSPORT_BACKOFF, (1, 3), "transport retries restored after the record")

    def test_main_record_writes_nothing_on_a_gap(self):
        with tempfile.TemporaryDirectory() as tmp:
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = demofixtures.main_record(None, args(out=Path(tmp)), 10, guard=guard(FakeTempo(missing="unhandled")))
            self.assertEqual(rc, 1)
            self.assertIn("nothing written", err.getvalue())
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_main_record_turns_transport_retries_off(self):
        seen = []

        class Probe:
            def search(self, *a):
                seen.append(verify.TRANSPORT_BACKOFF)
                return []

        with contextlib.redirect_stderr(io.StringIO()):
            demofixtures.main_record(None, args(), 10_000, guard=Probe())
        self.assertEqual(seen, [()])

    def test_window_ends_at_the_settle_and_min_interval_is_finite(self):
        tempo = FakeTempo()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(demofixtures.main_record(None, args(dry_run=True), 10_000, guard=guard(tempo)), 0)
        self.assertEqual(tempo.reads, [])
        self.assertIn(f"search [{10_000 - verify.MIN_SETTLE - 3600}, {10_000 - verify.MIN_SETTLE}]", out.getvalue())
        self.assertIn("8 to 16 Tempo reads, 6s apart", out.getvalue())
        self.assertIn(f'resource.service.version="{VERSION}"', out.getvalue())
        with contextlib.redirect_stderr(io.StringIO()):
            for bad in (1.0, float("nan"), float("inf")):
                self.assertEqual(demofixtures.main_record(None, args(min_interval=bad), 10_000), 2, bad)

    def test_write_fixtures_leaves_old_files_on_a_failed_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = Path(tmp) / "tempo-go-ok.json"
            old.write_text("old\n")
            traces = {"ok": {"batches": []}, "db_error": {"bad": object()}}  # the second does not serialize
            with self.assertRaises(TypeError):
                demofixtures.write_fixtures(traces, "go", Path(tmp))
            self.assertEqual(old.read_text(), "old\n")
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), ["tempo-go-ok.json"])

    def test_default_guard_is_a_tempo_guard_at_the_budget(self):
        g = demofixtures.default_guard(verify.Backends("k8s01", "monitoring", "t", "l", "p"), args(min_interval=12.0))
        self.assertIsInstance(g, soakextras.TempoGuard)
        self.assertEqual(g.rate_per_min, 5.0)

    def test_verify_main_wires_the_record_mode(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = verify.main(["--since", "1h", "record", "--run", "r1", "--lang", "dotnet",
                              "--service-version", "abc1234", "--dry-run"])
        self.assertEqual(rc, 0)
        self.assertIn('resource.service.name="demo-dotnet-worker"', out.getvalue())


if __name__ == "__main__":
    unittest.main()
