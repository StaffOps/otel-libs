"""``verify.py mongo``: the MongoDB probe checks of specs/mongodb-instrumentation MT7 and MT9e
(design MG-D8, requirements MG7 and MG8).

Read-only. The probe Jobs of ``testing/k8s/mongo/probe.sh`` run on two replica-set legs (``rs1``,
one member; ``rs3``, three members) one language at a time; the service is
``mongo-probe-<lang>-<leg>`` and the resource carries ``otel_libs.run=<run>``. Each probe makes one
trace: a root span ``mongo.probe``, one ``mongo.probe.step`` span (attribute ``probe.step``) per step
and one ``mongo.probe.control`` span (attribute ``probe.control``) per failpoint command, which runs
on database ``admin`` through the same instrumented client (``STEPS``, ``CONTROLS``). Per variant
(``<lang>-<leg>``) and cell, against ``testing/k8s/mongo/expected.json`` (the DE-D11 format):

  span        every MongoDB CLIENT span: ``db.system.name`` and the legacy ``db.system`` =
              ``mongodb``, the scope (``StaffOps.OtelHelper.Mongo``; .NET ``MongoDB.Driver``, owner
              Q17), ``db.namespace`` (``admin`` for commit, abort and the failpoint commands, else
              ``otelmongo_probe``), ``db.collection.name`` on collection commands only, the name
              ``{operation} {collection}`` else ``{operation} {namespace}``, the configured
              ``server.address`` (rs1: ``m.probe-mongo-rs1``, no ``server.port``), no query text,
              the cursor id on the cursor step's spans, and ``network.peer.address`` /
              ``network.peer.port`` = the topology member ``m.probe-mongo-<leg>`` and one of its
              ports, never an IP (MG-D2, corrected 2026-12-11); none on Python's selection span
              (``PEERLESS``; the .NET sensitive command has its peer since review L2). The Go
              timeout step is a runCommand:
              ``find otelmongo_probe``, no collection
  per_call    one CLIENT span per API call: each step's ``db.operation.name`` list in start order
              (``STEPS``; the change stream: one ``aggregate`` then its ``getMore`` spans, counted
              and reported), one ``configureFailPoint`` per control span, nothing outside them;
              .NET transaction pseudo spans (scope ``MongoDB.Driver``, INTERNAL, Unset, no
              ``db.system.name``) are counted, not DB spans
  attempt     exactly one ``otelhelper.db.attempt_failed`` event, on the retried find (code 6 in
              ``error.type`` and ``db.response.status_code``, no message, the member as peer),
              none elsewhere; the retried span lasts at least the failpoint's 200 ms
  failure     ERROR with an empty description on exactly the failing calls (failpoint 2, duplicate
              key 11000 on the insert and the bulk, ``maxTimeMS`` 50, sensitive 2; Python's
              server-selection failure: a type), the code in both keys (.NET sensitive command: a
              type, no code; every language's timeout: 50), the failed bulk's
              ``db.operation.batch.size`` 3, at most one type-only ``exception`` event; Unset for
              the retried find, the cancelled find and the abort
  record      Loki, ``{service_name=...} | db_system_name != ""``: exactly one ERROR record at each
              ERROR span of the probe trace and none at another span; the sensitive command's
              record has an empty body and no ``exception_message``
  loki_tempo  a sampled record of that query resolves in Tempo (trace and span) to an ERROR MongoDB
              span of the probe's service (Loki -> Tempo for a kept trace)
  histogram   ``db_client_operation_duration_seconds`` of the probe's instance with
              ``db_system_name="mongodb"``: one point per CLIENT span, by ``error_type`` and
              ``db_namespace``, scope ``StaffOps.OtelHelper.Mongo``, no ``network_peer_*`` or cursor id
  exemplar    every exemplar resolves to a MongoDB CLIENT span (the operation span) of the probe's
              service (Node.js: ``n/a``, no SDK exemplars)
  edge        the gateway connector's ``traces_service_graph_request_total{client=<service>,
              connection_type="database"}`` rises by exactly the number of CLIENT spans per node:
              the node is the first attribute of the connector's ``database_name_attributes`` that
              a span carries (``otelmongo_probe``; ``admin`` for the admin calls); the failed
              counter (``..._request_failed_total``) by one per ERROR span per node (five per
              variant); edges that are not database edges: none, except Python's selection span
              (no namespace), one failed request to the connector's ``mongodb`` virtual node

INFO lines state what MT7 records rather than judges: the connector's ``database_name_attributes``
(read from the ``otel-gateway`` OpenTelemetryCollector the cluster runs), the ``getMore`` count of
the idle change stream, the .NET transaction pseudo spans (INTERNAL: no service-graph edge), the
node (if any) of Python's server-selection span, and the database nodes of both legs.

The histogram, exemplar and edge cells use a window from 60 s before the probe's root span to
``FLUSH_AND_SCRAPE`` (150 s) after its end; when ``now`` is not that far yet they are BLOCKED.
Tempo is read through ``soakextras.TempoGuard``: strictly sequential, at most 10 reads per minute,
one attempt per read (as ``verify.py mysql``).
"""

from __future__ import annotations

import argparse
import ipaddress
import math
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

import verify
from verify import OBS_ERROR, OBS_FAIL, OBS_NODATA, OBS_PASS, Obs, Span

HERE = Path(__file__).resolve().parent
# Run as a script, verify.py's Backends raise __main__.QueryError (see mysqlprobe.py); main_mongo adds it.
QUERY_ERRORS: tuple[type[Exception], ...] = (verify.QueryError,)
EXPECTED = HERE / "mongo" / "expected.json"

LANGS = ("go", "python", "node", "dotnet")
LEGS = ("rs1", "rs3")
VARIANTS = {f"{lang}-{leg}": (lang, leg) for leg in LEGS for lang in LANGS}
CELLS = ("span", "per_call", "attempt", "failure", "record", "loki_tempo", "histogram", "exemplar", "edge")

ROOT_SPAN = "mongo.probe"
STEP_SPAN = "mongo.probe.step"
STEP_KEY = "probe.step"
CONTROL_SPAN = "mongo.probe.control"
CONTROL_KEY = "probe.control"
DATABASE = "otelmongo_probe"
ADMIN = "admin"
GETMORE = "getMore"
# Steps and the db.operation.name of each call, in order (testing/k8s/mongo/probe.sh header; the
# change stream's getMore spans are counted, any number of at least one).
STEPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("seed", ("delete", "insert")),
    ("find", ("find",)),
    ("cursor", ("find", GETMORE, GETMORE)),
    ("retry_find", ("find",)),
    ("failpoint_error", ("find",)),
    ("duplicate_insert", ("insert",)),
    ("duplicate_bulk", ("bulkWrite",)),
    ("transaction", ("insert", "update", "commitTransaction")),
    ("abort", ("insert", "abortTransaction")),
    ("change_stream", ("aggregate",)),
    ("cancelled_find", ("find",)),
    ("timeout", ("find",)),
    ("sensitive", ("createUser",)),
)
# Python also fails a server selection (its span has no db.namespace: the node is recorded, MT7).
PYTHON_STEPS = STEPS + (("selection", ("find",)),)
CONTROLS = ("reset", "retry_find", "failpoint_error", "cancelled_find", "sensitive")
CONTROL_OP = "configureFailPoint"
ADMIN_OPS = frozenset({"commitTransaction", "abortTransaction", CONTROL_OP})
COLLECTION_OPS = frozenset({"delete", "insert", "find", GETMORE, "update", "bulkWrite", "aggregate"})
# step -> the server code of its failure (None: a failure without a code).
FAILING: dict[str, str | None] = {"failpoint_error": "2", "duplicate_insert": "11000",
                                  "duplicate_bulk": "11000", "timeout": "50", "sensitive": "2",
                                  "selection": None}
BULK_SIZE = "3"
ATTEMPT_EVENT = "otelhelper.db.attempt_failed"
RETRY_CODE = "6"
RETRY_MIN_S = 0.2
HELPER_SCOPE = "StaffOps.OtelHelper.Mongo"
SPAN_SCOPE = {"go": HELPER_SCOPE, "python": HELPER_SCOPE, "node": HELPER_SCOPE, "dotnet": "MongoDB.Driver"}
PSEUDO_SPAN = "transaction"
RS1_ADDRESS = "m.probe-mongo-rs1"
# network.peer.* = the topology member of the attempt's server, never an IP (MG-D2, corrected
# 2026-12-11, owner ruling after run mt7a): host m.probe-mongo-<leg>, one port per member (probe.sh).
MEMBER_PORTS = {"rs1": ("27017",), "rs3": ("27017", "27018", "27019")}
# (lang, step) whose operation span has no network.peer.*, pinned both ways: Python's selection
# failure (no command was sent, MG-D2); the .NET sensitive command (mt7a review L2, not decided).
PEERLESS = frozenset({("python", "selection")})
# (lang, step) run as a runCommand: a Go runCommand names no collection ("find otelmongo_probe").
# The Go timeout step sends maxTimeMS itself (driver v2 has no MaxTime option on Find; M2 of mt7a).
RUNCOMMAND_STEPS = frozenset({("go", "timeout")})
# Edges that are not database edges, (server, connection_type) -> requests, and the failed ones: none,
# except Python's server-selection failure on the connector's shared `mongodb` virtual node (mt7a L4).
VIRTUAL_MONGODB = ("mongodb", "virtual_node")
OTHER_EDGES = {"python": {VIRTUAL_MONGODB: 1}}
OTHER_FAILED_EDGES = {"python": {VIRTUAL_MONGODB: 1}}
FAILED_EDGE_METRIC = "traces_service_graph_request_failed_total"
QUERY_TEXT_KEYS = ("db.query.text", "db.statement", "db.query.summary")
CURSOR_KEY = "db.mongodb.cursor_id"
METRIC = "db_client_operation_duration_seconds"
# The connector's default list (service graph connector, connector.go:57; design MG-D8).
DEFAULT_DB_NAME_ATTRIBUTES = ("db.name", "db.namespace")
GATEWAY_CR = ("opentelemetry", "otel-gateway")
SEARCH_LIMIT = 5
MAX_EXEMPLAR_TRACES = 5
MAX_PROBLEMS = 8
LOKI_LIMIT = 500
WINDOW_DEFAULT = "60m"
SETTLE_DEFAULT = "2m"
MIN_INTERVAL_S = 6.0  # 10 Tempo reads per minute at most
FLUSH_AND_SCRAPE = 150  # the connector's 60 s flush, a 30 s scrape and margin (as mysqlprobe.py)


def svc(variant: str) -> str:
    return f"mongo-probe-{variant}"


def lang_of(variant: str) -> str:
    return VARIANTS[variant][0]


def leg_of(variant: str) -> str:
    return VARIANTS[variant][1]


def steps_of(variant: str) -> tuple[tuple[str, tuple[str, ...]], ...]:
    return PYTHON_STEPS if lang_of(variant) == "python" else STEPS


def collection_of(variant: str) -> str:
    return f"items_{lang_of(variant)}"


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


def _numeric(value: str | None) -> bool:
    return bool(value) and bool(re.fullmatch(r"-?[0-9]+", value or ""))


def member_host(leg: str) -> str:
    return f"m.probe-mongo-{leg}"


def _is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value.strip("[]"))
    except ValueError:
        return False
    return True


def peer_problems(where: str, attrs: dict[str, str], leg: str) -> list[str]:
    """network.peer.address / network.peer.port of a span or attempt event: the leg's topology member."""
    out = []
    address, port = attrs.get("network.peer.address"), attrs.get("network.peer.port")
    want = member_host(leg)
    if address != want:
        why = "an IP, not the topology member" if address and _is_ip(address) else "the topology member"
        out.append(f"{where}: network.peer.address={address!r} (want {want!r}, {why}; MG-D2)")
    if port not in MEMBER_PORTS[leg]:
        out.append(f"{where}: network.peer.port={port!r} (want one of {list(MEMBER_PORTS[leg])})")
    return out


# ── the probe trace ──

@dataclass
class Layout:
    """The probe trace of one variant, split by step and control span."""

    variant: str
    root: Span | None = None
    steps: dict[str, Span] = field(default_factory=dict)
    controls: dict[str, Span] = field(default_factory=dict)
    # step or control name -> its MongoDB CLIENT spans in start order
    db: dict[str, list[Span]] = field(default_factory=dict)
    cdb: dict[str, list[Span]] = field(default_factory=dict)
    outside: list[Span] = field(default_factory=list)
    pseudo: list[Span] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    # span id -> (start ns, end ns), from the raw answer (verify.Span keeps no end)
    times: dict[str, tuple[int, int]] = field(default_factory=dict)

    def all_db(self) -> list[Span]:
        return [s for spans in self.db.values() for s in spans] + [s for spans in self.cdb.values() for s in spans]

    def where(self, span: Span) -> str:
        for name, spans in self.db.items():
            if span in spans:
                return name
        for name, spans in self.cdb.items():
            if span in spans:
                return f"control {name}"
        return "outside"

    def getmores_idle(self) -> int:
        return sum(1 for s in self.db.get("change_stream", []) if s.attrs.get("db.operation.name") == GETMORE)


def span_times(data: dict) -> dict[str, tuple[int, int]]:
    """{span id: (start ns, end ns)} of a Tempo /api/traces answer."""
    out: dict[str, tuple[int, int]] = {}
    for batch in data.get("batches") or data.get("resourceSpans") or []:
        for group in batch.get("scopeSpans") or batch.get("instrumentationLibrarySpans") or []:
            for s in group.get("spans") or []:
                try:
                    out[verify.norm_span(s.get("spanId", ""))] = (int(s.get("startTimeUnixNano") or 0),
                                                                  int(s.get("endTimeUnixNano") or 0))
                except (TypeError, ValueError):
                    continue
    return out


def _single(spans: list[Span], key: str, names: tuple[str, ...], kind: str,
            problems: list[str]) -> dict[str, Span]:
    out: dict[str, Span] = {}
    for s in spans:
        name = s.attrs.get(key, "")
        if name not in names:
            problems.append(f"{kind} span with {key}={name!r}")
        elif name in out:
            problems.append(f"two {kind} spans {name!r}")
        else:
            out[name] = s
    missing = [n for n in names if n not in out]
    if missing:
        problems.append(f"{kind} spans missing: {missing}")
    return out


def layout(variant: str, spans: list[Span], times: dict[str, tuple[int, int]] | None = None) -> Layout:
    """The root, the step and control spans and the MongoDB CLIENT spans of the variant's service."""
    service = svc(variant)
    out = Layout(variant, times=times or {})
    mine = [s for s in spans if s.service == service]
    roots = [s for s in mine if s.name == ROOT_SPAN]
    if len(roots) != 1:
        out.problems.append(f"{len(roots)} root spans {ROOT_SPAN!r} (want 1)")
    out.root = roots[0] if roots else None
    step_names = tuple(name for name, _ in steps_of(variant))
    out.steps = _single([s for s in mine if s.name == STEP_SPAN], STEP_KEY, step_names, "step", out.problems)
    out.controls = _single([s for s in mine if s.name == CONTROL_SPAN], CONTROL_KEY, CONTROLS, "control",
                           out.problems)
    by_id = {s.span_id: s for s in spans}
    for s in sorted(mine, key=lambda x: x.start_ns):
        if s.name == PSEUDO_SPAN and s.scope == SPAN_SCOPE["dotnet"] and not s.is_db_client():
            out.pseudo.append(s)
            continue
        if not s.is_db_client():
            continue
        owner = next((n for n, st in out.steps.items() if verify.descends(s, st, by_id)), None)
        if owner is not None:
            out.db.setdefault(owner, []).append(s)
            continue
        owner = next((n for n, st in out.controls.items() if verify.descends(s, st, by_id)), None)
        if owner is not None:
            out.cdb.setdefault(owner, []).append(s)
        else:
            out.outside.append(s)
    return out


def _ops(spans: list[Span]) -> list[str]:
    return [s.attrs.get("db.operation.name", "") for s in spans]


def expected_namespace(step: str, op: str) -> str | None:
    """The db.namespace a call must carry; None when it is not judged (the selection failure)."""
    if step == "selection":
        return None
    return ADMIN if op in ADMIN_OPS else DATABASE


def check_span(lay: Layout) -> Obs:
    lang, leg = VARIANTS[lay.variant]
    pairs = [(step, s) for step, spans in lay.db.items() for s in spans]
    pairs += [(f"control {c}", s) for c, spans in lay.cdb.items() for s in spans]
    if not pairs:
        return Obs(OBS_NODATA, "no MongoDB CLIENT span under a step or control span", problems=list(lay.problems))
    problems = list(lay.problems)
    coll = collection_of(lay.variant)
    addresses = set()
    for where, s in pairs:
        step = where.split(" ", 1)[1] if where.startswith("control ") else where
        op = s.attrs.get("db.operation.name", "")
        for key in ("db.system.name", "db.system"):
            if s.attrs.get(key) != "mongodb":
                problems.append(f"{where} {op}: {key}={s.attrs.get(key)!r} (want 'mongodb')")
        if s.scope != SPAN_SCOPE[lang]:
            problems.append(f"{where} {op}: scope {s.scope!r} (want {SPAN_SCOPE[lang]!r})")
        for key in QUERY_TEXT_KEYS:
            if key in s.attrs:
                problems.append(f"{where} {op}: {key} present (MG-D4: no query text)")
        address = s.attrs.get("server.address", "")
        addresses.add(address)
        if leg == "rs1":
            if address != RS1_ADDRESS:
                problems.append(f"{where} {op}: server.address={address!r} (want {RS1_ADDRESS!r}, configured)")
            if "server.port" in s.attrs:
                problems.append(f"{where} {op}: server.port={s.attrs['server.port']!r} (default port: absent)")
        elif "probe-mongo-rs3" not in address:
            problems.append(f"{where} {op}: server.address={address!r} (want the configured rs3 seed list)")
        if (lang, step) in PEERLESS and not where.startswith("control "):
            present = sorted(k for k in ("network.peer.address", "network.peer.port") if k in s.attrs)
            if present:
                problems.append(f"{where} {op}: {present} present (recorded without a peer; update PEERLESS)")
        else:
            problems.extend(peer_problems(f"{where} {op}", s.attrs, leg))
        ns = expected_namespace(step, op)
        if ns is None:
            continue  # the selection failure: no command, no namespace (recorded by the edge cell)
        if s.attrs.get("db.namespace") != ns:
            problems.append(f"{where} {op}: db.namespace={s.attrs.get('db.namespace')!r} (want {ns!r})")
        runcommand = (lang, step) in RUNCOMMAND_STEPS and not where.startswith("control ")
        want_coll = coll if op in COLLECTION_OPS and not runcommand else None
        if s.attrs.get("db.collection.name") != want_coll:
            problems.append(f"{where} {op}: db.collection.name={s.attrs.get('db.collection.name')!r} "
                            f"(want {want_coll!r})")
        want_name = f"{op} {want_coll or ns}"
        if s.name != want_name:
            problems.append(f"{where}: name {s.name!r} (want {want_name!r})")
    cursor = lay.db.get("cursor", [])
    ids = {s.attrs.get(CURSOR_KEY) for s in cursor}
    if cursor and (None in ids or len(ids) != 1):
        problems.append(f"cursor: {CURSOR_KEY} {sorted(str(i) for i in ids)} (want one id on find and getMore)")
    peers = sorted({f"{s.attrs.get('network.peer.address')}:{s.attrs.get('network.peer.port')}"
                    for _, s in pairs if "network.peer.address" in s.attrs})
    return _result(f"{len(pairs)} MongoDB CLIENT spans; scope {sorted({s.scope for _, s in pairs})}; "
                   f"server.address {sorted(addresses)}; network.peer {peers}", problems)


def check_per_call(lay: Layout) -> Obs:
    if not lay.steps:
        return Obs(OBS_NODATA, "no step spans", problems=list(lay.problems))
    problems = list(lay.problems)
    shown = []
    for step, want in steps_of(lay.variant):
        got = _ops(lay.db.get(step, []))
        shown.append(f"{step}={len(got)}")
        if step == "change_stream":
            if not got or got[0] != "aggregate" or len(got) < 2 or any(op != GETMORE for op in got[1:]):
                problems.append(f"change_stream: operations {got} (want aggregate then at least one getMore)")
        elif got != list(want):
            problems.append(f"{step}: operations {got} (want {list(want)})")
    for control in CONTROLS:
        got = _ops(lay.cdb.get(control, []))
        if got != [CONTROL_OP]:
            problems.append(f"control {control}: operations {got} (want ['{CONTROL_OP}'])")
    if lay.outside:
        problems.append(f"{len(lay.outside)} MongoDB CLIENT spans outside the steps and controls: "
                        f"{sorted({s.name for s in lay.outside})}")
    if lay.pseudo and lang_of(lay.variant) != "dotnet":
        problems.append(f"{len(lay.pseudo)} transaction pseudo spans (only .NET has them)")
    # Owner ruling 2026-12-11 (run mt7a): the helper re-kinds the driver's CLIENT span to INTERNAL, Ok -> Unset.
    stale = [s for s in lay.pseudo if s.kind != "internal" or s.status != "unset"]
    if stale:
        problems.append(f"{len(stale)} transaction pseudo spans not INTERNAL and Unset: "
                        f"{sorted({(s.kind, s.status) for s in stale})}")
    return _result(f"CLIENT spans per step {' '.join(shown)}; controls {sum(len(v) for v in lay.cdb.values())}; "
                   f"idle getMore {lay.getmores_idle()}; outside {len(lay.outside)}; "
                   f"transaction pseudo spans {len(lay.pseudo)}", problems)


def check_attempt(lay: Layout) -> Obs:
    spans = lay.all_db()
    if not spans:
        return Obs(OBS_NODATA, "no MongoDB CLIENT span", problems=list(lay.problems))
    problems = []
    retried = lay.db.get("retry_find", [])
    events = []
    for s in spans:
        mine = [a for n, a in s.events if n == ATTEMPT_EVENT]
        if s in retried:
            events = mine
        elif mine:
            problems.append(f"{lay.where(s)} {s.name}: {len(mine)} attempt events (want 0)")
    if len(retried) != 1:
        problems.append(f"retry_find: {len(retried)} CLIENT spans (want 1)")
    elif len(events) != 1:
        problems.append(f"retry_find: {len(events)} attempt events (want 1)")
    else:
        attrs = events[0]
        for key in ("error.type", "db.response.status_code"):
            if attrs.get(key) != RETRY_CODE:
                problems.append(f"retry_find attempt event: {key}={attrs.get(key)!r} (want {RETRY_CODE!r})")
        if "exception.message" in attrs:
            problems.append("retry_find attempt event carries a message")
        problems.extend(peer_problems("retry_find attempt event", attrs, leg_of(lay.variant)))
        span = retried[0]
        if span.status == "error" or "error.type" in span.attrs:
            problems.append("retry_find: the recovered call is a failure")
        start, end = lay.times.get(span.span_id, (0, 0))
        if end and start and (end - start) / 1e9 < RETRY_MIN_S:
            problems.append(f"retry_find: {(end - start) / 1e9:.3f}s (want >= {RETRY_MIN_S}s, both attempts)")
    shown = sorted(events[0].items()) if len(events) == 1 else len(events)
    return _result(f"retry_find attempt event {shown}", problems)


def _check_failure_span(lang: str, step: str, code: str | None, s: Span, problems: list[str]) -> str:
    etype, status_code = s.attrs.get("error.type"), s.attrs.get("db.response.status_code")
    if s.message:
        problems.append(f"{step}: status description present (contract A25: empty)")
    if code is None or (lang == "dotnet" and step == "sensitive"):
        # A type, no code: Python's selection failure; the .NET sensitive command (MG-D7, MG-D8 table).
        if not etype or _numeric(etype) or status_code is not None:
            problems.append(f"{step}: error.type={etype!r}, db.response.status_code={status_code!r} "
                            "(want a type, no code)")
    else:
        for key, value in (("error.type", etype), ("db.response.status_code", status_code)):
            if value != code:
                problems.append(f"{step}: {key}={value!r} (want {code!r})")
    if step == "duplicate_bulk" and s.attrs.get("db.operation.batch.size") != BULK_SIZE:
        problems.append(f"{step}: db.operation.batch.size={s.attrs.get('db.operation.batch.size')!r} "
                        f"(want {BULK_SIZE!r}, owner ruling 2026-12-11)")
    excs = [a for n, a in s.events if n == "exception"]
    if len(excs) > 1 or any(set(a) != {"exception.type"} for a in excs):
        problems.append(f"{step}: exception events {[sorted(a) for a in excs]} (want at most one, type only)")
    if s.detail_keys():
        problems.append(f"{step}: exception detail on the span {s.detail_keys()}")
    return f"{step}={etype}/{status_code}"


def check_failure(lay: Layout) -> Obs:
    if not lay.db:
        return Obs(OBS_NODATA, "no MongoDB CLIENT span under a step span", problems=list(lay.problems))
    lang = lang_of(lay.variant)
    problems = []
    shown = []
    for step, _ in steps_of(lay.variant):
        spans = lay.db.get(step, [])
        errs = [s for s in spans if s.status == "error"]
        if step in FAILING:
            if len(errs) != 1 or len(spans) != 1:
                problems.append(f"{step}: {len(errs)} ERROR spans of {len(spans)} (want 1 of 1)")
            for s in errs:
                shown.append(_check_failure_span(lang, step, FAILING[step], s, problems))
        else:
            if errs:
                problems.append(f"{step}: {len(errs)} ERROR spans on a call that succeeds or is cancelled")
            for s in spans:
                if "error.type" in s.attrs:
                    problems.append(f"{step} {s.name}: error.type={s.attrs['error.type']!r} on a non-failure")
    for control, spans in lay.cdb.items():
        if any(s.status == "error" for s in spans):
            problems.append(f"control {control}: the failpoint command failed")
    return _result(f"failures {' '.join(shown) or 'none'}", problems)


# ── backends ──

@dataclass
class Window:
    run: str
    start: int
    end: int
    now: int

    @property
    def seconds(self) -> int:
        return max(self.end - self.start, 1)


@dataclass
class Records:
    """The variant's MongoDB records of one Loki read: (labels, line) pairs."""

    lines: list[tuple[dict, str]] = field(default_factory=list)
    error: str = ""


def read_records(b, win: Window, variant: str) -> Records:
    q = f'{{service_name={verify._quote(svc(variant))}}} | db_system_name != ""'
    try:
        return Records(lines=b.loki_lines(q, win.start - 300, win.now, limit=LOKI_LIMIT))
    except QUERY_ERRORS as exc:
        return Records(error=str(exc))


def check_record(recs: Records, lay: Layout) -> Obs:
    if recs.error:
        return Obs(OBS_ERROR, f"query error: {recs.error}")
    errs = [s for s in lay.all_db() if s.status == "error"]
    if not errs or lay.root is None:
        return Obs(OBS_NODATA, "no ERROR MongoDB span to correlate")
    trace = verify.norm_trace(lay.root.trace_id)
    mine = [(labels, line) for labels, line in recs.lines if verify.norm_trace(labels.get("trace_id", "")) == trace]
    by_span: dict[str, list[tuple[dict, str]]] = {}
    for labels, line in mine:
        by_span.setdefault(verify.norm_span(labels.get("span_id", "")), []).append((labels, line))
    problems = []
    found = []
    error_ids = set()
    for s in errs:
        error_ids.add(s.span_id)
        where = lay.where(s)
        got = [(lb, ln) for lb, ln in by_span.get(s.span_id, []) if verify.severity_number(lb) >= 17]
        found.append(f"{where}={len(got)}")
        if len(got) != 1:
            problems.append(f"{where}: {len(got)} ERROR records at the span (want 1, ADR-014)")
        if where == "sensitive":
            for labels, line in got:
                if line.strip() or labels.get("exception_message"):
                    problems.append("sensitive: the record has a body or exception_message (MG3: no text)")
    other = sorted(sid for sid in by_span if sid not in error_ids)
    if other:
        problems.append(f"{len(other)} records at spans that did not fail")
    return _result(f"ERROR records {' '.join(found)}; records of the trace {len(mine)}", problems)


def check_loki_tempo(recs: Records, cache: verify.TraceCache, variant: str) -> Obs:
    if recs.error:
        return Obs(OBS_ERROR, f"query error: {recs.error}")
    kept = [(lb, ln) for lb, ln in recs.lines if verify.sampled(lb) and lb.get("trace_id") and lb.get("span_id")]
    if not kept:
        return Obs(OBS_NODATA, f"no sampled MongoDB record of {svc(variant)} with a trace and span id")
    labels = kept[0][0]  # newest first
    tid, sid = verify.norm_trace(labels["trace_id"]), verify.norm_span(labels["span_id"])
    try:
        _, misses, retried = cache.resolve([(tid, sid)])
    except (*QUERY_ERRORS, TempoReadError) as exc:
        return Obs(OBS_ERROR, f"Tempo read error: {exc}")
    if misses:
        return _result(f"record trace {tid} span {sid}", [f"the record's span does not resolve in Tempo "
                                                         f"(retried {retried})"])
    span = next((s for s in cache.get(tid) or [] if s.span_id == sid), None)
    problems = []
    if span is None or not span.is_db_client() or span.service != svc(variant) or span.status != "error":
        problems.append("the record's span is not an ERROR MongoDB CLIENT span of the probe's service")
    return _result(f"record -> Tempo trace {tid} span {sid} ({span.name if span else '?'})", problems)


def instances(b, win: Window, variant: str) -> set[tuple[str, str]]:
    """(job, instance) of the variant's target_info series for the run."""
    q = (f"last_over_time(target_info{{otel_libs_run={verify._quote(win.run)},"
         f"service_name={verify._quote(svc(variant))}}}[{win.seconds}s])")
    out = set()
    for series in b.prom_query(q, win.end):
        m = series.get("metric") or {}
        if m.get("instance"):
            out.add((m.get("job", ""), m["instance"]))
    return out


def trace_points(lay: Layout) -> dict[tuple[str, str], int]:
    """{(error.type or "", db.namespace or ""): number of CLIENT spans} of the probe trace."""
    out: dict[tuple[str, str], int] = {}
    for s in lay.all_db():
        key = (s.attrs.get("error.type", ""), s.attrs.get("db.namespace", ""))
        out[key] = out.get(key, 0) + 1
    return out


def check_histogram(b, win: Window, variant: str, pairs: set[tuple[str, str]], lay: Layout) -> Obs:
    if not pairs:
        return Obs(OBS_NODATA, f"no target_info instance of {svc(variant)} for run {win.run}")
    matchers = verify._instance_matcher(pairs)
    try:
        vec = b.prom_query(f'max_over_time({METRIC}_count{{{matchers},db_system_name="mongodb"}}'
                           f"[{win.seconds}s])", win.end)
    except QUERY_ERRORS as exc:
        return Obs(OBS_ERROR, f"query error: {exc}")
    if not vec:
        return Obs(OBS_NODATA, f"no {METRIC}_count series of {svc(variant)} for run {win.run}")
    problems = []
    if len(pairs) > 1:
        problems.append(f"{len(pairs)} instances for the run (rerun with the same run id?)")
    totals: dict[tuple[str, str], float] = {}
    for series in vec:
        m = series.get("metric") or {}
        scope = m.get("otel_scope_name")
        if scope is not None and scope != HELPER_SCOPE:
            problems.append(f"series under scope {scope!r} (want {HELPER_SCOPE!r})")
            continue
        bad = sorted(k for k in m if k.startswith("network_peer") or k == "db_mongodb_cursor_id")
        if bad:
            problems.append(f"labels {bad} on a point (never network.peer.* or cursor ids)")
        err = m.get("error_type", "")
        if err and _numeric(err) and m.get("db_response_status_code") != err:
            problems.append(f"error_type={err!r} with db_response_status_code={m.get('db_response_status_code')!r}")
        key = (err, m.get("db_namespace", ""))
        totals[key] = totals.get(key, 0.0) + float(series["value"][1])
    want = trace_points(lay)
    for key in sorted(set(want) | set(totals)):
        if not math.isclose(totals.get(key, 0.0), want.get(key, 0)):
            err, ns = key
            problems.append(f"error_type={err or '-'} db_namespace={ns or '-'}: {totals.get(key, 0.0):g} points "
                            f"(want {want.get(key, 0)}, one per CLIENT span)")
    shown = " ".join(f"{e or 'ok'}@{n or '-'}={v:g}" for (e, n), v in sorted(totals.items()))
    return _result(f"points {shown}; CLIENT spans {sum(want.values())}", problems)


def check_exemplar(b, win: Window, variant: str, pairs: set[tuple[str, str]], cache: verify.TraceCache,
                   exemplar_storage: bool | None, flags_error: str) -> Obs:
    if flags_error:
        return Obs(verify.OBS_BLOCKED, f"Prometheus flags unreadable: {flags_error}")
    if exemplar_storage is False:
        return Obs(verify.OBS_BLOCKED, "exemplar-storage absent from the Prometheus flags")
    if not pairs:
        return Obs(OBS_NODATA, f"no target_info instance of {svc(variant)} for run {win.run}", series=False)
    matchers = verify._instance_matcher(pairs) + ',db_system_name="mongodb"'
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
    not_op = 0
    for t, s in pairs_to_check:
        if (t, s) in missed:
            continue
        span = next((x for x in cache.get(t) or [] if x.span_id == verify.norm_span(s)), None)
        if (span is None or not span.is_db_client() or span.service != svc(variant)
                or span.scope != SPAN_SCOPE[lang_of(variant)]):
            not_op += 1
    if not_op:
        problems.append(f"{not_op} resolved exemplar spans are not a MongoDB operation span of {svc(variant)}")
    if misses:
        problems.append(f"{len(misses)} (trace, span) pairs do not resolve after one retry")
    obs = _result(f"{count} exemplars; {len(tried)} traces tried, "
                  f"{len(pairs_to_check) - len(misses)}/{len(pairs_to_check)} resolve, retried {retried}", problems)
    obs.series = True
    return obs


# ── the service graph ──

@dataclass
class Connector:
    """The gateway connector's database_name_attributes as read (or the default and why)."""

    attributes: tuple[str, ...] = DEFAULT_DB_NAME_ATTRIBUTES
    source: str = "default"


def _attributes_from_text(text: str) -> tuple[str, ...] | None:
    m = re.search(r"database_name_attributes:\s*\[([^\]]*)\]", text)
    if m:
        return tuple(x.strip().strip("'\"") for x in m.group(1).split(",") if x.strip())
    m = re.search(r"database_name_attributes:\s*\n((?:[ \t]*-[ \t]*\S+[ \t]*\n?)+)", text)
    if m:
        return tuple(line.strip()[1:].strip().strip("'\"") for line in m.group(1).splitlines() if line.strip())
    return None


def read_connector(reader) -> Connector:
    """database_name_attributes of the otel-gateway OpenTelemetryCollector's service graph connector.

    ``reader.kget(args)`` is a read-only ``kubectl get ... -o json`` (soakplatform.Reader). The
    config is a mapping (v1beta1) or YAML text (v1alpha1). Absent setting: the connector's default."""
    ns, name = GATEWAY_CR
    try:
        cr = reader.kget(["opentelemetrycollectors.opentelemetry.io", "-n", ns, name])
    except Exception as exc:  # noqa: BLE001 - a read failure is reported, the default is assumed
        return Connector(source=f"unreadable ({type(exc).__name__}: {exc}); assumed the default")
    config = (cr.get("spec") or {}).get("config")
    if isinstance(config, str):
        found = _attributes_from_text(config)
        if found is None:
            return Connector(source=f"{ns}/{name}: not set in the config text; the connector's default")
        return Connector(attributes=found, source=f"{ns}/{name} (config text)")
    connectors = (config or {}).get("connectors") or {}
    keys = sorted(k for k in connectors if k.split("/", 1)[0] in ("servicegraph", "service_graph"))
    if not keys:
        return Connector(source=f"{ns}/{name}: no servicegraph connector in the CR; assumed the default")
    conf = connectors[keys[0]] or {}
    attrs = conf.get("database_name_attributes")
    if not attrs:
        return Connector(source=f"{ns}/{name} connector {keys[0]}: not set; the connector's default")
    return Connector(attributes=tuple(str(a) for a in attrs), source=f"{ns}/{name} connector {keys[0]}")


def node_of(span: Span, conn: Connector) -> str | None:
    """The connector's database node for a CLIENT span: the first listed attribute it carries."""
    for key in conn.attributes:
        if span.attrs.get(key):
            return span.attrs[key]
    return None


def edge_increases(b, win: Window, variant: str, metric: str = "traces_service_graph_request_total"
                   ) -> dict[tuple[str, str], float]:
    q = f"{metric}{{client={verify._quote(svc(variant))}}}"
    matrix = b.prom_query_range(q, win.start, win.end, verify.STEP)
    edges: dict[tuple[str, str], float] = {}
    for series in matrix:
        m = series.get("metric") or {}
        key = (m.get("server", ""), m.get("connection_type", ""))
        edges[key] = edges.get(key, 0.0) + verify.series_increase(series.get("values") or [], win.start)
    return edges


def _edge_problems(what: str, want: dict[str, int], got: dict[str, float], others_want: dict,
                   others_got: dict[tuple[str, str], float]) -> list[str]:
    """Database nodes exactly as ``want`` (one per CLIENT span), the other edges exactly as ``others_want``."""
    out = []
    for node in sorted(set(want) | set(got)):
        if not math.isclose(got.get(node, 0.0), want.get(node, 0)):
            label = "unexpected database node " if node not in want else "node "
            out.append(f"{what} {label}{node}: +{got.get(node, 0.0):g} (want +{want.get(node, 0)})")
    for key in sorted(set(others_want) | set(others_got)):
        if not math.isclose(others_got.get(key, 0.0), others_want.get(key, 0)):
            srv, ct = key
            out.append(f"{what} edge {srv}[{ct or 'none'}] that is not a database edge: "
                       f"+{others_got.get(key, 0.0):g} (want +{others_want.get(key, 0)})")
    return out


def _split_edges(edges: dict[tuple[str, str], float]) -> tuple[dict[str, float], dict[tuple[str, str], float]]:
    db = {srv: n for (srv, ct), n in edges.items() if ct == "database" and n > 0}
    others = {key: n for key, n in edges.items() if key[1] != "database" and n > 0}
    return db, others


def check_edge(b, win: Window, lay: Layout, conn: Connector, rep) -> Obs:
    """Requests and failed requests per edge of the probe's service (MT7 M3 of run mt7a).

    Database edges: one request per CLIENT span and one failed request per ERROR span, by node.
    Other edges: none, except Python's server-selection failure (no db.namespace) on the connector's
    shared ``mongodb`` virtual node, once and failed (L4). The failed database requests are the
    failing steps with a server code (``FAILING``), five per variant."""
    variant = lay.variant
    lang = lang_of(variant)
    spans = lay.all_db()
    if not spans:
        return Obs(OBS_NODATA, "no MongoDB CLIENT span to count")
    want: dict[str, int] = {}
    want_failed: dict[str, int] = {}
    unnamed = []
    for s in spans:
        node = node_of(s, conn)
        if node is None:
            unnamed.append(s)
            continue
        want[node] = want.get(node, 0) + 1
        if s.status == "error":
            want_failed[node] = want_failed.get(node, 0) + 1
    try:
        db, others = _split_edges(edge_increases(b, win, variant))
        db_failed, others_failed = _split_edges(edge_increases(b, win, variant, FAILED_EDGE_METRIC))
    except QUERY_ERRORS as exc:
        return Obs(OBS_ERROR, f"query error: {exc}")
    problems = _edge_problems("requests", want, db, OTHER_EDGES.get(lang, {}), others)
    problems += _edge_problems("failed", want_failed, db_failed, OTHER_FAILED_EDGES.get(lang, {}), others_failed)
    coded = sum(1 for step, code in FAILING.items() if code is not None)
    if sum(want_failed.values()) != coded:
        problems.append(f"{sum(want_failed.values())} ERROR spans on database nodes (want {coded}, the failing "
                        "steps with a server code)")
    if unnamed:
        names = sorted({s.name for s in unnamed})
        if lang not in OTHER_EDGES:
            problems.append(f"{len(unnamed)} CLIENT span(s) without {'/'.join(conn.attributes)} {names}")
        else:
            rep.info(f"{variant}: {len(unnamed)} CLIENT span(s) without {'/'.join(conn.attributes)} {names}: "
                     f"the connector's shared virtual node {VIRTUAL_MONGODB[0]!r} (L4 of run mt7a; every "
                     "Python service's selection failures meet there)")
    shown = ", ".join(f"{k}=+{v:g}" for k, v in sorted(db.items()))
    failed = ", ".join(f"{k}=+{v:g}" for k, v in sorted(db_failed.items()))
    other = ", ".join(f"{s}[{c or 'none'}]=+{v:g}/{others_failed.get((s, c), 0.0):g} failed"
                      for (s, c), v in sorted(others.items()))
    obs = _result(f"database nodes {shown or 'none'} (want {', '.join(f'{k}=+{v}' for k, v in sorted(want.items()))}); "
                  f"failed {failed or 'none'}; other edges {other or 'none'}; scoped by service name", problems)
    if not db and not problems:
        obs = Obs(OBS_NODATA, f"no database edge of {svc(variant)} in the window")
    return obs


def expired_edges(b, win: Window) -> str:
    """The gateway-wide expired-edge increase over the window, as text (either counter name)."""
    w = win.seconds
    q = (f"sum(increase(otelcol_connector_servicegraph_expired_edges_total[{w}s]))"
         f" or sum(increase(otelcol_connector_servicegraph_expired_edges[{w}s]))")
    try:
        vec = b.prom_query(q, win.end)
    except QUERY_ERRORS as exc:
        return f"unreadable ({exc})"
    if not vec:
        return "series absent"
    return f"{float(vec[0]['value'][1]):g}"


# ── Tempo through the guard ──

class TempoReadError(Exception):
    """A guarded Tempo read failed or the guard stopped."""


class GuardedTempo:
    """``tempo_trace`` / ``tempo_search`` through a ``soakextras.TempoGuard``-like object."""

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


@dataclass
class Root:
    trace_id: str | None = None
    hits: int = 0
    start: int | None = None  # Unix seconds
    end: int | None = None


def newest_root(tempo: GuardedTempo, win: Window, variant: str) -> Root:
    hits = tempo.tempo_search(root_query(variant, win.run), win.start, win.now, SEARCH_LIMIT) or []
    if not hits:
        return Root()
    newest = max(hits, key=lambda h: int(h.get("startTimeUnixNano") or 0))
    start_ns = int(newest.get("startTimeUnixNano") or 0)
    start = start_ns // 10**9 or None
    try:
        duration_s = math.ceil(float(newest.get("durationMs") or 0) / 1000)
    except (TypeError, ValueError):
        duration_s = 0
    end = start + duration_s if start else None
    return Root(verify.norm_trace(newest.get("traceID", "")), len(hits), start, end)


def metric_window(win: Window, root: Root) -> Window | None:
    """[root start - 60 s, root end + FLUSH_AND_SCRAPE]; None while ``now`` is before its end."""
    if root.start is None:
        return win
    ready = (root.end or root.start) + FLUSH_AND_SCRAPE
    if ready > win.now:
        return None
    return Window(run=win.run, start=root.start - 60, end=ready, now=win.now)


# ── report ──

class MongoReport(verify.DemoReport):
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
        self._print(f"verify mongo: {summary or 'no cells'}; {'FAIL' if self.failed() else 'OK'}")


TRACE_CELLS = ("span", "per_call", "attempt", "failure")
METRIC_CELLS = ("histogram", "exemplar", "edge")


def verify_variant(b, tempo: GuardedTempo, cache: verify.TraceCache, win: Window, variant: str,
                   rep: MongoReport, conn: Connector, flags: tuple[bool | None, str],
                   nodes: dict[str, set[str]]) -> None:
    try:
        root = newest_root(tempo, win, variant)
        data = tempo.tempo_trace(root.trace_id) if root.trace_id else None
    except (*QUERY_ERRORS, TempoReadError) as exc:
        err = Obs(OBS_ERROR, f"Tempo read error: {exc}")
        for cell in CELLS:
            rep.cell(variant, cell, err)
        return
    rep.info(f"{variant}: {root.hits} probe root trace(s) for run {win.run}"
             + (f", newest {root.trace_id} [{root.start}, {root.end}]" if root.trace_id else ""))
    if data is None:
        nodata = Obs(OBS_NODATA, f"no probe trace of {svc(variant)} for run {win.run}")
        for cell in CELLS:
            rep.cell(variant, cell, nodata)
        return
    spans = verify.parse_trace(data)
    cache._traces[verify.norm_trace(root.trace_id or "")] = spans  # the exemplar and record checks reuse it
    lay = layout(variant, spans, span_times(data))
    rep.cell(variant, "span", check_span(lay))
    rep.cell(variant, "per_call", check_per_call(lay))
    rep.cell(variant, "attempt", check_attempt(lay))
    rep.cell(variant, "failure", check_failure(lay))
    rep.info(f"{variant}: idle change stream: {lay.getmores_idle()} getMore span(s) after its aggregate "
             "(about one per await period, MG-D8; each is one call on the edge)")
    recs = read_records(b, win, variant)
    rep.cell(variant, "record", check_record(recs, lay))
    rep.cell(variant, "loki_tempo", check_loki_tempo(recs, cache, variant))
    mwin = metric_window(win, root)
    if mwin is None:
        early = Obs(verify.OBS_BLOCKED, f"verified too early: the probe ended at {root.end}; rerun after "
                                        f"{(root.end or 0) + FLUSH_AND_SCRAPE} (flush and scrape, {FLUSH_AND_SCRAPE}s)")
        for cell in METRIC_CELLS:
            rep.cell(variant, cell, early)
        return
    try:
        pairs = instances(b, mwin, variant)
    except QUERY_ERRORS as exc:
        err = Obs(OBS_ERROR, f"target_info unreadable: {exc}")
        rep.cell(variant, "histogram", err)
        rep.cell(variant, "exemplar", err)
    else:
        rep.cell(variant, "histogram", check_histogram(b, mwin, variant, pairs, lay))
        rep.cell(variant, "exemplar", check_exemplar(b, mwin, variant, pairs, cache, *flags))
    rep.cell(variant, "edge", check_edge(b, mwin, lay, conn, rep))
    for s in lay.all_db():
        node = node_of(s, conn)
        if node:
            nodes.setdefault(leg_of(variant), set()).add(node)
    if lay.pseudo:
        rep.info(f"{variant}: {len(lay.pseudo)} .NET transaction pseudo span(s) (INTERNAL, no db.system.name): "
                 f"no service-graph edge (MG-D7 item 3); gateway-wide expired edges "
                 f"over [{mwin.start}, {mwin.end}]: {expired_edges(b, mwin)} (all traffic, not only the probe)")


def verify_mongo(b, tempo: GuardedTempo, win: Window, variants: list[str], rep: MongoReport,
                 conn: Connector) -> None:
    exemplar_storage: bool | None = None
    flags_error = ""
    try:
        features = str(b.prom_status("flags").get("enable-feature", ""))
        exemplar_storage = "exemplar-storage" in [f.strip() for f in features.split(",")]
        rep.info(f"preflight prometheus enable-feature={features or '(none)'}")
    except QUERY_ERRORS as exc:
        flags_error = str(exc)
        rep.info(f"preflight Prometheus flags unreadable: {exc}")
    rep.info(f"service graph database_name_attributes {list(conn.attributes)} ({conn.source}); "
             f"expected nodes: {DATABASE} and {ADMIN} by db.namespace"
             + ("" if "db.namespace" in conn.attributes else " -- db.namespace is not listed: nodes change"))
    cache = verify.TraceCache(tempo)
    nodes: dict[str, set[str]] = {}
    for variant in variants:
        verify_variant(b, tempo, cache, win, variant, rep, conn, (exemplar_storage, flags_error), nodes)
    for leg in LEGS:
        if leg in nodes:
            rep.info(f"leg {leg}: database nodes of the probe spans {sorted(nodes[leg])}")
    if len(nodes) == len(LEGS):
        same = all(DATABASE in v for v in nodes.values())
        rep.info(f"both legs into node {DATABASE}: {'yes' if same else 'NO'}")


def _variants(text: str) -> list[str]:
    out = text.replace(",", " ").split()
    bad = [v for v in out if v not in VARIANTS]
    if bad or not out:
        raise argparse.ArgumentTypeError(f"unknown variant(s) {bad}; known: {' '.join(VARIANTS)}")
    return out


def add_parser(sub) -> None:
    """The ``mongo`` sub-command of verify.py."""
    p = sub.add_parser("mongo", help="MT7: check one MongoDB probe run (specs/mongodb-instrumentation MG-D8)")
    p.add_argument("--run", required=True, help="the probe run id (RUN of testing/k8s/mongo/probe.sh)")
    p.add_argument("--variants", type=_variants, default=list(VARIANTS),
                   help="variants <lang>-<leg> to check (default: all eight)")
    p.add_argument("--window", type=verify._duration, default=verify._duration(WINDOW_DEFAULT),
                   help=f"window (default {WINDOW_DEFAULT}); it must hold both legs' Jobs")
    p.add_argument("--settle", type=verify._duration, default=verify._duration(SETTLE_DEFAULT),
                   help=f"settle delay, at least {verify.MIN_SETTLE}s (default {SETTLE_DEFAULT})")
    p.add_argument("--expected", type=Path, default=EXPECTED,
                   help="expected cells (default testing/k8s/mongo/expected.json)")
    p.add_argument("--min-interval", type=float, default=MIN_INTERVAL_S,
                   help=f"seconds between two Tempo reads, at least {MIN_INTERVAL_S:g} (10 per minute)")


def default_reader(b, args: argparse.Namespace):
    import soakcount

    return soakcount.sp.Reader(b, args.context)


def default_guard(b, args: argparse.Namespace):
    """soakextras.TempoGuard over the cluster reader, at 60 / --min-interval reads per minute."""
    import soakextras

    return soakextras.TempoGuard(soakextras.Sources(default_reader(b, args)), 60.0 / args.min_interval)


def main_mongo(b, args: argparse.Namespace, now: int, guard=None, reader=None) -> int:
    if args.settle < verify.MIN_SETTLE:
        print(f"verify mongo: --settle must be at least {verify.MIN_SETTLE}s", file=sys.stderr)
        return 2
    if args.window <= 0:
        print("verify mongo: --window must be positive", file=sys.stderr)
        return 2
    if not math.isfinite(args.min_interval) or args.min_interval < MIN_INTERVAL_S:
        print(f"verify mongo: --min-interval must be a finite number of at least {MIN_INTERVAL_S:g}s "
              "(Tempo read budget)", file=sys.stderr)
        return 2
    try:
        expected = load_expected(args.expected)
    except (OSError, ValueError) as exc:
        print(f"verify mongo: {exc}", file=sys.stderr)
        return 2
    end = now - args.settle
    win = Window(run=args.run, start=end - args.window, end=end, now=now)
    rep = MongoReport(expected)
    rep.info(f"run {args.run}, variants {' '.join(args.variants)}, window [{win.start}, {win.end}] "
             f"({args.window}s, settle {args.settle}s)")
    global QUERY_ERRORS
    owner = sys.modules.get(type(b).__module__)
    extra = getattr(owner, "QueryError", None)
    if isinstance(extra, type) and issubclass(extra, Exception) and extra not in QUERY_ERRORS:
        QUERY_ERRORS = (*QUERY_ERRORS, extra)
    conn = read_connector(reader or default_reader(b, args))
    vmod = owner if hasattr(owner, "TRANSPORT_BACKOFF") else verify
    saved = vmod.TRANSPORT_BACKOFF
    vmod.TRANSPORT_BACKOFF = ()  # one attempt per guarded read: every attempt counts against the budget
    try:
        verify_mongo(b, GuardedTempo(guard or default_guard(b, args)), win, args.variants, rep, conn)
    finally:
        vmod.TRANSPORT_BACKOFF = saved
    rep.matrix(args.variants)
    return 1 if rep.failed() else 0
