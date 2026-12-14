"""Python messaging probe (specs/messaging-instrumentation MX15, design MQ-D22).

One program for every role of the messaging probe contract (testing/k8s/messaging/probe.sh runs it as
one container of a Job): confluent-kafka through ``staffops_otel_helper.ext.kafka`` and pika
``BlockingConnection`` through ``staffops_otel_helper.ext.rabbitmq``, exported through the helper.

Dispatch: ``PROBE_SYSTEM`` (kafka | rabbitmq) x ``PROBE_ROLE`` (producer | producer-off | consumer |
linkonly | ring). The producer roles run under one root span ``mq.probe`` with one ``mq.probe.step``
span per step (attribute ``probe.step``); a ring starter (``PROBE_RING_START`` set) sends each ring
message under its own root span ``mq.probe.ring``. Consumers create no spans of their own: Kafka
messages are handled inside ``consumer.process(message)``, RabbitMQ deliveries inside the helper's
automatic process span around the ``basic_consume`` callback.

Containers of one pod coordinate through empty files in ``PROBE_SYNC_DIR`` (``consumer-ready``,
``linkonly-ready``, ``ring-ready-<lang>``). The program never prints the RabbitMQ password, a URL,
payloads or header values: queue and topic names, case names and error types only. Exit 0 when the
role did exactly what the contract says and the telemetry flush succeeded, 1 otherwise.
"""

from __future__ import annotations

import collections
import json
import logging
import os
import re
import socket
import sys
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable

# Names the checker (testing/k8s/messagingprobe.py) looks for.
SCOPE = "mq-probe"
ROOT_SPAN = "mq.probe"
STEP_SPAN = "mq.probe.step"
RING_SPAN = "mq.probe.ring"
CASE_HEADER = "x-probe-case"
SECRET_HEADER = "x-probe-secret"
SECRET_HEADER_VALUE = "parity-secret-header"
SECRET_PAYLOAD = "parity-secret-payload"
SECRET_KEY = "parity-secret-key"
BIG_SIZE = 4096
RPC_WAIT_S = 30.0

# Messages each consuming role must process, by case (contract "Roles, language legs").
KAFKA_MAIN = collections.Counter({"ok": 3, "fail": 1, "ok-acks0": 1, "delayed": 1, "unsampled": 1})
RABBIT_MAIN = collections.Counter({"ok": 3, "fail": 1, "nack": 1, "delayed": 1, "unsampled": 1})
LINKONLY = collections.Counter({"linkonly": 2})

log = logging.getLogger("mqprobe")


class ProbeHandlerError(Exception):
    """The handler failure of case ``fail``; ``error.type`` is exactly ``ProbeHandlerError`` (D15 override)."""

    __otel_error_type__ = "ProbeHandlerError"


class ProbeUnsampledError(Exception):
    """The handler failure of case ``unsampled``; ``error.type`` is exactly ``ProbeUnsampledError``."""

    __otel_error_type__ = "ProbeUnsampledError"


class ProbeTimeout(Exception):
    """The overall deadline (PROBE_TIMEOUT_S) passed."""


EXPECTED_ERRORS = {"fail": ProbeHandlerError, "unsampled": ProbeUnsampledError}


@dataclass
class Config:
    lang: str
    system: str
    role: str
    run: str
    prefix: str
    delay_s: int
    timeout_s: int
    linger_s: int
    sync_dir: str
    deadline: float
    kafka_bootstrap: str = ""
    kafka_group: str = ""
    rabbit_host: str = ""
    rabbit_port: int = 0
    rabbit_user: str = ""
    rabbit_password: str = ""
    rabbit_vhost: str = ""
    ring_prefix: str = ""
    ring_in: str = ""
    ring_out: str = ""
    ring_start: str = ""
    ring_messages: int = 2
    ring_peers: tuple = ()

    def name(self, suffix: str) -> str:
        """A topic or queue of the language leg."""
        return f"{self.prefix}.{suffix}"

    def ring(self, index: str) -> str:
        """A topic or queue of the ring leg."""
        return f"{self.ring_prefix}.{index}"

    def remaining(self) -> float:
        return self.deadline - time.monotonic()

    def check_deadline(self) -> None:
        if time.monotonic() > self.deadline:
            raise ProbeTimeout()


def _whole(name: str, default: str, low: int, high: int) -> int:
    text = os.environ.get(name, "") or default
    if not re.fullmatch(r"[0-9]{1,6}", text) or not low <= int(text) <= high:
        raise ValueError(f"{name} must be a whole number in [{low}, {high}]")
    return int(text)


def _index(name: str) -> str:
    text = os.environ.get(name, "")
    if text and not re.fullmatch(r"[0-9]{1,3}", text):
        raise ValueError(f"{name} must be empty or an index")
    return text


def settings() -> Config:
    """The probe settings from the environment; ValueError on a bad value (the message names the variable)."""
    lang = os.environ.get("PROBE_LANG", "")
    if lang != "python":
        raise ValueError("PROBE_LANG must be python for this program")
    system = os.environ.get("PROBE_SYSTEM", "")
    if system not in ("kafka", "rabbitmq"):
        raise ValueError("PROBE_SYSTEM must be kafka or rabbitmq")
    role = os.environ.get("PROBE_ROLE", "")
    if role not in ("producer", "producer-off", "consumer", "linkonly", "ring"):
        raise ValueError("PROBE_ROLE must be producer, producer-off, consumer, linkonly or ring")
    run = os.environ.get("PROBE_RUN", "")
    if not re.fullmatch(r"[a-z0-9-]{1,63}", run):
        raise ValueError("PROBE_RUN must be 1-63 characters of [a-z0-9-]")
    timeout_s = _whole("PROBE_TIMEOUT_S", "240", 1, 86400)
    cfg = Config(lang=lang, system=system, role=role, run=run, prefix="",
                 delay_s=_whole("PROBE_DELAY_S", "40", 0, 3600), timeout_s=timeout_s,
                 linger_s=_whole("PROBE_LINGER_S", "6", 0, 3600),
                 sync_dir=os.environ.get("PROBE_SYNC_DIR", "") or "/sync",
                 deadline=time.monotonic() + timeout_s)
    if role == "ring":
        cfg.ring_prefix = os.environ.get("PROBE_RING_PREFIX", "")
        if cfg.ring_prefix != f"mq.{run}.ring":
            raise ValueError("PROBE_RING_PREFIX must be mq.<PROBE_RUN>.ring")
        cfg.ring_in, cfg.ring_out = _index("PROBE_RING_IN"), _index("PROBE_RING_OUT")
        cfg.ring_start = _index("PROBE_RING_START")
        cfg.ring_messages = _whole("PROBE_RING_MESSAGES", "2", 1, 1000)
        peers = os.environ.get("PROBE_RING_PEERS", "").replace(",", " ").split()
        if any(not re.fullmatch(r"[a-z]{1,16}", peer) for peer in peers):
            raise ValueError("PROBE_RING_PEERS must be language names")
        cfg.ring_peers = tuple(peers)
        if not cfg.ring_in:
            raise ValueError("PROBE_RING_IN must be set for a ring container")
    else:
        cfg.prefix = os.environ.get("PROBE_PREFIX", "")
        if cfg.prefix != f"mq.{run}.{lang}":
            raise ValueError("PROBE_PREFIX must be mq.<PROBE_RUN>.<PROBE_LANG>")
    if system == "kafka":
        cfg.kafka_bootstrap = os.environ.get("KAFKA_BOOTSTRAP", "")
        if not re.fullmatch(r"[A-Za-z0-9.-]+:[0-9]{1,5}", cfg.kafka_bootstrap):
            raise ValueError("KAFKA_BOOTSTRAP must be host:port")
        cfg.kafka_group = os.environ.get("KAFKA_GROUP", "")
        if role in ("consumer", "linkonly", "ring") and not re.fullmatch(r"[A-Za-z0-9._-]{1,200}", cfg.kafka_group):
            raise ValueError("KAFKA_GROUP must be a group id of [A-Za-z0-9._-]")
    else:
        cfg.rabbit_host = os.environ.get("RABBITMQ_HOST", "")
        if not re.fullmatch(r"[A-Za-z0-9.-]{1,253}", cfg.rabbit_host):
            raise ValueError("RABBITMQ_HOST must be a host name")
        cfg.rabbit_port = _whole("RABBITMQ_PORT", "5672", 1, 65535)
        cfg.rabbit_user = os.environ.get("RABBITMQ_USER", "")
        cfg.rabbit_password = os.environ.get("RABBITMQ_PASSWORD", "")
        cfg.rabbit_vhost = os.environ.get("RABBITMQ_VHOST", "")
        if not cfg.rabbit_user or not cfg.rabbit_password or not cfg.rabbit_vhost:
            raise ValueError("RABBITMQ_USER, RABBITMQ_PASSWORD and RABBITMQ_VHOST must be set")
    return cfg


# ── shared helpers ────────────────────────────────────────────────────────

def payload(case: str, big: bool = False) -> bytes:
    """The JSON body of a case; the big message is padded with spaces to BIG_SIZE bytes."""
    body = json.dumps({"case": case, "secret": SECRET_PAYLOAD}, separators=(",", ":")).encode("utf-8")
    return body.ljust(BIG_SIZE, b" ") if big else body


def wait_tcp(cfg: Config, host: str, port: int) -> None:
    """Waits for the broker port without a client, so no client activity precedes the probe's work."""
    while True:
        try:
            with socket.create_connection((host, port), timeout=3):
                return
        except OSError:
            if cfg.remaining() <= 0:
                raise
            time.sleep(1)


def touch(cfg: Config, name: str) -> None:
    """Create-and-close of an empty coordination file."""
    with open(os.path.join(cfg.sync_dir, name), "w", encoding="utf-8"):
        pass
    log.info("wrote %s", name)


def ready(cfg: Config, names: list) -> bool:
    return all(os.path.exists(os.path.join(cfg.sync_dir, name)) for name in names)


def wait_files(cfg: Config, names: list, tick: Callable[[], None] | None = None) -> None:
    """Polls every 200 ms until every file exists; ``tick`` keeps a client serviced meanwhile."""
    while not ready(cfg, names):
        cfg.check_deadline()
        if tick is not None:
            tick()
        else:
            time.sleep(0.2)
    log.info("found %s", ", ".join(names))


def handle(cfg: Config, case: str, allowed: collections.Counter | None) -> None:
    """The handler outcome of a case shared by both systems: raise, sleep or return."""
    if case == "fail":
        raise ProbeHandlerError("probe handler failure")
    if case == "unsampled":
        raise ProbeUnsampledError("probe unsampled handler failure")
    if case == "delayed":
        time.sleep(cfg.delay_s)
    if allowed is not None and case not in allowed:
        log.error("unexpected case %s", case)


class Tally:
    """Processed messages by case, against the expected counts; ``failures`` counts every deviation."""

    def __init__(self, expected: collections.Counter) -> None:
        self.expected = expected
        self.seen: collections.Counter = collections.Counter()
        self.failures = 0

    def done(self) -> bool:
        return sum(self.seen.values()) >= sum(self.expected.values())

    def add(self, case: str, outcome: str, ok: bool) -> None:
        self.seen[case] += 1
        if not ok:
            self.failures += 1
        level = logging.INFO if ok else logging.ERROR
        log.log(level, "case %s: %s", case, outcome)

    def verdict(self) -> int:
        if self.seen != self.expected:
            log.error("processed %s, expected %s", dict(self.seen), dict(self.expected))
            return self.failures + 1
        return self.failures


def outcome_of(case: str, exc: BaseException | None) -> tuple[str, bool]:
    """(log text, as expected) of a handler run."""
    expected = EXPECTED_ERRORS.get(case)
    if exc is None:
        return ("processed", expected is None)
    if expected is not None and type(exc) is expected:
        return (f"failed as expected ({type(exc).__name__})", True)
    return (f"failed ({type(exc).__name__})", False)


def linger(cfg: Config, tick: Callable[[], None] | None = None) -> None:
    """Keeps running PROBE_LINGER_S (metric export, gauge collection) before the shutdown."""
    end = time.monotonic() + cfg.linger_s
    while time.monotonic() < end:
        if tick is not None:
            tick()
        else:
            time.sleep(0.2)


class Steps:
    """The producer roles' root span and step spans; ``failures`` counts unexpected outcomes."""

    def __init__(self, cfg: Config, tracer: Any) -> None:
        self.cfg, self.tracer = cfg, tracer
        self.failures = 0

    def root(self) -> Any:
        from opentelemetry import context as otel_context
        from opentelemetry.trace import SpanKind

        return self.tracer.start_as_current_span(
            ROOT_SPAN, context=otel_context.Context(), kind=SpanKind.INTERNAL,
            attributes={"probe.lang": self.cfg.lang, "probe.system": self.cfg.system})

    def run(self, name: str, fn: Callable[[], str | None]) -> None:
        """Runs one step under its step span. ``fn`` returns None when the step did what the contract says,
        else the reason (an error type or a short text); an exception it raises is unexpected."""
        from opentelemetry.trace import SpanKind

        self.cfg.check_deadline()
        with self.tracer.start_as_current_span(STEP_SPAN, kind=SpanKind.INTERNAL, attributes={"probe.step": name}):
            try:
                problem = fn()
            except ProbeTimeout:
                raise
            except Exception as exc:  # noqa: BLE001 - logged by type only
                problem = f"unexpected {type(exc).__name__}"
        if problem is None:
            log.info("step %s: ok", name)
        else:
            self.failures += 1
            log.error("step %s: %s", name, problem)


# ── Kafka ─────────────────────────────────────────────────────────────────

def kafka_headers(case: str) -> list:
    return [(CASE_HEADER, case.encode("utf-8")), (SECRET_HEADER, SECRET_HEADER_VALUE.encode("utf-8"))]


def kafka_case(message: Any) -> str:
    for key, value in message.headers() or ():
        if key == CASE_HEADER and isinstance(value, (bytes, bytearray)):
            return bytes(value).decode("utf-8", "replace")
    return "<none>"


def kafka_new_producer(cfg: Config, acks: Any) -> Any:
    """A helper-instrumented producer (``kafka_producer``); compression off so the big message stays 4 KiB."""
    from staffops_otel_helper.ext import kafka

    return kafka.kafka_producer({"bootstrap.servers": cfg.kafka_bootstrap, "client.id": f"mq-probe-{cfg.role}",
                                 "acks": acks, "compression.type": "none"})


def kafka_send(cfg: Config, producer: Any, topic: str, case: str, big: bool = False) -> Any:
    """Produces one message and waits for its delivery report; returns the report's KafkaError or None."""
    reports: list = []
    producer.produce(topic, value=payload(case, big), key=SECRET_KEY, headers=kafka_headers(case),
                     on_delivery=lambda error, _message: reports.append(error))
    remaining = producer.flush(max(1.0, min(30.0, cfg.remaining())))
    if remaining or not reports:
        raise TimeoutError("no delivery report")
    return reports[0]


def kafka_error_name(error: Any) -> str:
    try:
        return str(error.name())
    except Exception:  # noqa: BLE001
        return type(error).__name__


def kafka_producer_role(cfg: Config, tracer: Any) -> int:
    producer = kafka_new_producer(cfg, "all")
    main, linkonly, big = cfg.name("main"), cfg.name("linkonly"), cfg.name("big")
    steps = Steps(cfg, tracer)

    def delivered(topic: str, case: str, count: int = 1, p: Any = None) -> Callable[[], str | None]:
        def step() -> str | None:
            for _ in range(count):
                # Not `p or producer`: a producer with an empty queue is falsy (len() == 0), mx15a/mx15c.
                error = kafka_send(cfg, p if p is not None else producer, topic, case)
                if error is not None:
                    return f"send failed ({kafka_error_name(error)})"
            return None
        return step

    def broker_error() -> str | None:
        error = kafka_send(cfg, producer, big, "big", big=True)
        if error is None:
            return "the oversized send succeeded"
        log.info("broker_error: expected failure %s", kafka_error_name(error))
        return None

    wait_files(cfg, ["consumer-ready", "linkonly-ready"])
    with steps.root():
        if cfg.role == "producer-off":
            steps.run("unsampled", delivered(main, "unsampled"))
        else:
            steps.run("send", delivered(main, "ok", 3))
            steps.run("fail", delivered(main, "fail"))
            acks0 = kafka_new_producer(cfg, 0)
            steps.run("acks0", delivered(main, "ok-acks0", p=acks0))
            steps.run("linkonly", delivered(linkonly, "linkonly", 2))
            steps.run("broker_error", broker_error)
            steps.run("delayed", delivered(main, "delayed"))
            if acks0.flush(max(1.0, min(30.0, cfg.remaining()))):
                steps.failures += 1
                log.error("acks=0 producer: flush left messages")
    if producer.flush(max(1.0, min(30.0, cfg.remaining()))):
        steps.failures += 1
        log.error("producer: flush left messages")
    linger(cfg)
    return steps.failures


def kafka_consume(cfg: Config, topic: str, tally: Tally, link_only: bool, ready_file: str,
                  on_message: Callable[[Any, str], None] | None = None,
                  after_ready: Callable[[Any], None] | None = None) -> None:
    """Subscribes ``topic`` in KAFKA_GROUP and handles messages inside ``consumer.process(message)`` until the
    tally is complete; commits each message. ``on_message`` runs inside the process span after the handler."""
    from staffops_otel_helper.ext import kafka

    consumer = kafka.kafka_consumer({"bootstrap.servers": cfg.kafka_bootstrap, "group.id": cfg.kafka_group,
                                     "client.id": f"mq-probe-{cfg.role}", "auto.offset.reset": "earliest",
                                     "enable.auto.commit": False}, link_only=link_only)
    assigned: list = []
    consumer.subscribe([topic], on_assign=lambda _consumer, partitions: assigned.append(len(partitions)))
    written = False
    try:
        while not tally.done():
            cfg.check_deadline()
            message = consumer.poll(0.5)
            if assigned and not written:
                touch(cfg, ready_file)
                written = True
                if after_ready is not None:
                    after_ready(consumer)
            if message is None:
                continue
            if message.error() is not None:
                log.info("poll: %s", kafka_error_name(message.error()))
                continue
            case = kafka_case(message)
            failure: BaseException | None = None
            try:
                with consumer.process(message):
                    handle(cfg, case, tally.expected)
                    if on_message is not None:
                        on_message(message, case)
            except ProbeTimeout:
                raise
            except Exception as exc:  # noqa: BLE001 - expected for fail / unsampled; logged by type only
                failure = exc
            text, ok = outcome_of(case, failure)
            tally.add(case, text, ok and case in tally.expected)
            consumer.commit(message=message, asynchronous=False)
        linger(cfg, lambda: consumer.poll(0.2))
    finally:
        consumer.close()


def kafka_consumer_role(cfg: Config) -> int:
    if cfg.role == "consumer":
        tally = Tally(KAFKA_MAIN)
        kafka_consume(cfg, cfg.name("main"), tally, False, "consumer-ready")
    else:
        tally = Tally(LINKONLY)
        kafka_consume(cfg, cfg.name("linkonly"), tally, True, "linkonly-ready")
    return tally.verdict()


def kafka_ring_role(cfg: Config, tracer: Any) -> int:
    from opentelemetry import context as otel_context
    from opentelemetry.trace import SpanKind

    producer = kafka_new_producer(cfg, "all") if (cfg.ring_out or cfg.ring_start) else None
    tally = Tally(collections.Counter({"ring": cfg.ring_messages}))
    extra = 0

    def relay(_message: Any, case: str) -> None:
        if cfg.ring_out and case == "ring":
            error = kafka_send(cfg, producer, cfg.ring(cfg.ring_out), "ring")
            if error is not None:
                raise RuntimeError(f"ring send failed ({kafka_error_name(error)})")

    def start(consumer: Any) -> None:
        nonlocal extra
        if not cfg.ring_start:
            return
        wait_files(cfg, [f"ring-ready-{peer}" for peer in cfg.ring_peers], lambda: consumer.poll(0.2))
        for number in range(1, cfg.ring_messages + 1):
            with tracer.start_as_current_span(RING_SPAN, context=otel_context.Context(), kind=SpanKind.INTERNAL,
                                              attributes={"probe.ring.message": number}):
                error = kafka_send(cfg, producer, cfg.ring(cfg.ring_start), "ring")
            if error is not None:
                extra += 1
                log.error("ring message %d: send failed (%s)", number, kafka_error_name(error))
            else:
                log.info("ring message %d: sent", number)

    kafka_consume(cfg, cfg.ring(cfg.ring_in), tally, False, f"ring-ready-{cfg.lang}", relay, start)
    if producer is not None and producer.flush(max(1.0, min(30.0, cfg.remaining()))):
        extra += 1
    return tally.verdict() + extra


# ── RabbitMQ ──────────────────────────────────────────────────────────────

def rabbit_parameters(cfg: Config) -> Any:
    """Connection parameters from the parts (never a URL); the heartbeat outlasts the delayed handler, which
    blocks the BlockingConnection's I/O while it sleeps."""
    import pika

    return pika.ConnectionParameters(
        host=cfg.rabbit_host, port=cfg.rabbit_port, virtual_host=cfg.rabbit_vhost,
        credentials=pika.PlainCredentials(cfg.rabbit_user, cfg.rabbit_password),
        heartbeat=max(60, 3 * cfg.delay_s), connection_attempts=5, retry_delay=2,
        client_properties={"connection_name": f"mq-probe-{cfg.lang}-{cfg.role}"})


def rabbit_case(properties: Any) -> str:
    value = (getattr(properties, "headers", None) or {}).get(CASE_HEADER)
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", "replace")
    return value if isinstance(value, str) else "<none>"


def rabbit_publish(channel: Any, routing_key: str, case: str, exchange: str = "", reply_to: str | None = None,
                   correlation_id: str | None = None) -> None:
    """One publish through the helper's patched ``basic_publish``; on a confirm channel it returns after the
    broker's confirm."""
    import pika

    properties = pika.BasicProperties(content_type="application/json", reply_to=reply_to,
                                      correlation_id=correlation_id,
                                      headers={CASE_HEADER: case, SECRET_HEADER: SECRET_HEADER_VALUE})
    channel.basic_publish(exchange=exchange, routing_key=routing_key, body=payload(case), properties=properties)


def confirm_channel(connection: Any) -> Any:
    channel = connection.channel()
    channel.confirm_delivery()
    return channel


def rabbit_producer_role(cfg: Config, tracer: Any) -> int:
    import pika

    main, rpc, linkonly = cfg.name("main"), cfg.name("rpc"), cfg.name("linkonly")
    steps = Steps(cfg, tracer)
    wait_files(cfg, ["consumer-ready", "linkonly-ready"])
    connection = pika.BlockingConnection(rabbit_parameters(cfg))
    try:
        channel = confirm_channel(connection)

        def publish(queue: str, case: str, count: int = 1) -> Callable[[], str | None]:
            def step() -> str | None:
                for _ in range(count):
                    rabbit_publish(channel, queue, case)
                return None
            return step

        def request_reply() -> str | None:
            reply_channel = connection.channel()
            declared = reply_channel.queue_declare(queue="", exclusive=True, auto_delete=True)
            reply_queue = declared.method.queue
            correlation = uuid.uuid4().hex
            replies: list = []

            def on_reply(ch: Any, method: Any, properties: Any, _body: bytes) -> None:
                case = rabbit_case(properties)
                replies.append(case == "rpc-reply" and properties.correlation_id == correlation)
                ch.basic_ack(delivery_tag=method.delivery_tag)

            reply_channel.basic_consume(reply_queue, on_message_callback=on_reply, auto_ack=False)
            rabbit_publish(channel, rpc, "rpc", reply_to=reply_queue, correlation_id=correlation)
            end = time.monotonic() + RPC_WAIT_S
            while not replies and time.monotonic() < end:
                cfg.check_deadline()
                connection.process_data_events(time_limit=0.2)
            reply_channel.close()
            if not replies:
                return "no reply within 30 s"
            return None if replies == [True] else "unexpected reply"

        def broker_error() -> str | None:
            # A connection of its own: pika's BlockingConnection can re-raise the broker's channel close on a later
            # call on the shared connection (mx15a: the next step failed with ChannelClosedByBroker).
            own = pika.BlockingConnection(rabbit_parameters(cfg))
            try:
                bad = confirm_channel(own)
                try:
                    rabbit_publish(bad, main, "ok", exchange=f"{cfg.prefix}.no-such-exchange")
                except pika.exceptions.ChannelClosedByBroker as exc:
                    log.info("broker_error: expected failure %s (%s)", type(exc).__name__, exc.reply_code)
                    return None if exc.reply_code == 404 else f"reply code {exc.reply_code}"
                return "the publish to a missing exchange succeeded"
            finally:
                try:
                    if own.is_open:
                        own.close()
                except pika.exceptions.AMQPError:
                    pass

        def closed_channel() -> str | None:
            closed = confirm_channel(connection)
            closed.close()
            try:
                rabbit_publish(closed, main, "ok")
            except (pika.exceptions.ChannelWrongStateError, pika.exceptions.ChannelClosedByClient) as exc:
                log.info("closed_channel: expected failure %s", type(exc).__name__)
                return None
            return "the publish on a closed channel succeeded"

        with steps.root():
            if cfg.role == "producer-off":
                steps.run("unsampled", publish(main, "unsampled"))
            else:
                steps.run("send", publish(main, "ok", 3))
                steps.run("fail", publish(main, "fail"))
                steps.run("nack", publish(main, "nack"))
                steps.run("rpc", request_reply)
                steps.run("linkonly", publish(linkonly, "linkonly", 2))
                steps.run("broker_error", broker_error)
                steps.run("closed_channel", closed_channel)
                steps.run("delayed", publish(main, "delayed"))
        linger(cfg, lambda: connection.process_data_events(time_limit=0.2))
    finally:
        if connection.is_open:
            connection.close()
    return steps.failures


class RabbitConsumer:
    """Consumes queues through the helper's automatic process span (``basic_consume`` callback), manual ack,
    prefetch 1. A handler error leaves the callback (so the process span ends with it) and the BlockingConnection
    loop; the delivery is then nacked without requeue (dead-lettered when the queue has a DLX)."""

    def __init__(self, cfg: Config, connection: Any) -> None:
        self.cfg, self.connection = cfg, connection
        self.channel = connection.channel()
        self.publisher = confirm_channel(connection)
        self.channel.basic_qos(prefetch_count=1)
        self.pending: tuple | None = None  # (channel, delivery tag, case, tally) of the delivery in the handler

    def consume(self, queue: str, tally: Tally, extra: Callable[[Any, Any, str], None] | None = None) -> None:
        def on_message(channel: Any, method: Any, properties: Any, _body: bytes) -> None:
            case = rabbit_case(properties)
            self.pending = (channel, method.delivery_tag, case, tally)
            handle(self.cfg, case, tally.expected)
            if case == "nack":
                from staffops_otel_helper.ext import rabbitmq
                rabbitmq.nack(channel, method.delivery_tag, requeue=False)
            if extra is not None:
                extra(properties, method, case)
            if case != "nack":
                channel.basic_ack(delivery_tag=method.delivery_tag)
            self.pending = None
            tally.add(case, "processed" if case != "nack" else "nacked", case in tally.expected
                      and case not in EXPECTED_ERRORS)

        self.channel.basic_consume(queue, on_message_callback=on_message, auto_ack=False)

    def pump(self, time_limit: float = 0.2) -> None:
        """One BlockingConnection turn; settles a delivery whose handler raised."""
        try:
            self.connection.process_data_events(time_limit=time_limit)
        except Exception as exc:  # noqa: BLE001 - a handler error, or a client failure (re-raised)
            if self.pending is None:
                raise
            channel, tag, case, tally = self.pending
            self.pending = None
            channel.basic_nack(delivery_tag=tag, requeue=False)
            text, ok = outcome_of(case, exc)
            tally.add(case, f"{text}, nacked", ok and case in tally.expected)

    def run_until(self, tallies: list) -> None:
        while not all(tally.done() for tally in tallies):
            self.cfg.check_deadline()
            self.pump()


def rabbit_consumer_role(cfg: Config) -> tuple[int, Any]:
    import pika
    from staffops_otel_helper.ext import rabbitmq

    parameters = rabbit_parameters(cfg)
    main, dlq, linkonly, rpc = cfg.name("main"), cfg.name("dlq"), cfg.name("linkonly"), cfg.name("rpc")
    connection = pika.BlockingConnection(parameters)
    gauge = None
    try:
        consumer = RabbitConsumer(cfg, connection)
        declare = consumer.channel.queue_declare
        if cfg.role == "consumer":
            declare(dlq, durable=True)
            declare(main, durable=True,
                    arguments={"x-dead-letter-exchange": "", "x-dead-letter-routing-key": dlq})
            declare(linkonly, durable=True)
            declare(rpc, durable=True)
            gauge = rabbitmq.register_queue_depth(parameters, [dlq, cfg.name("missing")])
            main_tally = Tally(RABBIT_MAIN)
            rpc_tally = Tally(collections.Counter({"rpc": 1}))

            def reply(properties: Any, _method: Any, case: str) -> None:
                if case != "rpc":
                    return
                if not properties.reply_to:
                    raise RuntimeError("rpc request without reply_to")
                rabbit_publish(consumer.publisher, properties.reply_to, "rpc-reply",
                               correlation_id=properties.correlation_id)

            consumer.consume(main, main_tally)
            consumer.consume(rpc, rpc_tally, reply)
            tallies = [main_tally, rpc_tally]
            touch(cfg, "consumer-ready")
        else:
            declare(linkonly, durable=True)
            tallies = [Tally(LINKONLY)]
            consumer.consume(linkonly, tallies[0])
            touch(cfg, "linkonly-ready")
        consumer.run_until(tallies)
        linger(cfg, consumer.pump)
        failures = sum(tally.verdict() for tally in tallies)
    finally:
        if connection.is_open:
            connection.close()
    return failures, gauge


def rabbit_ring_role(cfg: Config, tracer: Any) -> int:
    import pika
    from opentelemetry import context as otel_context
    from opentelemetry.trace import SpanKind

    connection = pika.BlockingConnection(rabbit_parameters(cfg))
    extra = 0
    try:
        consumer = RabbitConsumer(cfg, connection)
        for index in {cfg.ring_in, cfg.ring_out, cfg.ring_start} - {""}:
            consumer.channel.queue_declare(cfg.ring(index), durable=True)
        tally = Tally(collections.Counter({"ring": cfg.ring_messages}))

        def relay(_properties: Any, _method: Any, case: str) -> None:
            if cfg.ring_out and case == "ring":
                rabbit_publish(consumer.publisher, cfg.ring(cfg.ring_out), "ring")

        consumer.consume(cfg.ring(cfg.ring_in), tally, relay)
        touch(cfg, f"ring-ready-{cfg.lang}")
        if cfg.ring_start:
            wait_files(cfg, [f"ring-ready-{peer}" for peer in cfg.ring_peers], consumer.pump)
            for number in range(1, cfg.ring_messages + 1):
                try:
                    with tracer.start_as_current_span(RING_SPAN, context=otel_context.Context(),
                                                      kind=SpanKind.INTERNAL,
                                                      attributes={"probe.ring.message": number}):
                        rabbit_publish(consumer.publisher, cfg.ring(cfg.ring_start), "ring")
                    log.info("ring message %d: sent", number)
                except Exception as exc:  # noqa: BLE001 - logged by type only
                    extra += 1
                    log.error("ring message %d: send failed (%s)", number, type(exc).__name__)
        consumer.run_until([tally])
        linger(cfg, consumer.pump)
        extra += tally.verdict()
    finally:
        if connection.is_open:
            connection.close()
    return extra


# ── main ──────────────────────────────────────────────────────────────────

def run(cfg: Config) -> tuple[int, Any]:
    """The role's work; returns (unexpected outcomes, a queue-depth gauge to stop after the flush)."""
    import staffops_otel_helper

    tracer = staffops_otel_helper.get_tracer(SCOPE)
    producing = cfg.role in ("producer", "producer-off")
    if cfg.system == "kafka":
        if producing:
            return kafka_producer_role(cfg, tracer), None
        if cfg.role == "ring":
            return kafka_ring_role(cfg, tracer), None
        return kafka_consumer_role(cfg), None
    if producing:
        return rabbit_producer_role(cfg, tracer), None
    if cfg.role == "ring":
        return rabbit_ring_role(cfg, tracer), None
    return rabbit_consumer_role(cfg)


def main() -> int:
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="mqprobe: %(message)s")
    # pika's own log records can quote the connection parameters (the virtual host is a sentinel): the helper
    # exports root-logger records, so pika is silenced entirely.
    logging.getLogger("pika").setLevel(logging.CRITICAL + 1)
    try:
        cfg = settings()
    except ValueError as exc:
        log.error("configuration: %s", exc)
        return 1
    try:
        if cfg.system == "kafka":
            host, _, port = cfg.kafka_bootstrap.rpartition(":")
            wait_tcp(cfg, host, int(port))
        else:
            wait_tcp(cfg, cfg.rabbit_host, cfg.rabbit_port)
    except OSError as exc:
        log.error("broker not reachable: %s", type(exc).__name__)
        return 1

    import staffops_otel_helper

    staffops_otel_helper.setup_telemetry()
    failures = 0
    gauge = None
    try:
        if cfg.system == "rabbitmq":
            from staffops_otel_helper.ext.rabbitmq import instrument_rabbitmq

            # Before any connection exists: the patches are per class, a callback registered earlier has no span.
            if not instrument_rabbitmq(link_only=cfg.role == "linkonly"):
                log.error("instrument_rabbitmq() returned False (see the diagnostics)")
                failures += 1
        if not failures:
            found, gauge = run(cfg)
            failures += found
    except ProbeTimeout:
        log.error("deadline of %d s passed", cfg.timeout_s)
        failures += 1
    except Exception as exc:  # noqa: BLE001 - a client failure: type only (no URL, no credentials)
        log.error("probe failed: %s", type(exc).__name__)
        failures += 1
    finally:
        try:
            staffops_otel_helper.shutdown_telemetry(timeout_ms=15_000)
        except RuntimeError as exc:
            log.error("telemetry shutdown incomplete: %s", type(exc).__name__)
            failures += 1
        if gauge is not None:
            gauge.unregister()
    if failures:
        log.error("done with %d failure(s)", failures)
        return 1
    log.info("done: %s %s", cfg.system, cfg.role)
    return 0


if __name__ == "__main__":
    sys.exit(main())
