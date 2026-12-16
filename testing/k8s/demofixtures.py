"""``verify.py record``: re-record the demo Tempo fixtures from the cluster
(specs/demo-environment task DE20).

Read-only. For one language and run, per scenario (ok, business_error,
db_error, unhandled): one TraceQL search for worker traces whose
``demo.drive`` carries ``demo.scenario`` = the scenario and whose resource
carries ``service.version`` = the demo image tag (``--service-version``,
default ``demo/demo-tag.sh``; added 2026-12-02, DE25: a 6 h look-back returned
traces of the previous images), then, newest start first among the hits (at
most ``SEARCH_LIMIT``), the first of at most ``MAX_CANDIDATES`` traces from
``/api/traces/<id>`` whose every resource batch carries that version, written as ``tempo-<lang>-<scenario>.json`` (Tempo's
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
import subprocess
import sys
from pathlib import Path

import verify

SCENARIOS = ("ok", "business_error", "db_error", "unhandled")
MAX_STRING = 240
MIN_INTERVAL_S = 6.0  # 10 Tempo reads per minute at most
FIXTURES = Path(__file__).resolve().parent / "demo" / "fixtures"
DEMO_TAG = Path(__file__).resolve().parent / "demo" / "demo-tag.sh"
SEARCH_LIMIT = 20  # hits per scenario search
MAX_CANDIDATES = 3  # trace reads per scenario at most (Tempo budget)


class RecordError(Exception):
    """A search or trace read that leaves a scenario without a usable trace."""


def required_spans(lang: str, scen: str) -> set[tuple[str, str]]:
    """(service, span name) every recorded trace of the scenario must hold: the
    worker's drive and the api's accept; the backend's PlaceOrder and process
    unless the api fails first (unhandled); the queue PRODUCER and CONSUMER
    spans for ok (DE-D6: the CONSUMER is in the producer's trace), and since MX20
    the demo leg's ok spans: the Kafka send and process, the outbox relay, the
    RabbitMQ publish and process (messaging MQ-D25 items 3-5) and the MongoDB
    update and find (MG-D10)."""
    worker, api, backend = (verify.svc(lang, a) for a in ("worker", "api", "backend"))
    out = {(worker, "demo.drive"), (api, "demo.order.accept")}
    if scen != "unhandled":
        out |= {(backend, "demo.v1.OrderService/PlaceOrder"), (backend, "demo.order.process")}
    if scen == "ok":
        kafka, rabbit = verify.mq_destination(lang, "kafka"), verify.mq_destination(lang, "rabbitmq")
        out |= {(api, f"send demo:{lang}:orders"), (worker, f"process demo:{lang}:orders"),
                (api, f"send {kafka}"), (worker, f"process {kafka}"), (api, verify.OUTBOX_RELAY),
                (api, f"publish {rabbit}"), (worker, f"process {rabbit}"),
                (backend, "update orders"), (backend, "find orders")}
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


def scenario_query(lang: str, run: str, scen: str, service_version: str | None = None) -> str:
    """The TraceQL search of one scenario's worker traces (check d's form, every
    scenario), narrowed to the worker's ``service.version`` when given."""
    version = f" && resource.service.version={verify._quote(service_version)}" if service_version else ""
    return (f"{{resource.service.name={verify._quote(verify.svc(lang, 'worker'))} && "
            f"resource.otel_libs.run={verify._quote(run)}{version} && span.demo.scenario={verify._quote(scen)}}}")


def trace_versions(data: dict) -> list[str | None]:
    """``service.version`` of every resource batch of a Tempo answer (None when absent)."""
    out = []
    for batch in data.get("batches") or data.get("resourceSpans") or []:
        out.append(verify._attrs((batch.get("resource") or {}).get("attributes")).get("service.version"))
    return out


def default_service_version(script: Path = DEMO_TAG) -> str:
    """The demo image tag ``demo/demo-tag.sh`` prints; RecordError when it fails."""
    try:
        proc = subprocess.run(["bash", str(script)], capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RecordError(f"demo-tag.sh: {exc}") from None
    tag = proc.stdout.strip()
    if proc.returncode != 0 or not tag:
        raise RecordError(f"demo-tag.sh: {proc.stderr.strip() or 'no tag'}; pass --service-version")
    return tag


def _start_ns(item: dict) -> int:
    try:
        return int(item.get("startTimeUnixNano") or 0)
    except (TypeError, ValueError):
        return 0


def record(guard, lang: str, run: str, start: int, end: int,
           service_version: str | None = None) -> dict[str, dict]:
    """The four scenario traces (cut), every Tempo read through ``guard``
    (``search``/``trace``, TempoGuard's API); RecordError on a gap or a stop.
    With ``service_version``, a hit whose resource batches do not all carry it
    is skipped for the next newest (at most ``MAX_CANDIDATES`` trace reads)."""
    import soakextras

    out: dict[str, dict] = {}
    try:
        for scen in SCENARIOS:
            found = guard.search(scenario_query(lang, run, scen, service_version), start, end, SEARCH_LIMIT)
            if not found:
                raise RecordError(f"{lang} {scen}: no trace of run {run} in [{start}, {end}]")
            data = trace_id = None
            skipped = []
            for hit in sorted(found, key=_start_ns, reverse=True)[:MAX_CANDIDATES]:
                trace_id = hit.get("traceID", "")
                data = guard.trace(trace_id)
                if data is None:
                    raise RecordError(f"{lang} {scen}: trace {trace_id} not found")
                versions = trace_versions(data)
                if service_version is None or (versions and all(v == service_version for v in versions)):
                    break
                skipped.append(f"{trace_id} {sorted(set(map(str, versions)))}")
                data = None
            if data is None:
                raise RecordError(f"{lang} {scen}: no trace with service.version {service_version} in every "
                                  f"resource among the {len(skipped)} newest hits ({'; '.join(skipped)})")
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
    p.add_argument("--service-version", default=None,
                   help="service.version every resource of a recorded trace must carry "
                        "(default: the tag testing/k8s/demo/demo-tag.sh prints)")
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
    try:
        version = getattr(args, "service_version", None) or default_service_version()
    except RecordError as exc:
        print(f"verify record: {exc}", file=sys.stderr)
        return 2
    if args.dry_run:
        for scen in SCENARIOS:
            print(f"search [{start}, {end}] {scenario_query(args.lang, args.run, scen, version)}")
        print(f"verify record --dry-run: {2 * len(SCENARIOS)} to {len(SCENARIOS) * (1 + MAX_CANDIDATES)} "
              f"Tempo reads, {args.min_interval:g}s apart, through TempoGuard")
        return 0
    saved = verify.TRANSPORT_BACKOFF
    verify.TRANSPORT_BACKOFF = ()  # one attempt per guarded read: every attempt counts against the budget
    try:
        traces = record(guard or default_guard(b, args), args.lang, args.run, start, end, version)
    except (RecordError, verify.QueryError) as exc:
        print(f"verify record: {exc}; nothing written", file=sys.stderr)
        return 1
    finally:
        verify.TRANSPORT_BACKOFF = saved
    for path in write_fixtures(traces, args.lang, args.out):
        print(f"wrote {path}")
    return 0
