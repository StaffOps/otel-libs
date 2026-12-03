"""Record ``fixtures/soak-extras-parity.json``: the three backend answers
``verify.py soak extras --only parity`` judges SR10 on (specs/soak-simulation
K8b-x, design K-D21 correction 2026-12-02).

Read-only. Over (``--t1``, ``--t2``] (the K8a judged window, where the workers
drive at their default interval), through the same ``soakextras.Sources`` /
``soakplatform.Reader`` path ``main_soak`` uses:

  series         one ``/api/v1/series`` read of ``soakextras.series_match()``
                 (the label sets, k8s01 only);
  tempo_metrics  the TraceQL metrics span read of ``soakextras.span_series``
                 (sub-windows of at most ``--tempo-metrics-chunk`` s, unioned,
                 each through ``soakextras.TempoGuard``: sequential, rate- and
                 memory-limited), labels only;
  traffic        ``soakextras.traffic_query()`` at t1 and at t2 (instant vectors:
                 labels and value).

The answers are compacted before they are written (``compact``), keeping
only what SR10 judges: a series keeps its label keys, with the values of
``__name__``, ``job`` and ``cluster`` and every other value replaced by "",
and the series of one (cluster, job, name) become one carrying the union of
their keys (the union ``soakextras.metric_sets`` takes); the traffic vectors keep, per (cluster, job,
name), one representative series (labels ``__name__``, ``job``, ``cluster``
and the value at t1 and t2) chosen so that ``soakextras.metric_traffic``
gives the same answer for any set of gauges: a series that grew when one did,
else one present at t2, else one present at t1 only. No trace is fetched, no
log is read; the text is secret-scanned before it is written
(``verify.scan_secret``). A failed span read writes nothing. The file is
written atomically (a temp file in the same directory, ``os.replace``).

    python3 -I testing/k8s/demo/record_parity_fixture.py --context k8s01 \\
        --t1 <epoch> --t2 <epoch> [--out testing/k8s/demo/fixtures/soak-extras-parity.json]
    python3 -I testing/k8s/demo/record_parity_fixture.py --compact <in.json> --out <out.json>   # offline
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent / "soak"))
import soakextras as sx  # noqa: E402
import soakplatform as sp  # noqa: E402
import verify  # noqa: E402

FIXTURE = HERE / "fixtures" / "soak-extras-parity.json"
KEPT_VALUES = ("__name__", "job", "cluster")
COMPACT_NOTE = ("label values other than __name__, job and cluster dropped (keys kept), the series of one "
                "(cluster, job, name) merged into one carrying the union of their label keys; traffic reduced "
                "to one representative series per (cluster, job, name)")


class RecordError(Exception):
    """A read that leaves the fixture unusable: nothing is written."""


def record(src, guard, t1: float, t2: float, chunk: float = sx.DEFAULT_TEMPO_METRICS_CHUNK,
           context: str = "k8s01", now: float | None = None) -> dict:
    """The fixture dict: one series read, the TraceQL metrics span read, the
    traffic query at t1 and t2."""
    if not t2 > t1:
        raise RecordError(f"--t2 {t2:g} is not after --t1 {t1:g}")
    series = [dict(s) for s in src.series(sx.series_match(), t1, t2) if s.get("cluster") == sp.CLUSTER]
    tser, note, chunks = sx.span_series(guard, t1, t2, chunk)
    if note:
        raise RecordError(note)
    q = sx.traffic_query()
    traffic = {when: [{"metric": dict(s.get("metric") or {}), "value": list(s.get("value") or [])}
                      for s in sp.cluster_only(src.prom(q, ts))]
               for when, ts in (("t1", t1), ("t2", t2))}
    return compact({"_note": (f"Recorded on {context} at {sp.iso(time.time() if now is None else now)} by "
                      f"record_parity_fixture.py over ({sp.iso(t1)}, {sp.iso(t2)}]: /api/v1/series label sets, "
                      f"TraceQL metrics span series in {len(chunks)} sub-window(s) (labels only), the traffic "
                      "query at t1 and t2."),
            "window": {"t1": t1, "t2": t2}, "series": series, "tempo_metrics": tser, "traffic": traffic})


def compact_series(series: list[dict]) -> list[dict]:
    """Values of ``KEPT_VALUES`` only (every other value ""), then one series per
    (cluster, job, name) carrying the union of the label keys of its series:
    ``soakextras.metric_sets`` takes that same union per role, language and
    name, so SR10 sees the same key sets. Sorted."""
    merged: dict[tuple, dict] = {}
    for s in series:
        blank = {k: (v if k in KEPT_VALUES else "") for k, v in s.items()}
        merged.setdefault(tuple(s.get(k, "") for k in KEPT_VALUES), {}).update(blank)
    return [merged[k] for k in sorted(merged)]


def compact_traffic(traffic: dict) -> dict:
    """Per (cluster, job, name) one series with the values at t1 and t2, such
    that ``metric_traffic`` answers the same for any gauge set: a counter grew
    when any of its series grew (v2 != v1, or v2 > 0 for a series new at t2),
    a gauge is present when any series is."""
    at = {w: {json.dumps(v.get("metric") or {}, sort_keys=True): v.get("value") for v in traffic.get(w) or []}
          for w in ("t1", "t2")}
    groups: dict[tuple, list[str]] = {}
    for key in sorted(set(at["t1"]) | set(at["t2"])):
        m = json.loads(key)
        groups.setdefault(tuple(m.get(k, "") for k in KEPT_VALUES), []).append(key)

    def grew(key: str) -> bool:
        v1, v2 = at["t1"].get(key), at["t2"].get(key)
        if v2 is None:
            return False
        return float(v2[1]) > 0 if v1 is None else float(v2[1]) != float(v1[1])
    out: dict[str, list] = {"t1": [], "t2": []}
    for (name, job, cluster), keys in sorted(groups.items()):
        rep_ = (next((k for k in keys if grew(k)), None) or next((k for k in keys if k in at["t2"]), None)
                or keys[0])
        labels = {"__name__": name, "job": job, "cluster": cluster}
        for w in ("t1", "t2"):
            if rep_ in at[w]:
                out[w].append({"metric": labels, "value": list(at[w][rep_])})
    return out


def compact(data: dict) -> dict:
    """The fixture with ``compact_series`` / ``compact_traffic`` applied and the note saying so."""
    note = data.get("_note") or ""
    if COMPACT_NOTE not in note:
        note = f"{note.rstrip()} Compacted: {COMPACT_NOTE}."
    return {"_note": note, "window": data["window"], "series": compact_series(data["series"]),
            "tempo_metrics": [{"labels": t.get("labels") or []} for t in data["tempo_metrics"]],
            "traffic": compact_traffic(data["traffic"])}


def dump(data: dict) -> str:
    """Sorted keys, one list item per line (small, still diffable)."""
    lines = ["{"]
    keys = sorted(data)
    for i, k in enumerate(keys):
        v, end = data[k], "," if i < len(keys) - 1 else ""
        if k == "traffic":
            lines.append(f' "{k}": {{')
            ws = sorted(v)
            for j, w in enumerate(ws):
                items = ",\n".join("   " + json.dumps(x, sort_keys=True, separators=(",", ":")) for x in v[w])
                lines.append(f'  "{w}": [\n{items}\n  ]' + ("," if j < len(ws) - 1 else ""))
            lines.append(" }" + end)
        elif isinstance(v, list):
            items = ",\n".join("  " + json.dumps(x, sort_keys=True, separators=(",", ":")) for x in v)
            lines.append(f' "{k}": [\n{items}\n ]{end}' if v else f' "{k}": []{end}')
        else:
            lines.append(f' "{k}": {json.dumps(v, sort_keys=True)}{end}')
    lines.append("}")
    return "\n".join(lines) + "\n"


def write_fixture(data: dict, out: Path) -> Path:
    """Secret-scanned, then atomic: a temp file in ``out``'s directory moved into place."""
    text = dump(data)
    if verify.scan_secret(text):
        raise RecordError("secret scan hit: not written")
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{out.name}.", dir=out.parent)
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
        os.replace(tmp, out)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return out


def parse(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--context", default=os.environ.get("KUBE_CONTEXT", "k8s01"))
    p.add_argument("--t1", type=float, help="window start (epoch s)")
    p.add_argument("--t2", type=float, help="window end (epoch s)")
    p.add_argument("--compact", type=Path, default=None,
                   help="offline: compact this recorded fixture into --out (no cluster read)")
    p.add_argument("--out", type=Path, default=FIXTURE, help=f"output (default {FIXTURE.relative_to(HERE.parent)})")
    p.add_argument("--tempo-rate", type=float, default=sx.DEFAULT_TEMPO_RATE,
                   help=f"Tempo reads per minute, sequential (default {sx.DEFAULT_TEMPO_RATE:g})")
    p.add_argument("--tempo-metrics-chunk", type=float, default=float(sx.DEFAULT_TEMPO_METRICS_CHUNK),
                   help=f"TraceQL metrics sub-window in seconds (default {sx.DEFAULT_TEMPO_METRICS_CHUNK})")
    args = p.parse_args(argv)
    if args.compact is None and (args.t1 is None or args.t2 is None):
        p.error("--t1 and --t2 are required (or --compact <in> --out <out>)")
    if args.compact is None and not args.t2 > args.t1:
        # K11 review LOW-7 (2026-12-03): an empty or reversed window is refused before any read.
        p.error(f"--t2 {args.t2:g} is not after --t1 {args.t1:g}")
    return args


def default_sources(context: str):
    """``soakextras.Sources`` over the cluster reader, the backends as ``verify.main`` builds them."""
    b = verify.Backends(context=context, namespace=os.environ.get("BACKENDS_NAMESPACE", "monitoring"),
                        tempo=os.environ.get("TEMPO", "tempo:3200"), loki=os.environ.get("LOKI", "loki:3100"),
                        prometheus=os.environ.get("PROMETHEUS", "kps-prometheus:9090"))
    return sx.Sources(sp.Reader(b, context))


def main(argv: list[str] | None = None, src=None, guard=None) -> int:
    args = parse(argv)
    if args.compact is not None:
        try:
            data = compact(json.loads(Path(args.compact).read_text()))
            out = write_fixture(data, args.out)
        except (RecordError, OSError, ValueError, KeyError) as exc:
            print(f"record_parity_fixture --compact: {exc!r}; nothing written", file=sys.stderr)
            return 1
        print(f"wrote {out}: {len(data['series'])} series, traffic "
              f"{len(data['traffic']['t1'])}/{len(data['traffic']['t2'])} (compacted, no cluster read)")
        return 0
    try:
        src = src or default_sources(args.context)
        guard = guard or sx.TempoGuard(src, args.tempo_rate)
        data = record(src, guard, args.t1, args.t2, args.tempo_metrics_chunk, args.context)
        out = write_fixture(data, args.out)
    except (RecordError, sx.InputError, verify.QueryError, OSError) as exc:
        print(f"record_parity_fixture: {exc}; nothing written", file=sys.stderr)
        return 1
    print(f"wrote {out}: {len(data['series'])} series, {len(data['tempo_metrics'])} span series, "
          f"traffic {len(data['traffic']['t1'])}/{len(data['traffic']['t2'])}; {guard.stats()['reads']} Tempo read(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
