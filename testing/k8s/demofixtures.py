"""``verify.py record``: re-record the demo Tempo fixtures from the cluster
(specs/demo-environment task DE20).

Read-only. For one language and run, per scenario (ok, business_error,
db_error, unhandled): one TraceQL search for worker traces whose
``demo.drive`` carries ``demo.scenario`` = the scenario, then the trace among
the hits with the latest start (the search returns at most 5) from
``/api/traces/<id>``, written as ``tempo-<lang>-<scenario>.json`` (Tempo's
answer, every string longer than 240 characters cut to 240, as the fixtures
recorded on 2026-11-18; run tokens kept as recorded). The window ends
``verify.MIN_SETTLE`` (120 s) before now, so a trace is complete. Tempo is
read through ``soakextras.TempoGuard``: strictly sequential, at most 10 reads
per minute (``--min-interval`` 6 s), tempo-0's working set read before every
batch and a stop at 3 GiB; transport retries are off for the record, so every
attempt is one guarded read. A trace must hold its scenario's full demo span
set (``REQUIRED_SPANS``). Nothing is written unless all four traces pass; then
all four are serialized first, written as ``*.tmp`` in the output directory and
moved into place with ``os.replace``. ``--dry-run`` prints the queries and
reads nothing.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from pathlib import Path

import verify

SCENARIOS = ("ok", "business_error", "db_error", "unhandled")
MAX_STRING = 240
MIN_INTERVAL_S = 6.0  # 10 Tempo reads per minute at most
FIXTURES = Path(__file__).resolve().parent / "demo" / "fixtures"


class RecordError(Exception):
    """A search or trace read that leaves a scenario without a usable trace."""


def required_spans(lang: str, scen: str) -> set[tuple[str, str]]:
    """(service, span name) every recorded trace of the scenario must hold: the
    worker's drive and the api's accept; the backend's PlaceOrder and process
    unless the api fails first (unhandled); the queue PRODUCER and CONSUMER
    spans for ok (DE-D6: the CONSUMER is in the producer's trace)."""
    worker, api, backend = (verify.svc(lang, a) for a in ("worker", "api", "backend"))
    out = {(worker, "demo.drive"), (api, "demo.order.accept")}
    if scen != "unhandled":
        out |= {(backend, "demo.v1.OrderService/PlaceOrder"), (backend, "demo.order.process")}
    if scen == "ok":
        out |= {(api, f"send demo:{lang}:orders"), (worker, f"process demo:{lang}:orders")}
    return out


def cut_strings(value, limit: int = MAX_STRING):
    """``value`` with every string longer than ``limit`` cut to ``limit`` (dicts and lists walked)."""
    if isinstance(value, str):
        return value[:limit]
    if isinstance(value, list):
        return [cut_strings(v, limit) for v in value]
    if isinstance(value, dict):
        return {k: cut_strings(v, limit) for k, v in value.items()}
    return value


def scenario_query(lang: str, run: str, scen: str) -> str:
    """The TraceQL search of one scenario's worker traces (check d's form, every scenario)."""
    return (f"{{resource.service.name={verify._quote(verify.svc(lang, 'worker'))} && "
            f"resource.otel_libs.run={verify._quote(run)} && span.demo.scenario={verify._quote(scen)}}}")


def _start_ns(item: dict) -> int:
    try:
        return int(item.get("startTimeUnixNano") or 0)
    except (TypeError, ValueError):
        return 0


def record(guard, lang: str, run: str, start: int, end: int) -> dict[str, dict]:
    """The four scenario traces (cut), every Tempo read through ``guard``
    (``search``/``trace``, TempoGuard's API); RecordError on a gap or a stop."""
    import soakextras

    out: dict[str, dict] = {}
    try:
        for scen in SCENARIOS:
            found = guard.search(scenario_query(lang, run, scen), start, end, 5)
            if not found:
                raise RecordError(f"{lang} {scen}: no trace of run {run} in [{start}, {end}]")
            latest = max(found, key=_start_ns)
            trace_id = latest.get("traceID", "")
            data = guard.trace(trace_id)
            if data is None:
                raise RecordError(f"{lang} {scen}: trace {trace_id} not found")
            spans = verify.parse_trace(data)
            if not any(s.name == "demo.drive" and s.attrs.get("demo.scenario") == scen for s in spans):
                raise RecordError(f"{lang} {scen}: trace {trace_id} has no demo.drive of that scenario")
            missing = required_spans(lang, scen) - {(s.service, s.name) for s in spans}
            if missing:
                raise RecordError(f"{lang} {scen}: trace {trace_id} lacks {sorted(missing)}")
            out[scen] = cut_strings(data)
    except (soakextras.TempoStopped, soakextras.TempoError) as exc:
        raise RecordError(f"{lang}: Tempo read stopped or failed: {exc}") from None
    return out


def write_fixtures(traces: dict[str, dict], lang: str, out_dir: Path) -> list[Path]:
    """Serializes all four first, writes each as ``<name>.tmp`` in ``out_dir``,
    then moves each into place (``os.replace``); a failure before the moves
    leaves the fixtures as they were."""
    texts = {out_dir / f"tempo-{lang}-{scen}.json": json.dumps(data) + "\n" for scen, data in traces.items()}
    tmps = []
    try:
        for path, text in texts.items():
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(text, encoding="utf-8")
            tmps.append((tmp, path))
    except OSError:
        for tmp, _ in tmps:
            tmp.unlink(missing_ok=True)
        raise
    for tmp, path in tmps:
        os.replace(tmp, path)
    return [path for _, path in tmps]


def add_parser(sub) -> None:
    """The ``record`` sub-command of verify.py."""
    p = sub.add_parser("record", help="DE20: re-record the demo Tempo fixtures of one language (read-only)")
    p.add_argument("--run", required=True, help="the demo run id (resource attribute otel_libs.run)")
    p.add_argument("--lang", required=True, choices=verify.LANGS, help="the language to record")
    p.add_argument("--out", type=Path, default=FIXTURES, help="output directory (default testing/k8s/demo/fixtures)")
    p.add_argument("--min-interval", type=float, default=MIN_INTERVAL_S,
                   help=f"seconds between two Tempo reads, at least {MIN_INTERVAL_S:g} (10 per minute)")
    p.add_argument("--dry-run", action="store_true", help="print the queries; no read, nothing written")


def default_guard(b, args: argparse.Namespace):
    """soakextras.TempoGuard over the cluster reader (memory stop 3 GiB, the
    soak's rule), at 60 / --min-interval reads per minute."""
    import soakcount
    import soakextras

    return soakextras.TempoGuard(soakextras.Sources(soakcount.sp.Reader(b, args.context)),
                                 60.0 / args.min_interval)


def main_record(b, args: argparse.Namespace, now: int, guard=None) -> int:
    if not math.isfinite(args.min_interval) or args.min_interval < MIN_INTERVAL_S:
        print(f"verify record: --min-interval must be a finite number of at least {MIN_INTERVAL_S:g}s "
              "(Tempo read budget)", file=sys.stderr)
        return 2
    end = now - verify.MIN_SETTLE
    start = end - args.since
    if args.dry_run:
        for scen in SCENARIOS:
            print(f"search [{start}, {end}] {scenario_query(args.lang, args.run, scen)}")
        print(f"verify record --dry-run: {2 * len(SCENARIOS)} Tempo reads, {args.min_interval:g}s apart, "
              "through TempoGuard")
        return 0
    saved = verify.TRANSPORT_BACKOFF
    verify.TRANSPORT_BACKOFF = ()  # one attempt per guarded read: every attempt counts against the budget
    try:
        traces = record(guard or default_guard(b, args), args.lang, args.run, start, end)
    except (RecordError, verify.QueryError) as exc:
        print(f"verify record: {exc}; nothing written", file=sys.stderr)
        return 1
    finally:
        verify.TRANSPORT_BACKOFF = saved
    for path in write_fixtures(traces, args.lang, args.out):
        print(f"wrote {path}")
    return 0
