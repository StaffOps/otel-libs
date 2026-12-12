"""``verify.py mysql``: the MySQL probe checks of specs/semconv-v1.45 SM11
(design SV-D9, requirement SV9).

Read-only. The probe Jobs of ``testing/k8s/mysql/probe.sh`` run five statements
each (``create``, ``insert``, ``select``, ``duplicate`` = 1062, ``syntax`` = a
parameterized 1064) under one root span ``mysql.probe``, one step span
``mysql.probe.step`` (attribute ``probe.step``) per statement; the service is
``mysql-probe-<variant>`` and the resource carries ``otel_libs.run=<run>``. Per
variant and cell, against ``testing/k8s/mysql/expected.json`` (the DE-D11 format):

  span       every DB CLIENT span of a step: ``db.system.name=mysql``,
             ``db.namespace=probe``, ``server.address=probe-mysql``,
             ``server.port=3307`` as an OTLP int (the probe's non-default Service port), the
             name equal to ``db.query.summary`` when that is set and starting
             with the statement's operation, the scope ``StaffOps.OtelHelper.Sql``
             (.NET: ``MySqlConnector``, design SV-D11 Q9 table)
  per_call   exactly one DB CLIENT span per step and none outside the steps (Go:
             no span for the skipped ErrSkip attempt; Python: no driver span
             under SQLAlchemy and none for the pre-ping; no connect span)
  failure    the 1062 and 1064 spans: ERROR, empty description, ``error.type`` and
             ``db.response.status_code`` = the number, at most one ``exception``
             event carrying ``exception.type`` only; no ERROR DB span on the
             three successful steps
  record     exactly one Loki record at severity ERROR or above at each failing
             span (trace id and span id, ADR-014)
  histogram  ``db_client_operation_duration_seconds`` of the probe's instance with
             ``db_system_name="mysql"``: one point per statement (3 without
             ``error_type``, one ``error_type="1062"``, one ``"1064"``, each
             failure's ``db_response_status_code`` equal to it), no
             ``db_operation_name``, scope ``StaffOps.OtelHelper.Sql``
  exemplar   every exemplar of that histogram resolves to a DB CLIENT span of
             the probe's service (Node.js: ``n/a``, no SDK exemplars)
  edge       a service-graph edge ``client=mysql-probe-<variant>`` with
             ``connection_type="database"`` and requests in the window

The histogram, exemplar and edge cells of a variant use a window that ends at least
``FLUSH_AND_SCRAPE`` (150 s) after its newest root span started; when ``now`` is not that far yet
they are BLOCKED (verified too early). Tempo is read through ``soakextras.TempoGuard``: strictly sequential, at most
10 reads per minute, tempo-0's memory checked; transport retries are off, so
every attempt is one guarded read (as ``verify.py record``). The window is
``[now - settle - window, now - settle]`` (``--window 30m``, ``--settle 2m``:
the service-graph connector flushes every 60 s).
"""

from __future__ import annotations

import argparse
import math
import sys
from dataclasses import dataclass, field
from pathlib import Path

import verify
from verify import OBS_ERROR, OBS_FAIL, OBS_NODATA, OBS_PASS, Obs, Span

HERE = Path(__file__).resolve().parent
# Run as a script, verify.py's Backends raise __main__.QueryError, a class other than
# this module's verify.QueryError (soakcount.py kshut-20261126); main_mysql adds it.
QUERY_ERRORS: tuple[type[Exception], ...] = (verify.QueryError,)
EXPECTED = HERE / "mysql" / "expected.json"

# variant -> language (the image and the scope rules follow the language).
VARIANTS = {
    "go": "go",
    "python-pymysql": "python",
    "python-mysqlclient": "python",
    "python-sqlalchemy": "python",
    "node": "node",
    "dotnet-mc26": "dotnet",
    "dotnet-mc30": "dotnet",
}
CELLS = ("span", "per_call", "failure", "record", "histogram", "exemplar", "edge")
ROOT_SPAN = "mysql.probe"
STEP_SPAN = "mysql.probe.step"
STEP_KEY = "probe.step"
STEPS = ("create", "insert", "select", "duplicate", "syntax")
FAILING = {"duplicate": "1062", "syntax": "1064"}
# The operation each step's span name starts with (the query summary's first word).
LEADS = {"create": "CREATE", "insert": "INSERT", "select": "SELECT", "duplicate": "INSERT", "syntax": "SELECT"}
HELPER_SCOPE = "StaffOps.OtelHelper.Sql"
# Span scopes (SV-D11 scope-name table; .NET keeps the driver's own ActivitySource, Q9).
SPAN_SCOPE = {"go": HELPER_SCOPE, "python": HELPER_SCOPE, "node": HELPER_SCOPE, "dotnet": "MySqlConnector"}
SERVER_ADDRESS = "probe-mysql"
SERVER_PORT = "3307"
DB_NAMESPACE = "probe"
METRIC = "db_client_operation_duration_seconds"
SEARCH_LIMIT = 5
MAX_EXEMPLAR_TRACES = 5
MAX_PROBLEMS = 6
WINDOW_DEFAULT = "30m"
SETTLE_DEFAULT = "2m"
MIN_INTERVAL_S = 6.0  # 10 Tempo reads per minute at most
# Seconds after a probe's root span before its metrics and service-graph edge are queryable:
# the connector's 60 s flush, a 30 s scrape and margin (owner ruling 2026-12-10, after sm11a).
FLUSH_AND_SCRAPE = 150


def svc(variant: str) -> str:
    return f"mysql-probe-{variant}"


def root_query(variant: str, run: str) -> str:
    q = verify._quote
    return (f"{{resource.service.name={q(svc(variant))} && resource.otel_libs.run={q(run)} "
            f"&& name={q(ROOT_SPAN)}}}")


def load_expected(path: Path = EXPECTED) -> dict[str, dict[str, dict[str, str]]]:
    return verify.load_expected(path, CELLS, tuple(VARIANTS))


def _cap(problems: list[str]) -> list[str]:
    if len(problems) <= MAX_PROBLEMS:
        return problems
    return problems[:MAX_PROBLEMS] + [f"... {len(problems) - MAX_PROBLEMS} more"]


def _result(detail: str, problems: list[str]) -> Obs:
    return verify._result(detail, _cap(problems))


# ── the probe trace ──

@dataclass
class Layout:
    """The probe trace of one variant, split by step."""

    variant: str
    root: Span | None = None
    steps: dict[str, Span] = field(default_factory=dict)
    db: dict[str, list[Span]] = field(default_factory=dict)
    outside: list[Span] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    # span id -> attribute key -> OTLP value type ("intValue", "stringValue", ...): verify.Span
    # flattens every value to text, so a string server.port would compare equal to an int one.
    types: dict[str, dict[str, str]] = field(default_factory=dict)

    def failing_spans(self) -> list[tuple[str, Span]]:
        """(step, span) of the ERROR DB spans of the 1062 and 1064 steps."""
        return [(step, s) for step in FAILING for s in self.db.get(step, []) if s.status == "error"]


def value_types(data: dict) -> dict[str, dict[str, str]]:
    """{span id: {attribute key: OTLP value type}} of a Tempo /api/traces answer."""
    out: dict[str, dict[str, str]] = {}
    for batch in data.get("batches") or data.get("resourceSpans") or []:
        for group in batch.get("scopeSpans") or batch.get("instrumentationLibrarySpans") or []:
            for s in group.get("spans") or []:
                out[verify.norm_span(s.get("spanId", ""))] = {
                    kv["key"]: next(iter(kv.get("value") or {"": None}), "")
                    for kv in s.get("attributes") or [] if "key" in kv}
    return out


def layout(variant: str, spans: list[Span], types: dict[str, dict[str, str]] | None = None) -> Layout:
    """The root, the step spans and the DB CLIENT spans of the variant's service in ``spans``;
    ``types`` (``value_types``) lets check_span check the OTLP type of ``server.port``."""
    service = svc(variant)
    out = Layout(variant, types=types or {})
    mine = [s for s in spans if s.service == service]
    roots = [s for s in mine if s.name == ROOT_SPAN]
    if len(roots) != 1:
        out.problems.append(f"{len(roots)} root spans {ROOT_SPAN!r} (want 1)")
    out.root = roots[0] if roots else None
    for s in mine:
        if s.name != STEP_SPAN:
            continue
        step = s.attrs.get(STEP_KEY, "")
        if step not in STEPS:
            out.problems.append(f"step span with {STEP_KEY}={step!r}")
        elif step in out.steps:
            out.problems.append(f"two step spans {step!r}")
        else:
            out.steps[step] = s
    missing = [step for step in STEPS if step not in out.steps]
    if missing:
        out.problems.append(f"step spans missing: {missing}")
    by_id = {s.span_id: s for s in spans}
    for s in mine:
        if not s.is_db_client():
            continue
        owner = next((step for step, st in out.steps.items() if verify.descends(s, st, by_id)), None)
        if owner is None:
            out.outside.append(s)
        else:
            out.db.setdefault(owner, []).append(s)
    return out


def check_span(lay: Layout) -> Obs:
    lang = VARIANTS[lay.variant]
    spans = [(step, s) for step in STEPS for s in lay.db.get(step, [])]
    if not spans:
        return Obs(OBS_NODATA, "no DB CLIENT span under a step span", problems=list(lay.problems))
    problems = list(lay.problems)
    want = {"db.system.name": "mysql", "db.namespace": DB_NAMESPACE,
            "server.address": SERVER_ADDRESS, "server.port": SERVER_PORT}
    for step, s in spans:
        for key, value in want.items():
            if s.attrs.get(key) != value:
                problems.append(f"{step}: {key}={s.attrs.get(key)!r} (want {value!r})")
        port_type = lay.types.get(s.span_id, {}).get("server.port")
        if port_type is not None and port_type != "intValue":
            problems.append(f"{step}: server.port is {port_type} (want intValue; semconv int)")
        if s.scope != SPAN_SCOPE[lang]:
            problems.append(f"{step}: scope {s.scope!r} (want {SPAN_SCOPE[lang]!r})")
        summary = s.attrs.get("db.query.summary")
        if summary is not None and s.name != summary:
            problems.append(f"{step}: name {s.name!r} != db.query.summary {summary!r}")
        if not s.name.upper().startswith(LEADS[step]):
            problems.append(f"{step}: name {s.name!r} does not start with {LEADS[step]}")
    names = ", ".join(f"{step}={s.name!r}" for step, s in spans)
    return _result(f"{len(spans)} DB CLIENT spans ({names}); scope {sorted({s.scope for _, s in spans})}", problems)


def check_per_call(lay: Layout) -> Obs:
    if not lay.steps:
        return Obs(OBS_NODATA, "no step spans", problems=list(lay.problems))
    problems = list(lay.problems)
    counts = {step: len(lay.db.get(step, [])) for step in STEPS}
    for step, n in counts.items():
        if n != 1:
            names = [s.name for s in lay.db.get(step, [])]
            problems.append(f"{step}: {n} DB CLIENT spans {names} (want 1)")
    if lay.outside:
        problems.append(f"{len(lay.outside)} DB CLIENT spans outside the steps: "
                        f"{sorted({s.name for s in lay.outside})}")
    shown = " ".join(f"{step}={n}" for step, n in counts.items())
    return _result(f"DB CLIENT spans per step {shown}; outside {len(lay.outside)}", problems)


def check_failure(lay: Layout) -> Obs:
    if not lay.db:
        return Obs(OBS_NODATA, "no DB CLIENT span under a step span", problems=list(lay.problems))
    problems = []
    for step, code in FAILING.items():
        errs = [s for s in lay.db.get(step, []) if s.status == "error"]
        if len(errs) != 1:
            problems.append(f"{step}: {len(errs)} ERROR DB spans (want 1, code {code})")
        for s in errs:
            if s.message:
                problems.append(f"{step}: status description present (contract A25: empty)")
            for key in ("error.type", "db.response.status_code"):
                if s.attrs.get(key) != code:
                    problems.append(f"{step}: {key}={s.attrs.get(key)!r} (want {code!r})")
            excs = [a for n, a in s.events if n == "exception"]
            if len(excs) > 1 or any(set(a) != {"exception.type"} for a in excs):
                problems.append(f"{step}: exception events {[sorted(a) for a in excs]} "
                                "(want at most one, exception.type only; ADR-014)")
            if s.detail_keys():
                problems.append(f"{step}: exception detail on the span {s.detail_keys()}")
    for step in STEPS:
        if step not in FAILING and any(s.status == "error" for s in lay.db.get(step, [])):
            problems.append(f"{step}: an ERROR DB span on a successful statement")
    shown = "; ".join(f"{step} {[(s.attrs.get('error.type'), s.attrs.get('db.response.status_code')) for s in lay.db.get(step, []) if s.status == 'error']}"
                      for step in FAILING)
    return _result(f"failures {shown}", problems)


# ── backends ──

@dataclass
class Window:
    run: str
    start: int
    end: int
    now: int

    @property
    def seconds(self) -> int:
        return self.end - self.start


def check_record(b, win: Window, lay: Layout) -> Obs:
    failing = lay.failing_spans()
    if not failing:
        return Obs(OBS_NODATA, "no ERROR DB span to correlate")
    problems = []
    found = []
    for step, s in failing:
        q = (f'{{service_name={verify._quote(svc(lay.variant))}, service_instance_id!=""}}'
             f" | trace_id={verify._quote(verify.norm_trace(s.trace_id))}"
             f" | span_id={verify._quote(verify.norm_span(s.span_id))}")
        try:
            lines = b.loki_lines(q, win.start - 300, win.now, limit=50)
        except QUERY_ERRORS as exc:
            return Obs(OBS_ERROR, f"query error: {exc}")
        errors = [labels for labels, _ in lines if verify.severity_number(labels) >= 17]
        found.append(f"{step}={len(errors)}")
        if len(errors) != 1:
            problems.append(f"{step}: {len(errors)} ERROR records at the failing span (want 1, ADR-014)")
    return _result(f"ERROR records at the failing spans {' '.join(found)}", problems)


def instances(b, win: Window, variant: str) -> set[tuple[str, str]]:
    """(job, instance) of the variant's target_info series for the run (instance set only)."""
    q = (f"last_over_time(target_info{{otel_libs_run={verify._quote(win.run)},"
         f"service_name={verify._quote(svc(variant))}}}[{win.seconds}s])")
    out = set()
    for series in b.prom_query(q, win.end):
        m = series.get("metric") or {}
        if m.get("instance"):
            out.add((m.get("job", ""), m["instance"]))
    return out


def check_histogram(b, win: Window, variant: str, pairs: set[tuple[str, str]]) -> Obs:
    if not pairs:
        return Obs(OBS_NODATA, f"no target_info instance of {svc(variant)} for run {win.run}")
    matchers = verify._instance_matcher(pairs)
    try:
        vec = b.prom_query(f'max_over_time({METRIC}_count{{{matchers},db_system_name="mysql"}}'
                           f"[{win.seconds}s])", win.end)
    except QUERY_ERRORS as exc:
        return Obs(OBS_ERROR, f"query error: {exc}")
    if not vec:
        return Obs(OBS_NODATA, f"no {METRIC}_count series of {svc(variant)} for run {win.run}")
    problems = []
    if len(pairs) > 1:
        problems.append(f"{len(pairs)} instances for the run (rerun with the same run id?)")
    totals: dict[str, float] = {}
    for series in vec:
        m = series.get("metric") or {}
        value = float(series["value"][1])
        scope = m.get("otel_scope_name")
        if scope is not None and scope != HELPER_SCOPE:
            problems.append(f"series under scope {scope!r} (want {HELPER_SCOPE!r})")
            continue
        if "db_operation_name" in m:
            problems.append(f"db_operation_name={m['db_operation_name']!r} on a point (R1: none)")
        err = m.get("error_type", "")
        if err and m.get("db_response_status_code") != err:
            problems.append(f"error_type={err!r} with db_response_status_code={m.get('db_response_status_code')!r}")
        totals[err] = totals.get(err, 0.0) + value
    want = {"": 3.0, "1062": 1.0, "1064": 1.0}
    for err, n in want.items():
        if not math.isclose(totals.get(err, 0.0), n):
            label = f'error_type="{err}"' if err else "without error_type"
            problems.append(f"{label}: {totals.get(err, 0.0):g} points (want {n:g})")
    extra = sorted(set(totals) - set(want))
    if extra:
        problems.append(f"unexpected error_type values {extra}")
    shown = " ".join(f"{k or 'ok'}={v:g}" for k, v in sorted(totals.items()))
    return _result(f"points {shown} (one per statement)", problems)


def check_exemplar(b, win: Window, variant: str, pairs: set[tuple[str, str]], cache: verify.TraceCache,
                   exemplar_storage: bool | None, flags_error: str) -> Obs:
    if flags_error:
        return Obs(verify.OBS_BLOCKED, f"Prometheus flags unreadable: {flags_error}")
    if exemplar_storage is False:
        return Obs(verify.OBS_BLOCKED, "exemplar-storage absent from the Prometheus flags")
    if not pairs:
        return Obs(OBS_NODATA, f"no target_info instance of {svc(variant)} for run {win.run}", series=False)
    matchers = verify._instance_matcher(pairs) + ',db_system_name="mysql"'
    try:
        data = b.prom_exemplars(f"{METRIC}_bucket{{{matchers}}}", win.start, win.end)
    except QUERY_ERRORS as exc:
        return Obs(OBS_ERROR, f"query error: {exc}")
    insts = {i for _, i in pairs}
    by_trace: dict[str, set[str]] = {}
    count = 0
    problems = []
    for series in data:
        if (series.get("seriesLabels") or {}).get("instance") not in insts:
            continue
        for ex in series.get("exemplars") or []:
            labels = ex.get("labels") or {}
            raw = labels.get("trace_id", "") or labels.get("traceID", "")
            if not raw:
                continue
            count += 1
            tid = verify.norm_trace(raw)
            sid = verify.norm_span(labels.get("span_id", "") or labels.get("spanID", ""))
            if not tid or not sid:
                problems.append("an exemplar without a valid trace_id and span_id")
                continue
            by_trace.setdefault(tid, set()).add(sid)
    if count == 0:
        try:
            exists = bool(b.prom_series(f"{METRIC}_bucket{{{matchers}}}", win.start, win.end))
        except QUERY_ERRORS as exc:
            return Obs(OBS_ERROR, f"query error: {exc}")
        return Obs(OBS_NODATA, f"0 exemplars on {METRIC} of {svc(variant)} "
                               f"(series {'present' if exists else 'absent'})", series=exists)
    tried = sorted(by_trace)[:MAX_EXEMPLAR_TRACES]
    pairs_to_check = [(t, s) for t in tried for s in sorted(by_trace[t])]
    try:
        _, misses, retried = cache.resolve(pairs_to_check)
    except (*QUERY_ERRORS, TempoReadError) as exc:
        return Obs(OBS_ERROR, f"Tempo read error: {exc}")
    missed = set(misses)
    not_db = 0
    for t, s in pairs_to_check:
        if (t, s) in missed:
            continue
        span = next((x for x in cache.get(t) or [] if x.span_id == verify.norm_span(s)), None)
        if span is None or not span.is_db_client() or span.service != svc(variant):
            not_db += 1
    if not_db:
        problems.append(f"{not_db} resolved exemplar spans are not a DB CLIENT span of {svc(variant)}")
    if misses:
        problems.append(f"{len(misses)} (trace, span) pairs do not resolve after one retry")
    obs = _result(f"{count} exemplars; {len(tried)} traces tried, "
                  f"{len(pairs_to_check) - len(misses)}/{len(pairs_to_check)} resolve, retried {retried}", problems)
    obs.series = True
    return obs


def check_edge(b, win: Window, variant: str) -> Obs:
    q = f"traces_service_graph_request_total{{client={verify._quote(svc(variant))}}}"
    try:
        matrix = b.prom_query_range(q, win.start, win.end, verify.STEP)
    except QUERY_ERRORS as exc:
        return Obs(OBS_ERROR, f"query error: {exc}")
    if not matrix:
        return Obs(OBS_NODATA, f"no service-graph series with client={svc(variant)}")
    edges: dict[tuple[str, str], float] = {}
    for series in matrix:
        m = series.get("metric") or {}
        key = (m.get("server", ""), m.get("connection_type", ""))
        edges[key] = edges.get(key, 0.0) + verify.series_increase(series.get("values") or [], win.start)
    seen = ", ".join(f"{srv}[{ct or 'none'}]={n:g}" for (srv, ct), n in sorted(edges.items()))
    db = [(srv, n) for (srv, ct), n in edges.items() if ct == "database" and n > 0]
    # Edge series carry no run label: they are scoped by service name only.
    if db:
        return Obs(OBS_PASS, f"database edge {db[0][0]} {db[0][1]:g} requests; edges {seen} "
                             "(scoped by service name, not by run)")
    return Obs(OBS_FAIL, f"no connection_type=database edge with requests; edges {seen}",
               problems=[f"no connection_type=database edge; edges {seen}"])


# ── Tempo through the guard ──

class TempoReadError(Exception):
    """A guarded Tempo read failed or the guard stopped."""


class GuardedTempo:
    """``tempo_trace`` / ``tempo_search`` through a ``soakextras.TempoGuard``-like object
    (``trace(tid)``, ``search(q, start, end, limit)``); its errors become TempoReadError."""

    def __init__(self, guard) -> None:
        self.guard = guard

    def _call(self, fn, *args):
        try:
            return fn(*args)
        except QUERY_ERRORS:
            raise
        except Exception as exc:  # noqa: BLE001 - TempoStopped / TempoError of the guard
            raise TempoReadError(f"{type(exc).__name__}: {exc}") from None

    def tempo_trace(self, trace_id: str):
        return self._call(self.guard.trace, trace_id)

    def tempo_search(self, q: str, start: int, end: int, limit: int = 20) -> list[dict]:
        return self._call(self.guard.search, q, start, end, limit)


def newest_trace(tempo: GuardedTempo, win: Window, variant: str) -> tuple[str | None, int, int | None]:
    """(trace id of the newest probe root trace, number of hits, its start in Unix seconds).

    The search runs up to ``now``, not to the window end: a probe that ran after the window
    end is still found, and its start then moves the metric window (``metric_window``)."""
    hits = tempo.tempo_search(root_query(variant, win.run), win.start, win.now, SEARCH_LIMIT) or []
    if not hits:
        return None, 0, None
    newest = max(hits, key=lambda h: int(h.get("startTimeUnixNano") or 0))
    start_ns = int(newest.get("startTimeUnixNano") or 0)
    return verify.norm_trace(newest.get("traceID", "")), len(hits), (start_ns // 10**9 or None)


def metric_window(win: Window, root_start: int | None) -> Window | None:
    """The window of the histogram, exemplar and edge cells of one variant: it ends at least
    ``FLUSH_AND_SCRAPE`` after the probe's root span started (the service-graph connector flushes
    every 60 s, Prometheus scrapes on top), never after ``now``. None when ``now`` is not that far
    yet: the run was verified too early (SM11 run sm11a, 2026-12-10: four edges missed)."""
    if root_start is None:
        return win
    ready = root_start + FLUSH_AND_SCRAPE
    if ready > win.now:
        return None
    return Window(run=win.run, start=min(win.start, root_start - 60), end=max(win.end, ready), now=win.now)


# ── report ──

class MysqlReport(verify.DemoReport):
    def matrix(self, variants: list[str]) -> None:  # type: ignore[override]
        width = max(len(c) for c in CELLS)
        col = max(len(v) for v in variants)
        self._print("")
        self._print(f"{'cell':<{width}}  " + "  ".join(f"{v:<{col}}" for v in variants))
        for cell in CELLS:
            row = [self.cells.get((v, cell), "-") for v in variants]
            self._print(f"{cell:<{width}}  " + "  ".join(f"{x:<{col}}" for x in row))
        counts: dict[str, int] = {}
        for x in self.cells.values():
            counts[x] = counts.get(x, 0) + 1
        summary = ", ".join(f"{k} {counts[k]}" for k in sorted(counts))
        pre = f"; pre-flight BLOCKED {self.blocked_lines}" if self.blocked_lines else ""
        self._print(f"verify mysql: {summary or 'no cells'}{pre}; {'FAIL' if self.failed() else 'OK'}")


TRACE_CELLS = ("span", "per_call", "failure", "record")


def trace_cells(b, tempo: GuardedTempo, cache: verify.TraceCache, win: Window, variant: str,
                rep: MysqlReport) -> tuple[dict[str, Obs], int | None]:
    """The four trace-based cells of one variant (two Tempo reads: search, trace) and the
    start of its newest root span (Unix seconds, None when there is none)."""
    root_start = None
    try:
        tid, hits, root_start = newest_trace(tempo, win, variant)
        data = tempo.tempo_trace(tid) if tid else None
    except (*QUERY_ERRORS, TempoReadError) as exc:
        err = Obs(OBS_ERROR, f"Tempo read error: {exc}")
        return dict.fromkeys(TRACE_CELLS, err), root_start
    rep.info(f"{variant}: {hits} probe root trace(s) for run {win.run}" + (f", newest {tid}" if tid else ""))
    if data is None:
        nodata = Obs(OBS_NODATA, f"no probe trace of {svc(variant)} for run {win.run}")
        return dict.fromkeys(TRACE_CELLS, nodata), root_start
    spans = verify.parse_trace(data)
    cache._traces[verify.norm_trace(tid)] = spans  # the exemplar check reuses it: no second read
    lay = layout(variant, spans, value_types(data))
    return {"span": check_span(lay), "per_call": check_per_call(lay),
            "failure": check_failure(lay), "record": check_record(b, win, lay)}, root_start


def verify_mysql(b, tempo: GuardedTempo, win: Window, variants: list[str], rep: MysqlReport) -> None:
    exemplar_storage: bool | None = None
    flags_error = ""
    try:
        features = str(b.prom_status("flags").get("enable-feature", ""))
        exemplar_storage = "exemplar-storage" in [f.strip() for f in features.split(",")]
        rep.info(f"preflight prometheus enable-feature={features or '(none)'}")
    except QUERY_ERRORS as exc:
        flags_error = str(exc)
        rep.info(f"preflight Prometheus flags unreadable: {exc}")
    cache = verify.TraceCache(tempo)
    for variant in variants:
        cells, root_start = trace_cells(b, tempo, cache, win, variant, rep)
        for cell, obs in cells.items():
            rep.cell(variant, cell, obs)
        mwin = metric_window(win, root_start)
        if mwin is None:
            early = Obs(verify.OBS_BLOCKED, f"verified too early: the probe started at {root_start}; rerun after "
                                            f"{root_start + FLUSH_AND_SCRAPE} (flush and scrape, {FLUSH_AND_SCRAPE}s)")
            for cell in ("histogram", "exemplar", "edge"):
                rep.cell(variant, cell, early)
            continue
        if (mwin.start, mwin.end) != (win.start, win.end):
            rep.info(f"{variant}: metric window [{mwin.start}, {mwin.end}] (root span at {root_start})")
        win_v = mwin
        try:
            pairs = instances(b, win_v, variant)
        except QUERY_ERRORS as exc:
            err = Obs(OBS_ERROR, f"target_info unreadable: {exc}")
            rep.cell(variant, "histogram", err)
            rep.cell(variant, "exemplar", err)
        else:
            rep.cell(variant, "histogram", check_histogram(b, win_v, variant, pairs))
            rep.cell(variant, "exemplar", check_exemplar(b, win_v, variant, pairs, cache,
                                                         exemplar_storage, flags_error))
        rep.cell(variant, "edge", check_edge(b, win_v, variant))


def _variants(text: str) -> list[str]:
    out = text.replace(",", " ").split()
    bad = [v for v in out if v not in VARIANTS]
    if bad or not out:
        raise argparse.ArgumentTypeError(f"unknown variant(s) {bad}; known: {' '.join(VARIANTS)}")
    return out


def add_parser(sub) -> None:
    """The ``mysql`` sub-command of verify.py."""
    p = sub.add_parser("mysql", help="SM11: check one MySQL probe run (specs/semconv-v1.45 SV-D9)")
    p.add_argument("--run", required=True, help="the probe run id (RUN of testing/k8s/mysql/probe.sh)")
    p.add_argument("--variants", type=_variants, default=list(VARIANTS),
                   help="variants to check (default: all seven)")
    p.add_argument("--window", type=verify._duration, default=verify._duration(WINDOW_DEFAULT),
                   help=f"window (default {WINDOW_DEFAULT}); it must hold the probe Jobs' run")
    p.add_argument("--settle", type=verify._duration, default=verify._duration(SETTLE_DEFAULT),
                   help=f"settle delay, at least {verify.MIN_SETTLE}s (default {SETTLE_DEFAULT})")
    p.add_argument("--expected", type=Path, default=EXPECTED,
                   help="expected cells (default testing/k8s/mysql/expected.json)")
    p.add_argument("--min-interval", type=float, default=MIN_INTERVAL_S,
                   help=f"seconds between two Tempo reads, at least {MIN_INTERVAL_S:g} (10 per minute)")


def default_guard(b, args: argparse.Namespace):
    """soakextras.TempoGuard over the cluster reader (memory stop 3 GiB), at 60 / --min-interval reads per minute."""
    import soakcount
    import soakextras

    return soakextras.TempoGuard(soakextras.Sources(soakcount.sp.Reader(b, args.context)),
                                 60.0 / args.min_interval)


def main_mysql(b, args: argparse.Namespace, now: int, guard=None) -> int:
    if args.settle < verify.MIN_SETTLE:
        print(f"verify mysql: --settle must be at least {verify.MIN_SETTLE}s", file=sys.stderr)
        return 2
    if args.window <= 0:
        print("verify mysql: --window must be positive", file=sys.stderr)
        return 2
    if not math.isfinite(args.min_interval) or args.min_interval < MIN_INTERVAL_S:
        print(f"verify mysql: --min-interval must be a finite number of at least {MIN_INTERVAL_S:g}s "
              "(Tempo read budget)", file=sys.stderr)
        return 2
    try:
        expected = load_expected(args.expected)
    except (OSError, ValueError) as exc:
        print(f"verify mysql: {exc}", file=sys.stderr)
        return 2
    end = now - args.settle
    win = Window(run=args.run, start=end - args.window, end=end, now=now)
    rep = MysqlReport(expected)
    rep.info(f"run {args.run}, variants {' '.join(args.variants)}, window [{win.start}, {win.end}] "
             f"({args.window}s, settle {args.settle}s)")
    global QUERY_ERRORS
    owner = sys.modules.get(type(b).__module__)
    extra = getattr(owner, "QueryError", None)
    if isinstance(extra, type) and issubclass(extra, Exception) and extra not in QUERY_ERRORS:
        QUERY_ERRORS = (*QUERY_ERRORS, extra)
    # TRANSPORT_BACKOFF of the module whose Backends run the reads (verify or __main__).
    vmod = owner if hasattr(owner, "TRANSPORT_BACKOFF") else verify
    saved = vmod.TRANSPORT_BACKOFF
    vmod.TRANSPORT_BACKOFF = ()  # one attempt per guarded read: every attempt counts against the budget
    try:
        verify_mysql(b, GuardedTempo(guard or default_guard(b, args)), win, args.variants, rep)
    finally:
        vmod.TRANSPORT_BACKOFF = saved
    rep.matrix(args.variants)
    return 1 if rep.failed() else 0
