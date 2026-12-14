"""``verify.py messaging``: the Kafka and RabbitMQ probe checks of specs/messaging-instrumentation
MX15 (design MQ-D22, requirements MQ19).

Read-only. ``testing/k8s/messaging/probe.sh`` runs one Job (one pod) per leg, one at a time:

  <lang>-<system>  containers producer, producer-off (sampler always_off), consumer and linkonly
                   of one language; services ``mq-<lang>-<system>-<role>``
  ring-<system>    one container per language, service ``mq-<lang>-<system>-ring``: go starts on
                   ``mq.<run>.ring.0``, dotnet relays 0->1, python 1->2, node 2->3, go consumes 3

Every resource carries ``otel_libs.run=<run>``. The probe contract (testing/k8s/messaging/CONTRACT.md;
the programs under testing/k8s/messaging/<lang>/, go/ext/otelkafka/kafkatest and
go/ext/otelrabbitmq/rabbitmqtest implement it), in short:

- the producer makes one trace: root ``mq.probe``, one ``mq.probe.step`` span (attribute
  ``probe.step``) per step, the helper's send spans under the step spans (``STEPS``);
- the consumer's default-mode process spans are children of those send spans (same trace), one per
  consumed message; the linkonly consumer's process spans start new traces with a link to their
  send span; the RabbitMQ consumer answers the ``rpc`` request with a reply publish to the
  default exchange, which the producer processes from its server-named queue;
- handler outcomes by message case: ``fail`` -> ``error.type`` ProbeHandlerError, ``unsampled``
  (sent by producer-off) -> ProbeUnsampledError, ``nack`` -> a deliberate nack (RabbitMQ),
  ``delayed`` -> the handler sleeps ``--delay`` seconds; send failures: Kafka MESSAGE_TOO_LARGE
  (``<prefix>.big``, max.message.bytes 1024), RabbitMQ not-found (an undeclared exchange) and
  channel-error (a publish on a channel the probe closed);
- sentinels (MQ18): the header ``x-probe-secret``, the payload, the Kafka key and the RabbitMQ
  user, password and vhost all carry ``parity-secret``; only the vhost may show, as
  ``otelhelper.rabbitmq.vhost.name`` on the queue-depth gauge (MQ-D18).

Cells per variant (``CELLS``; a cell that does not apply to a variant answers NA with its reason,
``not_applicable``):

  send            the producer's send spans per step: count, PRODUCER, scope, name, operation
                  name/type, destination, Kafka partition and offset, no message key, Unset except
                  the send failures (ERROR, empty description, the error.type above)
  process         one default-mode process span per consumed message: CONSUMER, child of its send
                  span and linked to it, name, Kafka consumer group, ERROR only on ``fail``
                  (ProbeHandlerError), RabbitMQ ``nack`` = settlement nack, requeue false, Unset
  linkonly        the two link-only process spans: a trace of their own, not a child of the send,
                  exactly one link, to their send span
  delayed         the delayed message's process span under its send span, lasting at least the
                  delay (its service-graph outcome is in ``edge``)
  server          ``server.address`` / ``server.port`` of every messaging span and metric series:
                  the bootstrap Service ``probe-kafka-bootstrap`` 9092 (never the advertised
                  listener ``broker.probe-kafka...``), ``probe-rabbitmq`` 5672
  acks0           Kafka acks 0: Unset and no ``kafka.offset`` (Node.js NA, owner ruling)
  rpc             RabbitMQ RPC reply: ``publish amq.default`` by the consumer under its process
                  span, and the producer's reply process span named ``process`` with
                  ``messaging.destination.name`` ``amq.gen-...`` and anonymous ``true`` (MX14)
  closed_channel  RabbitMQ: the publish on a closed channel is ERROR ``channel-error``
  record          Loki, selected by ``messaging_system_name`` + ``error_type``: exactly one ERROR
                  ProbeHandlerError record, at the ``fail`` process span (positive control), and no
                  other messaging record of the leg's services in the window (the nack, the send
                  failures and the delayed message write none: bounded-window absence)
  unsampled       the producer-off message (sampler always_off): exactly one ProbeUnsampledError
                  record with the sampled flag off, whose trace is not in Tempo, and no trace of
                  the producer-off service (.NET: the always_off producer -> consumer case)
  metrics         the four metrics of the leg's instances: exact counts per role and
                  ``error.type``, the 14 bucket bounds of both histograms, bounded labels, RabbitMQ
                  destinations templated (never ``amq.gen-`` or the composite name)
  exemplar        exemplars of both histograms resolve to a send / process span of the right
                  kind, scope and service (Node.js NA: no SDK exemplars)
  edge            the gateway connector's ``traces_service_graph_request_total`` per pair:
                  producer -> consumer +1 per timely message, producer -> linkonly +1 per message
                  (the connector correlates CONSUMER spans by links, MQ-D8), RabbitMQ consumer ->
                  producer +1 (the reply), the failed counter, connection_type messaging_system,
                  no other edge; the delayed message must not form one (expired; the gateway-wide
                  expired-edge delta is printed)
  span_metrics    the gateway span metrics of the leg's services exist, with STATUS_CODE_ERROR on
                  the failing span names; the dimensions found are recorded
  gauge           RabbitMQ ``otelhelper.rabbitmq.queue.messages``: the DLQ's last value = 3 =
                  ``rabbitmqctl list_queues messages_ready`` (``--queues-file``), the vhost
                  attribute, no point for the missing queue
  sentinel        MQ18: no ``parity-secret`` in any span value of the leg's traces, any Loki record
                  of its services, any series label of its instances, span metrics or edges,
                  except the gauge's vhost attribute
  ring_trace      ring legs: one trace per ring message, send -> process -> send ... across the
                  four languages (Go -> .NET -> Python -> Node.js -> Go), each process a child of
                  and linked to the previous send
  ring_edge       ring legs: each hop's edge +1 per ring message, nothing else between them

INFO lines record what MX15 records rather than judges: the gateway's service-graph store,
virtual nodes, span-metrics dimensions, tail-sampling and batch settings (read from the
``otel-gateway`` OpenTelemetryCollector), the Prometheus exemplar flag, and the Tempo
metrics-generator state (none on k8s01, testing/k8s/README.md: a parent-only backend would draw no
link-only edge, MQ-D8; it cannot be observed here).

The metric, edge and gauge cells use a window from 60 s before the producer's root span to its end
plus the delay, the linger and ``FLUSH_AND_SCRAPE``; before that they are BLOCKED. Tempo is read
through ``soakextras.TempoGuard`` (sequential, at most 10 reads per minute, one attempt per read).
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

import mongoprobe
import verify
from verify import OBS_BLOCKED, OBS_ERROR, OBS_FAIL, OBS_NODATA, OBS_PASS, Obs, Span

HERE = Path(__file__).resolve().parent
# Run as a script, verify.py's Backends raise __main__.QueryError; main_messaging adds it.
QUERY_ERRORS: tuple[type[Exception], ...] = (verify.QueryError,)
EXPECTED = HERE / "messaging" / "expected.json"

LANGS = ("go", "python", "node", "dotnet")
SYSTEMS = ("kafka", "rabbitmq")
RING_LANGS = ("go", "dotnet", "python", "node")  # the hop order
LEG_ROLES = ("producer", "producer-off", "consumer", "linkonly")
VARIANTS: dict[str, tuple[str, str]] = {f"{lang}-{system}": (lang, system) for system in SYSTEMS for lang in LANGS}
VARIANTS.update({f"ring-{system}": ("ring", system) for system in SYSTEMS})
CELLS = ("send", "process", "linkonly", "delayed", "server", "acks0", "rpc", "closed_channel", "record",
         "unsampled", "metrics", "exemplar", "edge", "span_metrics", "gauge", "sentinel", "ring_trace",
         "ring_edge")
RING_CELLS = frozenset({"ring_trace", "ring_edge", "server", "sentinel"})
KAFKA_ONLY = frozenset({"acks0"})
RABBITMQ_ONLY = frozenset({"rpc", "closed_channel", "gauge"})

ROOT_SPAN = "mq.probe"
STEP_SPAN = "mq.probe.step"
STEP_KEY = "probe.step"
RING_ROOT = "mq.probe.ring"
RING_KEY = "probe.ring.message"
SCOPE = {"kafka": "StaffOps.OtelHelper.Kafka", "rabbitmq": "StaffOps.OtelHelper.RabbitMQ"}
SEND_OP = {"kafka": "send", "rabbitmq": "publish"}
SERVER = {"kafka": ("probe-kafka-bootstrap", "9092"), "rabbitmq": ("probe-rabbitmq", "5672")}
ADVERTISED = "broker.probe-kafka"
SENTINEL = "parity-secret"
VHOST = "parity-secret-vhost"
VHOST_LABEL = "otelhelper_rabbitmq_vhost_name"
QUEUE_LABEL = "otelhelper_rabbitmq_queue_name"
HANDLER_ERROR = "ProbeHandlerError"
UNSAMPLED_ERROR = "ProbeUnsampledError"
DLQ_DEPTH = 3  # fail, nack and unsampled dead-letter into <prefix>.dlq

# Producer steps and their number of sends, in order (testing/k8s/messaging/probe.sh header).
STEPS: dict[str, tuple[tuple[str, int], ...]] = {
    "kafka": (("send", 3), ("fail", 1), ("acks0", 1), ("linkonly", 2), ("broker_error", 1), ("delayed", 1)),
    "rabbitmq": (("send", 3), ("fail", 1), ("nack", 1), ("rpc", 1), ("linkonly", 2), ("broker_error", 1),
                 ("closed_channel", 1), ("delayed", 1)),
}
# The steps whose messages the default-mode consumer processes (in the producer's trace).
CONSUMED = {"kafka": ("send", "fail", "acks0", "delayed"), "rabbitmq": ("send", "fail", "nack", "rpc", "delayed")}
# Send failures: step -> error.type.
SEND_ERRORS = {"kafka": {"broker_error": "MESSAGE_TOO_LARGE"},
               "rabbitmq": {"broker_error": "not-found", "closed_channel": "channel-error"}}
SETTLEMENT = "otelhelper.messaging.settlement"
REQUEUE = "otelhelper.messaging.requeue"

# Metric families as exported to Prometheus (OTel -> Prometheus names; counters with _total).
OP_DURATION = "messaging_client_operation_duration_seconds"
PROCESS_DURATION = "messaging_process_duration_seconds"
SENT = "messaging_client_sent_messages_total"
CONSUMED_MESSAGES = "messaging_client_consumed_messages_total"
GAUGE_RE = "otelhelper_rabbitmq_queue_messages.*"
BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1.0, 2.5, 5.0, 7.5, 10.0)
METRIC_LABELS = frozenset({
    "__name__", "job", "instance", "le", "otel_scope_name", "otel_scope_version", "otel_scope_schema_url",
    "messaging_system_name", "messaging_operation_name", "messaging_operation_type",
    "messaging_destination_name", "messaging_destination_template", "server_address", "server_port",
    "error_type", "messaging_consumer_group_name"})
# Label keys never allowed on a messaging point (unbounded or MQ-D14 "left off").
FORBIDDEN_LABEL = re.compile(r"^(network_|messaging_message_|messaging_kafka_|messaging_rabbitmq_|"
                             r"messaging_destination_partition|messaging_batch_|messaging_client_id)")
MAX_SERIES_PER_FAMILY = 16
EDGE_METRIC = "traces_service_graph_request_total"
FAILED_EDGE_METRIC = "traces_service_graph_request_failed_total"
EDGE_TYPE = "messaging_system"
SPAN_METRICS = "traces_span_metrics_calls_total"
GATEWAY_CR = ("opentelemetry", "otel-gateway")

SEARCH_LIMIT = 5
MAX_EXEMPLAR_TRACES = 3
MAX_PROBLEMS = 8
LOKI_LIMIT = 1000
WINDOW_DEFAULT = "90m"
SETTLE_DEFAULT = "2m"
DELAY_DEFAULT = 40
LINGER_S = 6
RING_MESSAGES_DEFAULT = 2
MIN_INTERVAL_S = 6.0  # 10 Tempo reads per minute at most
FLUSH_AND_SCRAPE = 150  # the connector's 60 s flush, a 30 s scrape and margin (as mongoprobe.py)


# ── names ──

def lang_of(variant: str) -> str:
    return VARIANTS[variant][0]


def system_of(variant: str) -> str:
    return VARIANTS[variant][1]


def is_ring(variant: str) -> bool:
    return lang_of(variant) == "ring"


def svc(variant: str, role: str) -> str:
    """mq-<lang>-<system>-<role>; for a ring variant ``role`` is the language."""
    if is_ring(variant):
        return f"mq-{role}-{system_of(variant)}-ring"
    return f"mq-{lang_of(variant)}-{system_of(variant)}-{role}"


def roles(variant: str) -> tuple[str, ...]:
    return RING_LANGS if is_ring(variant) else ("producer", "producer-off", "consumer", "linkonly")


def services(variant: str) -> list[str]:
    return [svc(variant, r) for r in roles(variant)]


def service_re(variant: str) -> str:
    """A regex over the variant's services (for Loki and Prometheus matchers)."""
    if is_ring(variant):
        return f"mq-({'|'.join(RING_LANGS)})-{system_of(variant)}-ring"
    # The leg's roles only: the ring leg's services (``mq-<lang>-<system>-ring``) share the prefix (mx15a: the
    # ring's dotnet->python hop was counted on the dotnet leg's edge cell).
    return f"mq-{lang_of(variant)}-{system_of(variant)}-(?:{'|'.join(LEG_ROLES)})"


def prefix(run: str, variant: str) -> str:
    return f"mq.{run}.{lang_of(variant)}"


def destination(run: str, variant: str, step: str) -> str:
    """The topic (Kafka) or queue / exchange (RabbitMQ) a step sends to."""
    p = prefix(run, variant)
    if step == "linkonly":
        return f"{p}.linkonly"
    if step == "broker_error":
        return f"{p}.big" if system_of(variant) == "kafka" else f"{p}.no-such-exchange"
    if step == "rpc":
        return f"{p}.rpc"
    return f"{p}.main"


def group(run: str, variant: str, role: str) -> str:
    return f"{prefix(run, variant)}.{role}"


# n/a slugs (expected.json) and their text (the report line).
NA_TEXT = {
    "ring-leg": "ring leg: checked on the language legs",
    "language-leg": "language leg: checked on the ring legs",
    "kafka-only": "Kafka only",
    "rabbitmq-only": "RabbitMQ only",
    "kafkajs-acks0-no-partition": "kafkajs acks 0 has no partition or offset: recorded difference (owner ruling, "
                                  "parity skip:kafkajs-acks0-no-partition)",
    "no-node-exemplars": "no Node.js SDK exemplars (MQ-D14, MQ19)",
}


def not_applicable(variant: str, cell: str) -> str | None:
    """The n/a slug of a cell that does not apply to a variant (``NA_TEXT``), or None."""
    system = system_of(variant)
    if is_ring(variant):
        return None if cell in RING_CELLS else "ring-leg"
    if cell in ("ring_trace", "ring_edge"):
        return "language-leg"
    if cell in KAFKA_ONLY and system != "kafka":
        return "kafka-only"
    if cell in RABBITMQ_ONLY and system != "rabbitmq":
        return "rabbitmq-only"
    if cell == "acks0" and lang_of(variant) == "node":
        return "kafkajs-acks0-no-partition"
    if cell == "exemplar" and lang_of(variant) == "node":
        return "no-node-exemplars"
    return None


def load_expected(path: Path = EXPECTED) -> dict[str, dict[str, dict[str, str]]]:
    return verify.load_expected(path, CELLS, tuple(VARIANTS))


def _cap(problems: list[str]) -> list[str]:
    if len(problems) <= MAX_PROBLEMS:
        return problems
    return problems[:MAX_PROBLEMS] + [f"... {len(problems) - MAX_PROBLEMS} more"]


def _result(detail: str, problems: list[str]) -> Obs:
    return verify._result(detail, _cap(problems))


def is_messaging(s: Span) -> bool:
    return s.scope in SCOPE.values() and bool(s.attrs.get("messaging.system.name"))


def root_query(variant: str, run: str, role: str, name: str | None = None) -> str:
    q = verify._quote
    tail = f" && name={q(name)}" if name else ""
    return f"{{resource.service.name={q(svc(variant, role))} && resource.otel_libs.run={q(run)}{tail}}}"


# ── the producer trace of a language leg ──

@dataclass
class Layout:
    variant: str
    run: str
    root: Span | None = None
    steps: dict[str, Span] = field(default_factory=dict)
    # step -> the producer's send spans under it, in start order
    sends: dict[str, list[Span]] = field(default_factory=dict)
    # send span id -> the consumer's default-mode process spans that are its children
    procs: dict[str, list[Span]] = field(default_factory=dict)
    reply_sends: list[Span] = field(default_factory=list)  # consumer-service PRODUCER spans (rpc reply)
    reply_procs: list[Span] = field(default_factory=list)  # producer-service CONSUMER spans (rpc reply)
    outside: list[Span] = field(default_factory=list)
    linkonly: list[Span] = field(default_factory=list)  # from the linkonly traces
    problems: list[str] = field(default_factory=list)
    times: dict[str, tuple[int, int]] = field(default_factory=dict)
    spans: list[Span] = field(default_factory=list)

    @property
    def system(self) -> str:
        return system_of(self.variant)

    def step_of(self, send: Span) -> str | None:
        return next((st for st, spans in self.sends.items() if send in spans), None)

    def all_sends(self) -> list[Span]:
        return [s for spans in self.sends.values() for s in spans]

    def all_procs(self) -> list[Span]:
        return [p for spans in self.procs.values() for p in spans]

    def messaging(self) -> list[Span]:
        return (self.all_sends() + self.all_procs() + self.reply_sends + self.reply_procs + self.outside
                + self.linkonly)

    def duration_s(self, s: Span) -> float | None:
        start, end = self.times.get(s.span_id, (0, 0))
        return (end - start) / 1e9 if end and start else None


def layout(variant: str, run: str, spans: list[Span], times: dict[str, tuple[int, int]] | None = None) -> Layout:
    system = system_of(variant)
    prod, cons = svc(variant, "producer"), svc(variant, "consumer")
    out = Layout(variant, run, times=times or {}, spans=spans)
    mine = [s for s in spans if s.service == prod]
    roots = [s for s in mine if s.name == ROOT_SPAN]
    if len(roots) != 1:
        out.problems.append(f"{len(roots)} root spans {ROOT_SPAN!r} of {prod} (want 1)")
    out.root = roots[0] if roots else None
    names = tuple(n for n, _ in STEPS[system])
    out.steps = mongoprobe._single([s for s in mine if s.name == STEP_SPAN], STEP_KEY, names, "step", out.problems)
    by_id = {s.span_id: s for s in spans}
    msg = sorted((s for s in spans if is_messaging(s)), key=lambda x: x.start_ns)
    send_ids: dict[str, Span] = {}
    for s in msg:
        if s.service == prod and s.kind == "producer":
            step = next((n for n, st in out.steps.items() if s.parent_id == st.span_id), None)
            if step is None:
                out.outside.append(s)
            else:
                out.sends.setdefault(step, []).append(s)
                send_ids[s.span_id] = s
    for s in msg:
        if s.service == cons and s.kind == "consumer" and s.parent_id in send_ids:
            out.procs.setdefault(s.parent_id, []).append(s)
        elif s.service == cons and s.kind == "producer":
            out.reply_sends.append(s)
        elif s.service == prod and s.kind == "consumer":
            out.reply_procs.append(s)
        elif s.span_id not in send_ids:
            out.outside.append(s)
    del by_id
    return out


def _status_problems(where: str, s: Span, error_type: str | None) -> list[str]:
    """ERROR with an empty description and ``error_type``, or Unset without error.type."""
    out = []
    if error_type is None:
        if s.status != "unset":
            out.append(f"{where}: status {s.status} (want unset)")
        if s.attrs.get("error.type"):
            out.append(f"{where}: error.type={s.attrs['error.type']!r} on a span that did not fail")
    else:
        if s.status != "error":
            out.append(f"{where}: status {s.status} (want error)")
        if s.attrs.get("error.type") != error_type:
            out.append(f"{where}: error.type={s.attrs.get('error.type')!r} (want {error_type!r})")
        if s.message:
            out.append(f"{where}: a status description (MQ-D11: none; no broker text on spans)")
    if s.detail_keys():
        out.append(f"{where}: exception detail on the span {s.detail_keys()} (ADR-016)")
    return out


def _common(where: str, s: Span, system: str, op: str, op_type: str) -> list[str]:
    out = []
    if s.scope != SCOPE[system]:
        out.append(f"{where}: scope {s.scope!r} (want {SCOPE[system]!r})")
    want = {"messaging.system.name": system, "messaging.operation.name": op, "messaging.operation.type": op_type}
    for key, value in want.items():
        if s.attrs.get(key) != value:
            out.append(f"{where}: {key}={s.attrs.get(key)!r} (want {value!r})")
    return out


def check_send(lay: Layout) -> Obs:
    system, run, v = lay.system, lay.run, lay.variant
    problems = list(lay.problems)
    counts = []
    for step, n in STEPS[system]:
        spans = lay.sends.get(step, [])
        counts.append(f"{step}={len(spans)}")
        if len(spans) != n:
            problems.append(f"{step}: {len(spans)} send spans (want {n})")
        dest = destination(run, v, step)
        for s in spans:
            where = f"{step} send"
            problems += _common(where, s, system, SEND_OP[system], "send")
            if s.name != f"{SEND_OP[system]} {dest}":
                problems.append(f"{where}: name {s.name!r} (want {SEND_OP[system] + ' ' + dest!r})")
            name = s.attrs.get("messaging.destination.name", "")
            if (system == "kafka" and name != dest) or (system == "rabbitmq" and dest not in name):
                problems.append(f"{where}: messaging.destination.name={name!r} (want {dest!r}"
                                f"{'' if system == 'kafka' else ' in it'})")
            problems += _status_problems(where, s, SEND_ERRORS[system].get(step))
            if system == "kafka":
                if any(k.startswith("messaging.kafka.message.key") for k in s.attrs):
                    problems.append(f"{where}: a message key attribute (MQ-D15: off by default)")
                if step not in SEND_ERRORS[system] and step != "acks0":
                    for key in ("messaging.destination.partition.id", "kafka.offset"):
                        if not s.attrs.get(key):
                            problems.append(f"{where}: no {key} after the ack")
    if lay.outside:
        problems.append(f"{len(lay.outside)} messaging span(s) outside the steps "
                        f"{sorted({(s.service, s.name) for s in lay.outside})[:3]}")
    return _result(f"sends {' '.join(counts)}", problems)


def check_process(lay: Layout) -> Obs:
    system, run, v = lay.system, lay.run, lay.variant
    problems = list(lay.problems)
    counts = []
    for step, n in STEPS[system]:
        for s in lay.sends.get(step, []):
            procs = lay.procs.get(s.span_id, [])
            want = 1 if step in CONSUMED[system] else 0
            if len(procs) != want:
                problems.append(f"{step}: {len(procs)} process span(s) under a send (want {want})")
            for p in procs:
                where = f"{step} process"
                counts.append(step)
                problems += _common(where, p, system, "process", "process")
                dest = destination(run, v, step)
                if p.name != f"process {dest}":
                    problems.append(f"{where}: name {p.name!r} (want {'process ' + dest!r})")
                if (p.trace_id, s.span_id) not in p.links:
                    problems.append(f"{where}: no link to its send span (MQ-D8: parent + link)")
                if system == "kafka":
                    got = p.attrs.get("messaging.consumer.group.name")
                    if got != group(run, v, "consumer"):
                        problems.append(f"{where}: messaging.consumer.group.name={got!r} "
                                        f"(want {group(run, v, 'consumer')!r})")
                problems += _status_problems(where, p, HANDLER_ERROR if step == "fail" else None)
                if step == "nack":
                    if p.attrs.get(SETTLEMENT) != "nack" or p.attrs.get(REQUEUE) != "false":
                        problems.append(f"{where}: {SETTLEMENT}={p.attrs.get(SETTLEMENT)!r} "
                                        f"{REQUEUE}={p.attrs.get(REQUEUE)!r} (want nack, false; MQ-D12)")
                elif p.attrs.get(SETTLEMENT):
                    problems.append(f"{where}: {SETTLEMENT}={p.attrs[SETTLEMENT]!r} on a span the handler did "
                                    "not settle inside")
    return _result(f"process spans {len(counts)} ({' '.join(sorted(set(counts)))})", problems)


def check_linkonly(lay: Layout, search_error: str = "") -> Obs:
    if search_error:
        return Obs(OBS_ERROR, f"Tempo read error: {search_error}")
    system, run, v = lay.system, lay.run, lay.variant
    sends = lay.sends.get("linkonly", [])
    problems = []
    if not lay.linkonly:
        return Obs(OBS_NODATA if not sends else OBS_FAIL,
                   f"no link-only process span of {svc(v, 'linkonly')} for run {run}")
    matched = set()
    dest = destination(run, v, "linkonly")
    for p in lay.linkonly:
        where = "linkonly process"
        problems += _common(where, p, system, "process", "process")
        if p.name != f"process {dest}":
            problems.append(f"{where}: name {p.name!r} (want {'process ' + dest!r})")
        if lay.root is not None and p.trace_id == lay.root.trace_id:
            problems.append(f"{where}: in the producer's trace (link-only starts its own trace)")
        if any(p.parent_id == s.span_id for s in sends):
            problems.append(f"{where}: child of its send span (link-only: parent = ambient or root)")
        targets = [(t, sid) for t, sid in p.links if any(s.span_id == sid for s in sends)]
        if len(p.links) != 1 or len(targets) != 1:
            problems.append(f"{where}: {len(p.links)} link(s), {len(targets)} to a linkonly send (want exactly 1)")
        matched.update(sid for _, sid in targets)
        if system == "kafka" and p.attrs.get("messaging.consumer.group.name") != group(run, v, "linkonly"):
            problems.append(f"{where}: messaging.consumer.group.name={p.attrs.get('messaging.consumer.group.name')!r}")
        problems += _status_problems(where, p, None)
    if len(lay.linkonly) != len(sends) or len(matched) != len(sends):
        problems.append(f"{len(lay.linkonly)} link-only process spans linked to {len(matched)} of "
                        f"{len(sends)} linkonly sends (want one each)")
    return _result(f"link-only process spans {len(lay.linkonly)}, linked sends {len(matched)}/{len(sends)}",
                   problems)


def check_delayed(lay: Layout, delay: int) -> Obs:
    sends = lay.sends.get("delayed", [])
    if not sends:
        return Obs(OBS_NODATA if lay.root is None else OBS_FAIL, "no delayed send span")
    procs = lay.procs.get(sends[0].span_id, [])
    if len(procs) != 1:
        return _result("delayed message", [f"{len(procs)} process spans under the delayed send (want 1)"])
    d = lay.duration_s(procs[0])
    problems = []
    if d is None:
        problems.append("the process span's duration is unknown")
    elif d < delay * 0.9:
        problems.append(f"the process span lasted {d:.1f}s (want at least the {delay}s delay)")
    shown = "?" if d is None else f"{d:.1f}s"
    return _result(f"delayed process span under its send, {shown} (delay {delay}s)", problems)


def check_server(spans: list[Span], system: str, series: list[dict] | None = None) -> Obs:
    host, port = SERVER[system]
    problems = []
    for s in spans:
        a, p = s.attrs.get("server.address"), s.attrs.get("server.port")
        if a != host or p != port:
            why = " (the advertised listener)" if a and ADVERTISED in a else ""
            problems.append(f"{s.service} {s.name}: server.address={a!r}{why} server.port={p!r} (want {host}:{port})")
    seen = set()
    for m in series or []:
        a, p = m.get("server_address"), m.get("server_port")
        if (a, p) != (host, port) and (a, p) not in seen:
            seen.add((a, p))
            problems.append(f"series {m.get('__name__')}: server_address={a!r} server_port={p!r}")
    if not spans:
        return Obs(OBS_NODATA, "no messaging span")
    return _result(f"{len(spans)} spans, {len(series or [])} series at {host}:{port}", problems)


def check_acks0(lay: Layout) -> Obs:
    spans = lay.sends.get("acks0", [])
    if not spans:
        return Obs(OBS_NODATA if lay.root is None else OBS_FAIL, "no acks0 send span")
    problems = []
    for s in spans:
        if s.attrs.get("kafka.offset"):
            problems.append(f"kafka.offset={s.attrs['kafka.offset']!r} under acks 0 (want none)")
        problems += _status_problems("acks0 send", s, None)
    return _result(f"acks0 send: offset {'absent' if not problems else 'present'}", problems)


def check_rpc(lay: Layout, series: list[dict] | None = None) -> Obs:
    requests = lay.sends.get("rpc", [])
    if not requests:
        return Obs(OBS_NODATA if lay.root is None else OBS_FAIL, "no rpc request send span")
    problems = []
    procs = lay.procs.get(requests[0].span_id, [])
    replies = [r for r in lay.reply_sends if any(r.parent_id == p.span_id for p in procs)]
    if len(replies) != 1 or len(lay.reply_sends) != 1:
        problems.append(f"{len(replies)} reply publish(es) under the rpc process span, "
                        f"{len(lay.reply_sends)} consumer publishes in all (want 1)")
    for r in replies:
        problems += _common("reply publish", r, "rabbitmq", "publish", "send")
        if r.name != "publish amq.default":
            problems.append(f"reply publish: name {r.name!r} (want 'publish amq.default': amq.gen- keeps amq.default)")
        problems += _status_problems("reply publish", r, None)
    got = [p for p in lay.reply_procs if any(p.parent_id == r.span_id for r in replies)]
    if len(got) != 1 or len(lay.reply_procs) != 1:
        problems.append(f"{len(got)} reply process span(s) under the reply publish, {len(lay.reply_procs)} "
                        "producer process spans in all (want 1)")
    name = ""
    for p in got:
        name = p.attrs.get("messaging.destination.name", "")
        if p.name != "process":
            problems.append(f"reply process: name {p.name!r} (want 'process': anonymous queue)")
        if not name.startswith("amq.gen-"):
            problems.append(f"reply process: messaging.destination.name={name!r} (want amq.gen-..., MX14 H1)")
        if p.attrs.get("messaging.destination.anonymous") != "true":
            problems.append("reply process: messaging.destination.anonymous is not true")
        problems += _status_problems("reply process", p, None)
    for m in series or []:
        if m.get("messaging_operation_name") == "process" and "amq.gen-" in (
                m.get("messaging_destination_template", "") + m.get("messaging_destination_name", "")):
            problems.append("a process series carries the amq.gen- queue (want amq.default)")
            break
    shown = "amq.gen-..." if name.startswith("amq.gen-") else repr(name)
    return _result(f"request -> process -> publish amq.default -> process ({shown})", problems)


def check_closed_channel(lay: Layout) -> Obs:
    spans = lay.sends.get("closed_channel", [])
    if not spans:
        return Obs(OBS_NODATA if lay.root is None else OBS_FAIL, "no closed_channel send span")
    problems = []
    for s in spans:
        problems += _status_problems("closed_channel publish", s, "channel-error")
    return _result(f"publish on a closed channel: {spans[0].status} {spans[0].attrs.get('error.type')!r}", problems)


# ── Loki ──

@dataclass
class Records:
    lines: list[tuple[dict, str]] = field(default_factory=list)
    error: str = ""

    def messaging(self) -> list[tuple[dict, str]]:
        return [(lb, ln) for lb, ln in self.lines if lb.get("messaging_system_name")]


def read_records(b, variant: str, start: int, end: int) -> Records:
    q = f"{{service_name=~{verify._quote(service_re(variant))}}}"
    try:
        return Records(lines=b.loki_lines(q, start, end, limit=LOKI_LIMIT))
    except QUERY_ERRORS as exc:
        return Records(error=str(exc))


def _of_run(labels: dict, run: str) -> bool:
    got = labels.get("otel_libs_run")
    return got is None or got == run


def check_record(recs: Records, lay: Layout) -> Obs:
    if recs.error:
        return Obs(OBS_ERROR, f"query error: {recs.error}")
    system = lay.system
    fail = [p for s in lay.sends.get("fail", []) for p in lay.procs.get(s.span_id, [])]
    if not fail or lay.root is None:
        return Obs(OBS_NODATA, "no fail process span to correlate")
    mine = [(lb, ln) for lb, ln in recs.messaging() if _of_run(lb, lay.run)]
    problems = []
    handler = [(lb, ln) for lb, ln in mine
               if lb.get("messaging_system_name") == system and lb.get("error_type") == HANDLER_ERROR]
    at_fail = [lb for lb, _ in handler if verify.norm_trace(lb.get("trace_id", "")) == fail[0].trace_id
               and verify.norm_span(lb.get("span_id", "")) == fail[0].span_id]
    if len(handler) != 1 or len(at_fail) != 1:
        problems.append(f"{len(handler)} {HANDLER_ERROR} records, {len(at_fail)} at the fail process span (want 1, "
                        "the positive control)")
    for lb in at_fail:
        if verify.severity_number(lb) < 17:
            problems.append(f"the {HANDLER_ERROR} record has severity {verify.severity_number(lb)} (want ERROR)")
        if lb.get("service_name") not in (None, svc(lay.variant, "consumer")):
            problems.append(f"the {HANDLER_ERROR} record is under service {lb.get('service_name')!r}")
    other = [lb for lb, _ in mine if lb.get("error_type") not in (HANDLER_ERROR, UNSAMPLED_ERROR)]
    if other:
        kinds = sorted({f"{lb.get('service_name', '?')}:{lb.get('error_type', '-')}" for lb in other})
        problems.append(f"{len(other)} other messaging record(s) {kinds[:4]} (want none: nack, send failures and "
                        "the delayed message write no record)")
    return _result(f"{HANDLER_ERROR} records {len(handler)} (at the span {len(at_fail)}); other messaging records "
                   f"{len(other)}; window holds {len(mine)} messaging records", problems)


def check_unsampled(recs: Records, lay: Layout, cache: verify.TraceCache, tempo, run: str,
                    start: int, end: int) -> Obs:
    if recs.error:
        return Obs(OBS_ERROR, f"query error: {recs.error}")
    system = lay.system
    got = [lb for lb, _ in recs.messaging() if _of_run(lb, run) and lb.get("messaging_system_name") == system
           and lb.get("error_type") == UNSAMPLED_ERROR]
    if not got:
        return Obs(OBS_FAIL if lay.root is not None else OBS_NODATA,
                   f"no {UNSAMPLED_ERROR} record of {svc(lay.variant, 'consumer')} (records are written sampled "
                   "or not, MQ-D11)")
    problems = []
    if len(got) != 1:
        problems.append(f"{len(got)} {UNSAMPLED_ERROR} records (want 1)")
    lb = got[0]
    tid = verify.norm_trace(lb.get("trace_id", ""))
    # Loki keeps the OTLP flags only when non-zero (k8s01 run mx15a): an absent flags field is unsampled here.
    if str(lb.get("flags", "")).strip() and verify.sampled(lb):
        problems.append("the record's sampled flag is on (the always_off producer's decision did not reach "
                        "the consumer)")
    if not tid:
        problems.append("the record has no trace_id")
    elif lay.root is not None and tid == lay.root.trace_id:
        problems.append("the record is in the producer's sampled trace")
    try:
        in_tempo = bool(tid) and cache.get(tid) is not None
        hits = tempo.tempo_search(root_query(lay.variant, run, "producer-off"), start, end, SEARCH_LIMIT) or []
    except (*QUERY_ERRORS, TempoReadError) as exc:
        return Obs(OBS_ERROR, f"Tempo read error: {exc}")
    if in_tempo:
        problems.append("the unsampled record's trace is in Tempo")
    if hits:
        problems.append(f"{len(hits)} trace(s) of {svc(lay.variant, 'producer-off')} in Tempo (sampler always_off)")
    return _result(f"{len(got)} {UNSAMPLED_ERROR} record(s), sampled flag "
                   f"{'on' if verify.sampled(lb) else 'off'}, trace in Tempo {'yes' if in_tempo else 'no'}, "
                   f"producer-off traces {len(hits)}", problems)


# ── metrics ──

@dataclass
class Window:
    run: str
    start: int
    end: int
    now: int

    @property
    def seconds(self) -> int:
        return max(self.end - self.start, 1)


def instances(b, win: Window, variant: str) -> dict[str, set[tuple[str, str]]]:
    """{role: {(job, instance)}} of the variant's target_info series for the run."""
    q = (f"last_over_time(target_info{{otel_libs_run={verify._quote(win.run)},"
         f"service_name=~{verify._quote(service_re(variant))}}}[{win.seconds}s])")
    by_service = {svc(variant, r): r for r in roles(variant)}
    out: dict[str, set[tuple[str, str]]] = {}
    for series in b.prom_query(q, win.end):
        m = series.get("metric") or {}
        role = by_service.get(m.get("service_name", ""))
        if role and m.get("instance"):
            out.setdefault(role, set()).add((m.get("job", ""), m["instance"]))
    return out


def all_pairs(pairs: dict[str, set[tuple[str, str]]]) -> set[tuple[str, str]]:
    return {p for ps in pairs.values() for p in ps}


def read_series(b, win: Window, pairs: dict[str, set[tuple[str, str]]]) -> list[dict]:
    """Every messaging and gauge series (label sets) of the instances in the window."""
    flat = all_pairs(pairs)
    if not flat:
        return []
    match = (f"{{__name__=~{verify._quote('messaging_.*|' + GAUGE_RE)},"
             f"{verify._instance_matcher(flat)}}}")
    return b.prom_series(match, win.start, win.end)


def role_of(series: dict, pairs: dict[str, set[tuple[str, str]]]) -> str | None:
    key = (series.get("job", ""), series.get("instance", ""))
    return next((r for r, ps in pairs.items() if key in ps or any(i == key[1] for _, i in ps)), None)


def want_counts(system: str) -> dict[tuple[str, str, str], int]:
    """{(role, family, error.type or ""): points} of a passing language leg."""
    w: dict[tuple[str, str, str], int] = {}

    def add(role: str, family: str, err: str, n: int) -> None:
        w[(role, family, err)] = w.get((role, family, err), 0) + n

    sends_ok = sum(n for step, n in STEPS[system] if step not in SEND_ERRORS[system])
    for family in (SENT, OP_DURATION):
        add("producer", family, "", sends_ok)
        for err in SEND_ERRORS[system].values():
            add("producer", family, err, 1)
        add("producer-off", family, "", 1)
    consumed_ok = sum(n for step, n in STEPS[system] if step in CONSUMED[system] and step != "fail")
    add("consumer", CONSUMED_MESSAGES, "", consumed_ok + 2)  # + fail + unsampled (no error.type on consumed)
    add("consumer", PROCESS_DURATION, "", consumed_ok)
    add("consumer", PROCESS_DURATION, HANDLER_ERROR, 1)
    add("consumer", PROCESS_DURATION, UNSAMPLED_ERROR, 1)
    add("linkonly", CONSUMED_MESSAGES, "", 2)
    add("linkonly", PROCESS_DURATION, "", 2)
    if system == "rabbitmq":  # the rpc reply: sent by the consumer, processed by the producer
        add("consumer", SENT, "", 1)
        add("consumer", OP_DURATION, "", 1)
        add("producer", CONSUMED_MESSAGES, "", 1)
        add("producer", PROCESS_DURATION, "", 1)
    return w


def _family(name: str) -> str | None:
    for fam in (OP_DURATION, PROCESS_DURATION):
        if name in (f"{fam}_count", f"{fam}_bucket", f"{fam}_sum"):
            return fam
    for fam in (SENT, CONSUMED_MESSAGES):
        if name in (fam, fam.removesuffix("_total")):
            return fam
    return None


def read_counts(b, win: Window, pairs: dict[str, set[tuple[str, str]]]) -> dict[tuple[str, str, str], float]:
    flat = all_pairs(pairs)
    out: dict[tuple[str, str, str], float] = {}
    if not flat:
        return out
    m = verify._instance_matcher(flat)
    for fam, metric in ((OP_DURATION, f"{OP_DURATION}_count"), (PROCESS_DURATION, f"{PROCESS_DURATION}_count"),
                        (SENT, SENT), (CONSUMED_MESSAGES, CONSUMED_MESSAGES)):
        for series in b.prom_query(f"max_over_time({metric}{{{m}}}[{win.seconds}s])", win.end):
            labels = series.get("metric") or {}
            role = role_of(labels, pairs) or "?"
            key = (role, fam, labels.get("error_type", ""))
            out[key] = out.get(key, 0.0) + float(series["value"][1])
    return out


def check_metrics(series: list[dict], counts: dict[tuple[str, str, str], float], system: str,
                  pairs: dict[str, set[tuple[str, str]]]) -> Obs:
    if not series:
        return Obs(OBS_NODATA, "no messaging series of the leg's instances")
    problems = []
    names = {m.get("__name__", "") for m in series}
    for fam in (OP_DURATION, PROCESS_DURATION, SENT, CONSUMED_MESSAGES):
        if not any(_family(n) == fam for n in names):
            problems.append(f"family {fam} absent")
    per_family: dict[str, set[tuple]] = {}
    for m in series:
        name = m.get("__name__", "")
        fam = _family(name)
        if fam is None:
            continue
        bad = sorted(k for k in m if FORBIDDEN_LABEL.match(k))
        if bad:
            problems.append(f"{name}: unbounded labels {bad}")
        unknown = sorted(k for k in m if k not in METRIC_LABELS and not FORBIDDEN_LABEL.match(k)
                         and k.startswith(("messaging_", "otelhelper_", "rabbitmq_", "kafka_")))
        if unknown:
            problems.append(f"{name}: labels outside MQ-D14 {unknown}")
        if m.get("otel_scope_name") not in (None, SCOPE[system]):
            problems.append(f"{name}: scope {m.get('otel_scope_name')!r}")
        dest = m.get("messaging_destination_template", "") + m.get("messaging_destination_name", "")
        if system == "rabbitmq" and ("amq.gen-" in dest or ":" in dest):
            problems.append(f"{name}: destination {dest!r} is not a template (MQ-D14)")
        key = tuple(sorted((k, v) for k, v in m.items() if k not in ("le", "__name__")))
        per_family.setdefault(fam, set()).add(key)
    for fam, keys in per_family.items():
        if len(keys) > MAX_SERIES_PER_FAMILY:
            problems.append(f"{fam}: {len(keys)} series (bound {MAX_SERIES_PER_FAMILY})")
    for fam in (OP_DURATION, PROCESS_DURATION):
        les = {m.get("le") for m in series if m.get("__name__") == f"{fam}_bucket" and m.get("le")}
        problems += bucket_problems(fam, les)
    want = want_counts(system)
    for key in sorted(set(want) | {k for k in counts if k[0] in pairs}):
        if not math.isclose(counts.get(key, 0.0), want.get(key, 0)):
            role, fam, err = key
            problems.append(f"{role} {fam} error_type={err or '-'}: {counts.get(key, 0.0):g} (want {want.get(key, 0)})")
    shown = " ".join(f"{r}/{f.removeprefix('messaging_')}/{e or 'ok'}={v:g}" for (r, f, e), v in sorted(counts.items()))
    return _result(f"{len(series)} series; {shown}", problems)


def bucket_problems(fam: str, les: set) -> list[str]:
    if not les:
        return [f"{fam}: no bucket series"]
    got = []
    for le in les:
        try:
            got.append(float(le))
        except (TypeError, ValueError):
            return [f"{fam}: bucket bound {le!r} is not a number"]
    finite = sorted(x for x in got if math.isfinite(x))
    if len(finite) != len(BUCKETS) or not all(math.isclose(a, b) for a, b in zip(finite, BUCKETS)) \
            or not any(math.isinf(x) for x in got):
        return [f"{fam}: bucket bounds {finite} (+Inf {'yes' if any(math.isinf(x) for x in got) else 'no'}), "
                f"want the 14 of MQ-D14"]
    return []


def check_exemplar(b, win: Window, variant: str, pairs: dict[str, set[tuple[str, str]]], cache: verify.TraceCache,
                   exemplar_storage: bool | None, flags_error: str) -> Obs:
    if flags_error:
        return Obs(OBS_BLOCKED, f"Prometheus flags unreadable: {flags_error}")
    if exemplar_storage is False:
        return Obs(OBS_BLOCKED, "exemplar-storage absent from the Prometheus flags")
    system = system_of(variant)
    plan = ((f"{OP_DURATION}_bucket", "producer", "producer"), (f"{PROCESS_DURATION}_bucket", "consumer", "consumer"))
    total, tried, resolved, problems = 0, 0, 0, []
    exists = False
    for metric, role, kind in plan:
        ps = pairs.get(role, set())
        if not ps:
            problems.append(f"no target_info instance of {svc(variant, role)}")
            continue
        matcher = f"{metric}{{{verify._instance_matcher(ps)}}}"
        try:
            data = b.prom_exemplars(matcher, win.start, win.end)
            if not data:
                exists = exists or bool(b.prom_series(matcher, win.start, win.end))
        except QUERY_ERRORS as exc:
            return Obs(OBS_ERROR, f"query error: {exc}")
        refs: dict[str, set[str]] = {}
        for series in data:
            exists = True
            for ex in series.get("exemplars") or []:
                labels = ex.get("labels") or {}
                tid = verify.norm_trace(labels.get("trace_id", "") or labels.get("traceID", ""))
                sid = verify.norm_span(labels.get("span_id", "") or labels.get("spanID", ""))
                if tid and sid:
                    total += 1
                    refs.setdefault(tid, set()).add(sid)
        check = [(t, s) for t in sorted(refs)[:MAX_EXEMPLAR_TRACES] for s in sorted(refs[t])]
        if not check:
            continue
        try:
            _, misses, _ = cache.resolve(check)
        except (*QUERY_ERRORS, TempoReadError) as exc:
            return Obs(OBS_ERROR, f"Tempo read error: {exc}")
        tried += len(check)
        resolved += len(check) - len(misses)
        if misses:
            problems.append(f"{metric}: {len(misses)} exemplar (trace, span) pairs do not resolve")
        for t, s in check:
            if (t, s) in misses:
                continue
            span = next((x for x in cache.get(t) or [] if x.span_id == s), None)
            if span is None or span.kind != kind or span.scope != SCOPE[system] or span.service not in services(variant):
                problems.append(f"{metric}: an exemplar names {span.name if span else '?'} ({span.kind if span else '?'}),"
                                f" not a {kind} span of the leg")
                break
    if total == 0:
        obs = Obs(OBS_NODATA, f"0 exemplars on the two histograms (series {'present' if exists else 'absent'})",
                  series=exists)
        return obs
    obs = _result(f"{total} exemplars; {resolved}/{tried} resolve to the leg's send/process spans", problems)
    obs.series = True
    return obs


def check_gauge(b, win: Window, variant: str, pairs: dict[str, set[tuple[str, str]]], queues: dict | None,
                queues_error: str = "") -> Obs:
    ps = pairs.get("consumer", set())
    if not ps:
        return Obs(OBS_NODATA, f"no target_info instance of {svc(variant, 'consumer')}")
    try:
        vec = b.prom_query(f"last_over_time({{__name__=~{verify._quote(GAUGE_RE)},"
                           f"{verify._instance_matcher(ps)}}}[{win.seconds}s])", win.end)
    except QUERY_ERRORS as exc:
        return Obs(OBS_ERROR, f"query error: {exc}")
    p = prefix(win.run, variant)
    dlq, missing = f"{p}.dlq", f"{p}.missing"
    problems = []
    points = {(s.get("metric") or {}).get(QUEUE_LABEL, ""): s for s in vec}
    if missing in points:
        problems.append(f"a point for the missing queue {missing} (want none)")
    unknown = sorted(set(points) - {dlq, missing})
    if unknown:
        problems.append(f"points for other queues {unknown}")
    if dlq not in points:
        return _result(f"no point for {dlq}", problems + [f"no point for {dlq}"])
    m = points[dlq].get("metric") or {}
    value = float(points[dlq]["value"][1])
    if m.get(VHOST_LABEL) != VHOST:
        problems.append(f"{VHOST_LABEL}={m.get(VHOST_LABEL)!r} (want the probe vhost)")
    if not math.isclose(value, DLQ_DEPTH):
        problems.append(f"{dlq}: last value {value:g} (want {DLQ_DEPTH}: fail, nack, unsampled)")
    if queues_error:
        return Obs(OBS_BLOCKED, f"last value {value:g}; rabbitmqctl snapshot unreadable: {queues_error}")
    if queues is None:
        return Obs(OBS_BLOCKED, f"last value {value:g}; no rabbitmqctl snapshot (--queues-file, written by "
                                "testing/k8s/messaging/probe.sh run)")
    ready = queues.get(dlq)
    if ready is None:
        problems.append(f"{dlq} is not in the rabbitmqctl snapshot")
    elif not math.isclose(value, ready):
        problems.append(f"{dlq}: gauge {value:g} != messages_ready {ready}")
    return _result(f"{dlq} gauge {value:g}, messages_ready {ready}; {missing}: no point", problems)


def load_queues(path: Path | None) -> tuple[dict[str, int] | None, str]:
    """{queue: messages_ready} of a ``rabbitmqctl list_queues name messages_ready --formatter json`` file."""
    if path is None:
        return None, ""
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
        return {str(r["name"]): int(r["messages_ready"]) for r in rows}, ""
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return None, f"{type(exc).__name__}: {exc}"


# ── service graph and span metrics ──

def edges(b, win: Window, variant: str, metric: str = EDGE_METRIC) -> dict[tuple[str, str, str], float]:
    q = f"{metric}{{client=~{verify._quote(service_re(variant))}}}"
    out: dict[tuple[str, str, str], float] = {}
    for series in b.prom_query_range(q, win.start, win.end, verify.STEP):
        m = series.get("metric") or {}
        key = (m.get("client", ""), m.get("server", ""), m.get("connection_type", ""))
        out[key] = out.get(key, 0.0) + verify.series_increase(series.get("values") or [], win.start)
    return {k: v for k, v in out.items() if v > 0}


def want_edges(variant: str) -> tuple[dict[tuple[str, str], int], dict[tuple[str, str], int]]:
    """({(client, server): requests}, {(client, server): failed}) of a passing leg."""
    system = system_of(variant)
    if is_ring(variant):
        return {}, {}
    prod, cons, link = svc(variant, "producer"), svc(variant, "consumer"), svc(variant, "linkonly")
    timely = sum(n for step, n in STEPS[system] if step in CONSUMED[system] and step != "delayed")
    want = {(prod, cons): timely, (prod, link): 2}
    failed = {(prod, cons): 1}
    if system == "rabbitmq":
        want[(cons, prod)] = 1
    return want, failed


def ring_want(variant: str, messages: int) -> dict[tuple[str, str], int]:
    hops = list(RING_LANGS) + [RING_LANGS[0]]
    return {(svc(variant, a), svc(variant, b)): messages for a, b in zip(hops, hops[1:])}


def _edge_problems(what: str, want: dict[tuple[str, str], int], got: dict[tuple[str, str, str], float]) -> list[str]:
    out = []
    flat: dict[tuple[str, str], float] = {}
    for (c, s, ct), v in got.items():
        if ct != EDGE_TYPE:
            out.append(f"{what} {c} -> {s}: connection_type {ct or 'none'!r} (want {EDGE_TYPE})")
        flat[(c, s)] = flat.get((c, s), 0.0) + v
    for key in sorted(set(want) | set(flat)):
        if not math.isclose(flat.get(key, 0.0), want.get(key, 0)):
            c, s = key
            out.append(f"{what} {c} -> {s}: +{flat.get(key, 0.0):g} (want +{want.get(key, 0)})")
    return out


def check_edge(b, win: Window, variant: str, delayed_note: bool = True) -> Obs:
    want, want_failed = want_edges(variant)
    try:
        got = edges(b, win, variant)
        failed = edges(b, win, variant, FAILED_EDGE_METRIC)
    except QUERY_ERRORS as exc:
        return Obs(OBS_ERROR, f"query error: {exc}")
    if not got:
        return Obs(OBS_NODATA, f"no edge with a client of {service_re(variant)} in the window")
    problems = _edge_problems("requests", want, got) + _edge_problems("failed", want_failed, failed)
    prod, cons = svc(variant, "producer"), svc(variant, "consumer")
    extra = sum(v for (c, s, _), v in got.items() if (c, s) == (prod, cons)) - want.get((prod, cons), 0)
    if delayed_note and math.isclose(extra, 1):
        problems.append("the delayed message formed an edge (want it expired: consumed after the store TTL)")
    shown = ", ".join(f"{c.removeprefix('mq-')}->{s.removeprefix('mq-')}=+{v:g}" for (c, s, _), v in sorted(got.items()))
    return _result(f"edges {shown}; failed {sum(failed.values()):g}", problems)


def check_ring_edge(b, win: Window, variant: str, messages: int) -> Obs:
    try:
        got = edges(b, win, variant)
        failed = edges(b, win, variant, FAILED_EDGE_METRIC)
    except QUERY_ERRORS as exc:
        return Obs(OBS_ERROR, f"query error: {exc}")
    if not got:
        return Obs(OBS_NODATA, f"no edge between the ring services of {system_of(variant)} in the window")
    problems = _edge_problems("requests", ring_want(variant, messages), got) + _edge_problems("failed", {}, failed)
    shown = ", ".join(f"{c.split('-')[1]}->{s.split('-')[1]}=+{v:g}" for (c, s, _), v in sorted(got.items()))
    return _result(f"ring edges {shown}", problems)


def expired_edges(b, win: Window) -> str:
    return mongoprobe.expired_edges(b, win)  # same counter names; gateway-wide


def check_span_metrics(b, win: Window, variant: str, lay: Layout) -> Obs:
    q = f"{SPAN_METRICS}{{service_name=~{verify._quote(service_re(variant))}}}"
    try:
        series = b.prom_series(q, win.start, win.end)
    except QUERY_ERRORS as exc:
        return Obs(OBS_ERROR, f"query error: {exc}")
    if not series:
        return Obs(OBS_NODATA, f"no {SPAN_METRICS} series of {service_re(variant)}")
    dims = sorted({k for m in series for k in m} - {"__name__", "job", "instance", "service_name"})
    by_service = {m.get("service_name") for m in series}
    problems = []
    for role in ("producer", "consumer"):
        if svc(variant, role) not in by_service:
            problems.append(f"no span-metric series of {svc(variant, role)}")
    run = lay.run
    failing = [(svc(variant, "consumer"), f"process {destination(run, variant, 'fail')}")]
    failing += [(svc(variant, "producer"), f"{SEND_OP[lay.system]} {destination(run, variant, step)}")
                for step in SEND_ERRORS[lay.system] if step != "closed_channel"]
    for service, name in failing:
        hit = [m for m in series if m.get("service_name") == service and m.get("span_name") == name]
        if not any(m.get("status_code") == "STATUS_CODE_ERROR" for m in hit):
            problems.append(f"{service} {name!r}: no STATUS_CODE_ERROR series")
    return _result(f"{len(series)} series; dimensions {dims}", problems)


# ── MQ18 sentinels ──

def sentinel_hits_spans(spans: list[Span]) -> list[str]:
    out = []
    for s in spans:
        for where, value in s.values():
            if SENTINEL in str(value):
                out.append(f"Tempo {s.service} {s.name!r} {where}")
    return out


def sentinel_hits_records(recs: Records) -> list[str]:
    out = []
    for labels, line in recs.lines:
        if SENTINEL in line:
            out.append(f"Loki {labels.get('service_name', '?')} record body")
        out += [f"Loki {labels.get('service_name', '?')} label {k}" for k, v in labels.items() if SENTINEL in str(v)]
    return out


def sentinel_hits_series(series: list[dict]) -> tuple[list[str], int]:
    """(hits, allowed vhost labels): the gauge's vhost attribute is the one allowed place (MQ-D18)."""
    out, allowed = [], 0
    for m in series:
        name = m.get("__name__", "")
        for k, v in m.items():
            if SENTINEL not in str(v):
                continue
            if k == VHOST_LABEL and re.fullmatch(GAUGE_RE, name) and v == VHOST:
                allowed += 1
                continue
            out.append(f"Prometheus {name} label {k}")
    return out, allowed


def check_sentinel(variant: str, spans: list[Span], recs: Records, series: list[dict], series_error: str) -> Obs:
    if recs.error:
        return Obs(OBS_ERROR, f"Loki query error: {recs.error}")
    if series_error:
        return Obs(OBS_ERROR, f"Prometheus query error: {series_error}")
    if not spans:
        return Obs(OBS_NODATA, "no trace of the leg to scan")
    hits = sentinel_hits_spans(spans) + sentinel_hits_records(recs)
    shits, allowed = sentinel_hits_series(series)
    hits += shits
    problems = [f"{SENTINEL} in {h}" for h in sorted(set(hits))]
    if system_of(variant) == "rabbitmq" and not is_ring(variant) and allowed == 0:
        problems.append(f"the gauge carries no {VHOST_LABEL} (the one allowed place of the vhost)")
    return _result(f"scanned {len(spans)} spans, {len(recs.lines)} records, {len(series)} series; "
                   f"vhost on the gauge {allowed}", problems)


# ── ring ──

def check_ring_trace(variant: str, run: str, traces: list[list[Span]], messages: int) -> Obs:
    system = system_of(variant)
    if not traces:
        return Obs(OBS_NODATA, f"no ring trace of {svc(variant, 'go')} for run {run}")
    problems = []
    if len(traces) != messages:
        problems.append(f"{len(traces)} ring traces (want {messages})")
    chains = 0
    for spans in traces:
        roots = [s for s in spans if s.name == RING_ROOT and s.service == svc(variant, "go")]
        if len(roots) != 1:
            problems.append(f"{len(roots)} {RING_ROOT} roots in a ring trace")
            continue
        prev = roots[0]
        ok = True
        hops = [("go", None, 0)] + [(g, i, i + 1 if i < 3 else None) for i, g in enumerate(RING_LANGS[1:] + ("go",))]
        # hops: go sends ring.0; dotnet processes 0 and sends 1; python 1 -> 2; node 2 -> 3; go processes 3.
        for g, proc_in, send_out in hops:
            service = svc(variant, g)
            if proc_in is not None:
                proc = [s for s in spans if s.service == service and s.kind == "consumer" and is_messaging(s)
                        and s.parent_id == prev.span_id]
                want_name = f"process mq.{run}.ring.{proc_in}"
                if len(proc) != 1 or proc[0].name != want_name or (proc[0].trace_id, prev.span_id) not in proc[0].links:
                    problems.append(f"{g}: no {want_name!r} CONSUMER child of and linked to the previous send")
                    ok = False
                    break
                problems += _status_problems(f"{g} process", proc[0], None)
                if proc[0].scope != SCOPE[system]:
                    problems.append(f"{g} process: scope {proc[0].scope!r}")
                prev = proc[0]
            if send_out is not None:
                send = [s for s in spans if s.service == service and s.kind == "producer" and is_messaging(s)
                        and s.parent_id == prev.span_id]
                want_name = f"{SEND_OP[system]} mq.{run}.ring.{send_out}"
                if len(send) != 1 or send[0].name != want_name:
                    problems.append(f"{g}: no {want_name!r} PRODUCER child of its process span / root")
                    ok = False
                    break
                problems += _status_problems(f"{g} send", send[0], None)
                prev = send[0]
        chains += ok
    return _result(f"{len(traces)} ring traces, {chains} complete chains go->dotnet->python->node->go", problems)


# ── Tempo through the guard ──

class TempoReadError(Exception):
    """A guarded Tempo read failed or the guard stopped."""


class GuardedTempo:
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
    start: int | None = None
    end: int | None = None


def _root_of(hit: dict) -> Root:
    start = int(hit.get("startTimeUnixNano") or 0) // 10**9 or None
    try:
        duration = math.ceil(float(hit.get("durationMs") or 0) / 1000)
    except (TypeError, ValueError):
        duration = 0
    return Root(verify.norm_trace(hit.get("traceID", "")), 1, start, start + duration if start else None)


def newest(hits: list[dict]) -> Root:
    if not hits:
        return Root()
    root = _root_of(max(hits, key=lambda h: int(h.get("startTimeUnixNano") or 0)))
    root.hits = len(hits)
    return root


def metric_window(win: Window, root: Root, delay: int) -> Window | None:
    """[root start - 60 s, root end + delay + linger + FLUSH_AND_SCRAPE]; None before that end."""
    if root.start is None:
        return win
    ready = (root.end or root.start) + delay + LINGER_S + FLUSH_AND_SCRAPE
    if ready > win.now:
        return None
    return Window(run=win.run, start=root.start - 60, end=ready, now=win.now)


# ── gateway settings (recorded, MQ-D22) ──

def gateway_settings(reader) -> list[str]:
    """INFO lines: the gateway's service graph, span metrics, tail sampling and batch settings."""
    ns, name = GATEWAY_CR
    try:
        cr = reader.kget(["opentelemetrycollectors.opentelemetry.io", "-n", ns, name])
    except Exception as exc:  # noqa: BLE001 - a read failure is reported, nothing is assumed
        return [f"gateway {ns}/{name} unreadable ({type(exc).__name__}: {exc}); settings not recorded"]
    config = (cr.get("spec") or {}).get("config")
    if isinstance(config, str):
        return [f"gateway {ns}/{name}: config is text; settings not parsed"]
    config = config or {}
    out = []
    for section, prefixes in (("connectors", ("servicegraph", "service_graph", "spanmetrics", "span_metrics")),
                              ("processors", ("tail_sampling", "batch"))):
        for key, conf in sorted((config.get(section) or {}).items()):
            if key.split("/", 1)[0] not in prefixes:
                continue
            conf = conf or {}
            if key.startswith("tail_sampling"):
                conf = {k: v for k, v in conf.items() if k != "policies"} | {
                    "policies": [p.get("name") for p in conf.get("policies") or [] if isinstance(p, dict)]}
            if key.split("/", 1)[0] in ("spanmetrics", "span_metrics"):
                conf = dict(conf) | {"dimensions": [d.get("name") for d in conf.get("dimensions") or []
                                                    if isinstance(d, dict)]}
            out.append(f"gateway {section}.{key}: {json.dumps(conf, sort_keys=True, default=str)[:400]}")
    return out or [f"gateway {ns}/{name}: no service graph, span metrics, tail sampling or batch section"]


# ── report and driver ──

class MessagingReport(verify.DemoReport):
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
        self._print(f"verify messaging: {summary or 'no cells'}; {'FAIL' if self.failed() else 'OK'}")


METRIC_CELLS = ("metrics", "exemplar", "edge", "span_metrics", "gauge")


@dataclass
class Options:
    delay: int = DELAY_DEFAULT
    ring_messages: int = RING_MESSAGES_DEFAULT
    queues: dict[str, int] | None = None
    queues_error: str = ""
    exemplar_storage: bool | None = None
    flags_error: str = ""


def _put(rep: MessagingReport, variant: str, cell: str, obs: Obs) -> None:
    reason = not_applicable(variant, cell)
    if reason is not None:
        obs = Obs(OBS_NODATA, f"n/a: {NA_TEXT[reason]}", series=obs.series if cell == "exemplar" else None)
    rep.cell(variant, cell, obs)


def _all(rep: MessagingReport, variant: str, obs: Obs, cells=CELLS) -> None:
    for cell in cells:
        if cell == "exemplar" and not_applicable(variant, cell):
            rep.cell(variant, cell, Obs(OBS_NODATA, f"n/a: {NA_TEXT[not_applicable(variant, cell)]}"))
        else:
            _put(rep, variant, cell, obs)


def verify_leg(b, tempo: GuardedTempo, cache: verify.TraceCache, win: Window, variant: str,
               rep: MessagingReport, opt: Options) -> None:
    system, run = system_of(variant), win.run
    try:
        root = newest(tempo.tempo_search(root_query(variant, run, "producer", ROOT_SPAN), win.start, win.now,
                                         SEARCH_LIMIT) or [])
        data = tempo.tempo_trace(root.trace_id) if root.trace_id else None
    except (*QUERY_ERRORS, TempoReadError) as exc:
        _all(rep, variant, Obs(OBS_ERROR, f"Tempo read error: {exc}"))
        return
    rep.info(f"{variant}: {root.hits} producer root trace(s) for run {run}"
             + (f", newest {root.trace_id} [{root.start}, {root.end}]" if root.trace_id else ""))
    if data is None:
        _all(rep, variant, Obs(OBS_FAIL, f"no producer trace of {svc(variant, 'producer')} for run {run}"))
        return
    spans = verify.parse_trace(data)
    cache._traces[verify.norm_trace(root.trace_id or "")] = spans
    lay = layout(variant, run, spans, mongoprobe.span_times(data))
    leg_start, leg_end = (root.start or win.start) - 30, min(win.now, (root.end or win.now) + opt.delay + 120)
    link_error = ""
    linked: list[Span] = []
    try:
        for hit in (tempo.tempo_search(root_query(variant, run, "linkonly"), leg_start, leg_end, SEARCH_LIMIT) or [])[:2]:
            tid = verify.norm_trace(hit.get("traceID", ""))
            got = cache.get(tid) or []
            linked += [s for s in got if s.service == svc(variant, "linkonly") and s.kind == "consumer"
                       and is_messaging(s)]
    except (*QUERY_ERRORS, TempoReadError) as exc:
        link_error = str(exc)
    lay.linkonly = linked
    for cell, obs in (("send", check_send(lay)), ("process", check_process(lay)),
                      ("linkonly", check_linkonly(lay, link_error)), ("delayed", check_delayed(lay, opt.delay)),
                      ("acks0", check_acks0(lay)), ("closed_channel", check_closed_channel(lay))):
        _put(rep, variant, cell, obs)
    recs = read_records(b, variant, leg_start, win.now)
    _put(rep, variant, "record", check_record(recs, lay))
    _put(rep, variant, "unsampled", check_unsampled(recs, lay, cache, tempo, run, leg_start, leg_end))
    mwin = metric_window(win, root, opt.delay)
    series: list[dict] = []
    series_error = ""
    if mwin is None:
        early = Obs(OBS_BLOCKED, f"verified too early: rerun after {(root.end or 0) + opt.delay + LINGER_S + FLUSH_AND_SCRAPE}"
                                 f" (delay, linger, flush and scrape)")
        for cell in METRIC_CELLS:
            _put(rep, variant, cell, early)
        _put(rep, variant, "server", check_server(lay.messaging(), system))
        _put(rep, variant, "rpc", check_rpc(lay))
        _put(rep, variant, "sentinel", Obs(OBS_BLOCKED, "verified too early (series scan)"))
        for cell in ("ring_trace", "ring_edge"):
            _put(rep, variant, cell, Obs(OBS_NODATA, ""))
        return
    try:
        pairs = instances(b, mwin, variant)
        series = read_series(b, mwin, pairs)
        counts = read_counts(b, mwin, pairs)
    except QUERY_ERRORS as exc:
        series_error = str(exc)
        pairs, counts = {}, {}
    if series_error:
        err = Obs(OBS_ERROR, f"query error: {series_error}")
        for cell in ("metrics", "exemplar", "gauge"):
            _put(rep, variant, cell, err)
    else:
        rep.info(f"{variant}: instances {', '.join(f'{r}={len(p)}' for r, p in sorted(pairs.items())) or 'none'}")
        _put(rep, variant, "metrics", check_metrics(series, counts, system, pairs))
        _put(rep, variant, "exemplar", check_exemplar(b, mwin, variant, pairs, cache, opt.exemplar_storage,
                                                      opt.flags_error))
        _put(rep, variant, "gauge", check_gauge(b, mwin, variant, pairs, opt.queues, opt.queues_error)
             if system == "rabbitmq" else Obs(OBS_NODATA, ""))
    _put(rep, variant, "server", check_server(lay.messaging(), system,
                                              [m for m in series if _family(m.get("__name__", ""))]))
    _put(rep, variant, "rpc", check_rpc(lay, series) if system == "rabbitmq" else Obs(OBS_NODATA, ""))
    _put(rep, variant, "edge", check_edge(b, mwin, variant))
    _put(rep, variant, "span_metrics", check_span_metrics(b, mwin, variant, lay))
    extra: list[dict] = []
    try:
        extra = b.prom_series(f"{SPAN_METRICS}{{service_name=~{verify._quote(service_re(variant))}}}",
                              mwin.start, mwin.end)
        extra += b.prom_series(f"{EDGE_METRIC}{{client=~{verify._quote(service_re(variant))}}}", mwin.start, mwin.end)
    except QUERY_ERRORS as exc:
        series_error = series_error or str(exc)
    scanned = lay.spans + [s for s in lay.linkonly if s not in lay.spans]
    _put(rep, variant, "sentinel", check_sentinel(variant, scanned, recs, series + extra, series_error))
    rep.info(f"{variant}: gateway-wide expired edges over [{mwin.start}, {mwin.end}]: {expired_edges(b, mwin)} "
             "(all traffic; the delayed message and the unpaired send failures expire)")
    for cell in ("ring_trace", "ring_edge"):
        _put(rep, variant, cell, Obs(OBS_NODATA, ""))


def verify_ring(b, tempo: GuardedTempo, cache: verify.TraceCache, win: Window, variant: str,
                rep: MessagingReport, opt: Options) -> None:
    run = win.run
    try:
        hits = tempo.tempo_search(root_query(variant, run, "go", RING_ROOT), win.start, win.now, SEARCH_LIMIT) or []
        traces = []
        for hit in sorted(hits, key=lambda h: int(h.get("startTimeUnixNano") or 0))[-opt.ring_messages:]:
            got = cache.get(verify.norm_trace(hit.get("traceID", "")))
            if got:
                traces.append(got)
    except (*QUERY_ERRORS, TempoReadError) as exc:
        _all(rep, variant, Obs(OBS_ERROR, f"Tempo read error: {exc}"))
        return
    root = newest(hits)
    rep.info(f"{variant}: {len(hits)} ring root trace(s) for run {run}")
    _put(rep, variant, "ring_trace", check_ring_trace(variant, run, traces, opt.ring_messages))
    spans = [s for t in traces for s in t]
    _put(rep, variant, "server", check_server([s for s in spans if is_messaging(s)], system_of(variant)))
    mwin = metric_window(win, root, 0)
    leg_start = (root.start or win.start) - 30
    recs = read_records(b, variant, leg_start, win.now)
    if mwin is None:
        _put(rep, variant, "ring_edge", Obs(OBS_BLOCKED, "verified too early (flush and scrape)"))
        _put(rep, variant, "sentinel", Obs(OBS_BLOCKED, "verified too early (series scan)"))
    else:
        _put(rep, variant, "ring_edge", check_ring_edge(b, mwin, variant, opt.ring_messages))
        series_error = ""
        series: list[dict] = []
        try:
            series = read_series(b, mwin, instances(b, mwin, variant))
            series += b.prom_series(f"{EDGE_METRIC}{{client=~{verify._quote(service_re(variant))}}}",
                                    mwin.start, mwin.end)
        except QUERY_ERRORS as exc:
            series_error = str(exc)
        _put(rep, variant, "sentinel", check_sentinel(variant, spans, recs, series, series_error))
    for cell in CELLS:
        if cell not in RING_CELLS:
            _put(rep, variant, cell, Obs(OBS_NODATA, ""))


def verify_messaging(b, tempo: GuardedTempo, win: Window, variants: list[str], rep: MessagingReport,
                     opt: Options, reader) -> None:
    try:
        features = str(b.prom_status("flags").get("enable-feature", ""))
        opt.exemplar_storage = "exemplar-storage" in [f.strip() for f in features.split(",")]
        rep.info(f"preflight prometheus enable-feature={features or '(none)'}")
    except QUERY_ERRORS as exc:
        opt.flags_error = str(exc)
        rep.info(f"preflight Prometheus flags unreadable: {exc}")
    for line in gateway_settings(reader):
        rep.info(line)
    rep.info("Tempo metrics-generator: not run on k8s01 (testing/k8s/README.md), so the parent-only backend of "
             "MQ-D8 (no edge in link-only mode) is not observable; the edges here are the gateway connector's, "
             "which correlates CONSUMER spans by their links (+1 per link-only message)")
    if opt.queues is not None:
        rep.info(f"rabbitmqctl snapshot: {len(opt.queues)} queue(s)")
    cache = verify.TraceCache(tempo)
    for variant in variants:
        if is_ring(variant):
            verify_ring(b, tempo, cache, win, variant, rep, opt)
        else:
            verify_leg(b, tempo, cache, win, variant, rep, opt)


def _variants(text: str) -> list[str]:
    out = text.replace(",", " ").split()
    bad = [v for v in out if v not in VARIANTS]
    if bad or not out:
        raise argparse.ArgumentTypeError(f"unknown variant(s) {bad}; known: {' '.join(VARIANTS)}")
    return out


def add_parser(sub) -> None:
    """The ``messaging`` sub-command of verify.py."""
    p = sub.add_parser("messaging", help="MX15: check one Kafka/RabbitMQ probe run "
                                         "(specs/messaging-instrumentation MQ-D22)")
    p.add_argument("--run", required=True, help="the probe run id (RUN of testing/k8s/messaging/probe.sh)")
    p.add_argument("--variants", type=_variants, default=list(VARIANTS),
                   help="variants <lang>-<system> and ring-<system> (default: all ten)")
    p.add_argument("--window", type=verify._duration, default=verify._duration(WINDOW_DEFAULT),
                   help=f"window (default {WINDOW_DEFAULT}); it must hold every leg of the run")
    p.add_argument("--settle", type=verify._duration, default=verify._duration(SETTLE_DEFAULT),
                   help=f"settle delay, at least {verify.MIN_SETTLE}s (default {SETTLE_DEFAULT})")
    p.add_argument("--delay", type=int, default=DELAY_DEFAULT, help=f"DELAY_S of the run (default {DELAY_DEFAULT})")
    p.add_argument("--ring-messages", type=int, default=RING_MESSAGES_DEFAULT,
                   help=f"RING_MESSAGES of the run (default {RING_MESSAGES_DEFAULT})")
    p.add_argument("--queues-file", type=Path, default=None,
                   help="the rabbitmqctl snapshot probe.sh wrote (<OUT_DIR>/<run>-rabbitmq-queues.json)")
    p.add_argument("--expected", type=Path, default=EXPECTED,
                   help="expected cells (default testing/k8s/messaging/expected.json)")
    p.add_argument("--min-interval", type=float, default=MIN_INTERVAL_S,
                   help=f"seconds between two Tempo reads, at least {MIN_INTERVAL_S:g} (10 per minute)")


def main_messaging(b, args: argparse.Namespace, now: int, guard=None, reader=None) -> int:
    if args.settle < verify.MIN_SETTLE:
        print(f"verify messaging: --settle must be at least {verify.MIN_SETTLE}s", file=sys.stderr)
        return 2
    if args.window <= 0:
        print("verify messaging: --window must be positive", file=sys.stderr)
        return 2
    if not 1 <= args.delay <= 120 or not 1 <= args.ring_messages <= 10:
        print("verify messaging: --delay must be 1-120 and --ring-messages 1-10", file=sys.stderr)
        return 2
    if not math.isfinite(args.min_interval) or args.min_interval < MIN_INTERVAL_S:
        print(f"verify messaging: --min-interval must be a finite number of at least {MIN_INTERVAL_S:g}s "
              "(Tempo read budget)", file=sys.stderr)
        return 2
    try:
        expected = load_expected(args.expected)
    except (OSError, ValueError) as exc:
        print(f"verify messaging: {exc}", file=sys.stderr)
        return 2
    queues, queues_error = load_queues(args.queues_file)
    end = now - args.settle
    win = Window(run=args.run, start=end - args.window, end=end, now=now)
    rep = MessagingReport(expected)
    rep.info(f"run {args.run}, variants {' '.join(args.variants)}, window [{win.start}, {win.end}] "
             f"({args.window}s, settle {args.settle}s), delay {args.delay}s, ring messages {args.ring_messages}")
    global QUERY_ERRORS
    owner = sys.modules.get(type(b).__module__)
    extra = getattr(owner, "QueryError", None)
    if isinstance(extra, type) and issubclass(extra, Exception) and extra not in QUERY_ERRORS:
        QUERY_ERRORS = (*QUERY_ERRORS, extra)
        if extra not in mongoprobe.QUERY_ERRORS:
            mongoprobe.QUERY_ERRORS = (*mongoprobe.QUERY_ERRORS, extra)  # expired_edges reuses it
    reader = reader or mongoprobe.default_reader(b, args)
    opt = Options(delay=args.delay, ring_messages=args.ring_messages, queues=queues, queues_error=queues_error)
    vmod = owner if hasattr(owner, "TRANSPORT_BACKOFF") else verify
    saved = vmod.TRANSPORT_BACKOFF
    vmod.TRANSPORT_BACKOFF = ()  # one attempt per guarded read: every attempt counts against the budget
    try:
        verify_messaging(b, GuardedTempo(guard or mongoprobe.default_guard(b, args)), win, args.variants, rep, opt,
                         reader)
    finally:
        vmod.TRANSPORT_BACKOFF = saved
    rep.matrix(args.variants)
    return 1 if rep.failed() else 0
