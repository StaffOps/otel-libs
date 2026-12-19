"""Kafka and RabbitMQ hops of the Python demo apps (specs/messaging-instrumentation MQ-D25, task MX19).

The api sends every ``ok`` order to Kafka and, through the outbox, to RabbitMQ; the
worker processes both. Both processes declare the whole topology they use (MQ-D25
item 2): at start, after a reconnect and after an unknown-topic or AMQP 404 error,
"already exists" being success. Telemetry comes from the helper's opt-in packages:

- Kafka: ``kafka_producer(conf)`` with a dedicated poll thread that serves the
  delivery reports and completes one future per send; ``kafka_consumer(conf)`` in its
  own thread, ``consumer.process(msg)``, then a synchronous commit (MQ-D25 item 3).
- RabbitMQ: aio-pika, the publisher channel opened with ``publisher_confirms=True,
  on_return_raises=True`` (a returned mandatory message raises, MQ-D25 item 2 r4.3),
  ``Queue.consume`` with ``ack`` / ``nack`` in the worker.

Every flush or close has its own timeout; together they stay within
``BROKER_CLOSE_BUDGET_SECONDS`` (MQ-D25 item 5). An overrun abandons that call (it runs
in a daemon thread or is cancelled) and shutdown goes on. Passwords are read from files
and never logged; connection URLs are never logged either.

Environment: ``DEMO_KAFKA_BOOTSTRAP`` (``demo-kafka:9092``), ``DEMO_RABBITMQ_HOST``
(``demo-rabbitmq``), ``DEMO_RABBITMQ_PORT_AMQP`` (5672), ``DEMO_RABBITMQ_USER`` (``demo``),
``DEMO_RABBITMQ_PASSWORD_FILE``. ``DEMO_KAFKA_PORT`` and ``DEMO_RABBITMQ_PORT`` are never
read: they collide with the Kubernetes service-link variables.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

import democommon as dc

logger = logging.getLogger("demo.brokers")

# Names (MQ-D25 item 1).
KAFKA_TOPIC = f"demo.{dc.LANG}.orders.kafka"
KAFKA_GROUP = f"demo-workers-{dc.LANG}"
KAFKA_API_CLIENT_ID = f"demo-{dc.LANG}-api"
KAFKA_WORKER_CLIENT_ID = f"demo-{dc.LANG}-worker"
RABBIT_EXCHANGE = f"demo.{dc.LANG}.orders.rabbitmq"
RABBIT_QUEUE = RABBIT_EXCHANGE
RABBIT_ROUTING_KEY = "order"
RABBIT_DLX = f"{RABBIT_EXCHANGE}.dlq"
RABBIT_DLQ = RABBIT_DLX
DLQ_MAX_LENGTH = 10
RABBIT_VHOST = "/"

# The api's one bound over both sends (MQ-D25 item 4).
SEND_BOUND_SECONDS = 2.0
# The worker nacks every tenth RabbitMQ message without requeue (MQ-D25 item 5).
NACK_EVERY = 10
OUTBOX_RELAY_SPAN = "demo.outbox.relay"

# Per-call shutdown timeouts (MQ-D25 item 5): together at most BROKER_CLOSE_BUDGET_SECONDS.
KAFKA_FLUSH_TIMEOUT_SECONDS = 0.4      # api: producer flush, done by the poll thread before it exits
KAFKA_CONSUMER_CLOSE_SECONDS = 0.7     # worker: final commit + close, done by the consumer thread
RABBIT_CHANNEL_CLOSE_SECONDS = 0.3
RABBIT_CONNECTION_CLOSE_SECONDS = 0.3
# worker: gauge.unregister() only signals the gauge's thread, which then closes its own pika connection in the
# background; the timeout guards the call itself.
QUEUE_DEPTH_UNREGISTER_SECONDS = 0.2
BROKER_CLOSE_BUDGET_SECONDS = 1.5
# Stopping the RabbitMQ consumer (basic.cancel) happens during the worker's drive grace.
RABBIT_CANCEL_SECONDS = 0.3

# Timeouts and backoff of the declaration loops (one per broker and process).
DECLARE_TIMEOUT_SECONDS = 5.0
CONNECT_TIMEOUT_SECONDS = 5.0
BACKOFF_FIRST_SECONDS = 0.5
BACKOFF_MAX_SECONDS = 10.0
CHECK_EVERY_SECONDS = 0.5
KAFKA_POLL_SECONDS = 0.1
# The api waits for its poll thread at most one poll plus the flush plus this slack.
KAFKA_JOIN_SLACK_SECONDS = 0.05
KAFKA_CONSUMER_POLL_SECONDS = 0.5
# Consumer health (MQ-D25 item 2, k8s01 recovery run): a consumer that holds no partition, or holds one with
# unread messages (or a position past the end) and consumes nothing, for this long is rebuilt. Checked every
# KAFKA_HEALTH_CHECK_SECONDS; each watermark read waits at most KAFKA_WATERMARK_TIMEOUT_SECONDS.
KAFKA_STALL_SECONDS = 60.0
KAFKA_HEALTH_CHECK_SECONDS = 10.0
KAFKA_WATERMARK_TIMEOUT_SECONDS = 1.0
# A message waits at most this long for its delivery report (librdkafka message.timeout.ms), so a send span
# opened while the broker is away still ends with its outcome instead of after the 300 s default.
KAFKA_MESSAGE_TIMEOUT_MS = 10_000

# librdkafka codes after which the topic is declared again and the consumer rebuilt (MQ-D25 item 2):
# UNKNOWN_TOPIC_OR_PART (3), _UNKNOWN_TOPIC (-188), UNKNOWN_TOPIC_ID (100), INCONSISTENT_TOPIC_ID (103).
UNKNOWN_TOPIC_CODES = frozenset({3, -188, 100, 103})
KAFKA_TOPIC_ALREADY_EXISTS = 36
KAFKA_PARTITION_EOF = -191
KAFKA_ALL_BROKERS_DOWN = -187
KAFKA_NO_OFFSET = -168
# AMQP NOT_FOUND: an exchange or queue missing on the broker (closes the channel).
AMQP_NOT_FOUND = 404


class BrokerSendError(Exception):
    """A send that did not reach the broker; ``error.type`` of the demo's WARN record is ``kind``."""

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.__otel_error_type__ = kind


@dataclass(frozen=True)
class RabbitSettings:
    """Where the RabbitMQ broker is; the password stays in memory only."""

    host: str
    port: int
    user: str
    password: str

    def __repr__(self) -> str:  # never print the password
        return f"RabbitSettings(host={self.host!r}, port={self.port}, user={self.user!r})"


def kafka_bootstrap(environ: dict[str, str] | None = None) -> str:
    env = os.environ if environ is None else environ
    return env.get("DEMO_KAFKA_BOOTSTRAP", "").strip() or "demo-kafka:9092"


def rabbit_settings(environ: dict[str, str] | None = None) -> RabbitSettings:
    env = os.environ if environ is None else environ
    return RabbitSettings(
        host=env.get("DEMO_RABBITMQ_HOST", "").strip() or "demo-rabbitmq",
        port=dc.env_port("DEMO_RABBITMQ_PORT_AMQP", 5672, environ),
        user=env.get("DEMO_RABBITMQ_USER", "").strip() or "demo",
        password=dc.read_secret_file(env.get("DEMO_RABBITMQ_PASSWORD_FILE"), "DEMO_RABBITMQ_PASSWORD_FILE"),
    )


def order_body(order_id: str, scenario: str) -> bytes:
    return json.dumps({"order_id": order_id, "scenario": scenario}, separators=(",", ":")).encode()


def parse_body(value: Any) -> dict:
    """The order fields of a message body; an unreadable body gives empty fields (logged, never raised)."""
    try:
        data = json.loads(value)
    except (TypeError, ValueError):
        return {"order_id": "", "scenario": ""}
    if not isinstance(data, dict):
        return {"order_id": "", "scenario": ""}
    return {"order_id": str(data.get("order_id", "")), "scenario": str(data.get("scenario", ""))}


def _error_code(error: Any) -> Any:
    try:
        return error.code()
    except Exception:  # noqa: BLE001 - not a KafkaError
        return None


def kafka_error_type(error: Any) -> str:
    """``error.type`` of a ``KafkaError``, as the helper's send span has it (protocol names, MQ-D11)."""
    from staffops_otel_helper.ext import kafka

    return kafka.kafka_error_type(error)


def send_error_type(system: str, exc: BaseException) -> str:
    """``error.type`` of a failed send, as the helper's send span names it (MQ-D11): the Kafka protocol or
    librdkafka name (``BufferError`` -> ``_QUEUE_FULL``), the RabbitMQ reply name (a return -> ``no-route``,
    a confirm nack -> ``broker-nack``); a ``BrokerSendError`` keeps its pinned kind."""
    if isinstance(exc, BrokerSendError):
        return dc.error_type(exc)
    if system == "kafka":
        from staffops_otel_helper.ext import kafka

        return kafka.send_error_type(exc)
    from staffops_otel_helper.ext import rabbitmq

    return rabbitmq.send_error_type(exc)


def _exception_code(exc: BaseException) -> Any:
    return _error_code(exc.args[0]) if exc.args else None


class Backoff:
    """Delays of a declaration loop: 0.5 s doubling up to 10 s, back to 0.5 s after a success."""

    def __init__(self, first: float = BACKOFF_FIRST_SECONDS, cap: float = BACKOFF_MAX_SECONDS) -> None:
        self.first, self.cap, self.current = first, cap, first

    def next(self) -> float:
        delay, self.current = self.current, min(self.current * 2, self.cap)
        return delay

    def reset(self) -> None:
        self.current = self.first


class _Streak:
    """One WARN when a loop starts failing, one INFO when it works again (no line per retry)."""

    def __init__(self, what: str) -> None:
        self.what, self.failing = what, False

    def failed(self, exc: BaseException | str) -> None:
        if not self.failing:
            self.failing = True
            kind = exc if isinstance(exc, str) else dc.error_type(exc)
            logger.warning("%s failed, retrying", self.what, extra={"error.type": kind})

    def recovered(self) -> None:
        if self.failing:
            self.failing = False
            logger.info("%s recovered", self.what)


def run_bounded(fn: Callable[[], Any], timeout: float, what: str) -> bool:
    """Run ``fn`` in a daemon thread and wait at most ``timeout`` s; an overrun is abandoned with one WARN.

    A daemon thread, not the event loop's default executor: ``asyncio.run`` waits for that executor's
    threads at exit, so an abandoned call there would hold the process past the pod grace.
    """
    failure: list[BaseException] = []

    def target() -> None:
        try:
            fn()
        except BaseException as e:  # noqa: BLE001 - reported below
            failure.append(e)

    thread = threading.Thread(target=target, name=f"close-{what}", daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        logger.warning("shutdown step abandoned", extra={"demo.step": what, "demo.timeout_seconds": timeout})
        return False
    if failure:
        logger.warning("shutdown step failed", extra={"demo.step": what, "error.type": dc.error_type(failure[0])})
        return False
    return True


async def await_bounded(awaitable: Awaitable, timeout: float, what: str) -> bool:
    """Await with a timeout; an overrun or a failure is one WARN and shutdown goes on."""
    try:
        await asyncio.wait_for(awaitable, timeout)
    except asyncio.TimeoutError:
        logger.warning("shutdown step abandoned", extra={"demo.step": what, "demo.timeout_seconds": timeout})
        return False
    except Exception as e:  # noqa: BLE001
        logger.warning("shutdown step failed", extra={"demo.step": what, "error.type": dc.error_type(e)})
        return False
    return True


# ── Kafka ─────────────────────────────────────────────────────────────────

def kafka_admin(bootstrap: str, client_id: str) -> Any:  # pragma: no cover - needs confluent-kafka and a broker
    from confluent_kafka.admin import AdminClient

    return AdminClient({"bootstrap.servers": bootstrap, "client.id": client_id})


def _new_topic() -> Any:  # pragma: no cover - needs confluent-kafka
    from confluent_kafka.admin import NewTopic

    return NewTopic(KAFKA_TOPIC, num_partitions=1, replication_factor=1)


def declare_kafka_topic(admin: Any, new_topic: Callable[[], Any] = _new_topic,
                        timeout: float = DECLARE_TIMEOUT_SECONDS) -> bool:
    """Create the topic (1 partition, replication 1); return True when created, False when it existed.

    "Already exists" is success (MQ-D25 item 2); any other failure raises.
    """
    futures = admin.create_topics([new_topic()], operation_timeout=timeout, request_timeout=timeout)
    try:
        futures[KAFKA_TOPIC].result(timeout=timeout)
    except Exception as e:
        if _exception_code(e) == KAFKA_TOPIC_ALREADY_EXISTS:
            return False
        raise
    return True


def producer_conf(bootstrap: str, error_cb: Callable[[Any], None]) -> dict:
    return {"bootstrap.servers": bootstrap, "client.id": KAFKA_API_CLIENT_ID, "acks": "all",
            "message.timeout.ms": KAFKA_MESSAGE_TIMEOUT_MS, "error_cb": error_cb}


def consumer_conf(bootstrap: str) -> dict:
    return {"bootstrap.servers": bootstrap, "client.id": KAFKA_WORKER_CLIENT_ID, "group.id": KAFKA_GROUP,
            "enable.auto.commit": False, "auto.offset.reset": "earliest"}


def _settle_future(future: asyncio.Future, error: Any) -> None:
    if not future.done():
        future.set_result(error)


class KafkaSender:
    """The api's Kafka hop: one producer, a poll thread serving delivery reports, a declaration thread.

    ``declared`` is set after the first successful declaration and stays set (the api's readiness is
    latched, MQ-D25 item 2).
    """

    def __init__(self, producer: Any, admin: Any, *, new_topic: Callable[[], Any] = _new_topic,
                 poll_seconds: float = KAFKA_POLL_SECONDS, flush_seconds: float = KAFKA_FLUSH_TIMEOUT_SECONDS,
                 backoff: Backoff | None = None) -> None:
        self.producer = producer
        self._admin = admin
        self._new_topic = new_topic
        self._poll_seconds = poll_seconds
        self._flush_seconds = flush_seconds
        self._backoff = backoff or Backoff()
        self.declared = threading.Event()
        self._redeclare = threading.Event()
        self._redeclare.set()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    @classmethod
    def from_env(cls, bootstrap: str) -> KafkaSender:  # pragma: no cover - needs confluent-kafka
        from staffops_otel_helper.ext.kafka import kafka_producer

        sender = cls(None, kafka_admin(bootstrap, KAFKA_API_CLIENT_ID))
        sender.producer = kafka_producer(producer_conf(bootstrap, sender.on_client_error))
        return sender

    def start(self) -> None:
        for name, target in (("kafka-poll", self._poll_loop), ("kafka-declare", self._declare_loop)):
            thread = threading.Thread(target=target, name=name, daemon=True)
            thread.start()
            self._threads.append(thread)

    def redeclare(self) -> None:
        """Ask the declaration thread to declare the topic again (unknown topic, brokers back)."""
        self._redeclare.set()

    def on_client_error(self, error: Any) -> None:
        """librdkafka ``error_cb``: when every broker went away, declare again once they answer."""
        if _error_code(error) == KAFKA_ALL_BROKERS_DOWN:
            self.redeclare()

    def _declare_loop(self) -> None:
        streak = _Streak("kafka topic declaration")
        while not self._stop.is_set():
            self._redeclare.wait()
            if self._stop.is_set():
                return
            # Cleared before the call: a request that arrives during it (unknown topic) is not lost.
            self._redeclare.clear()
            try:
                declare_kafka_topic(self._admin, self._new_topic)
            except Exception as e:  # noqa: BLE001 - broker away: retry with backoff
                self._redeclare.set()
                streak.failed(e)
                self._stop.wait(self._backoff.next())
                continue
            streak.recovered()
            self._backoff.reset()
            if not self.declared.is_set():
                logger.info("kafka topic declared", extra={"messaging.destination.name": KAFKA_TOPIC})
            self.declared.set()

    def _poll_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.producer.poll(self._poll_seconds)
            except Exception as e:  # noqa: BLE001 - keep serving reports
                logger.warning("kafka poll failed", extra={"error.type": dc.error_type(e)})
                self._stop.wait(self._poll_seconds)
        # Flush the producer (MQ-D25 item 5) from the thread that served the reports.
        try:
            remaining = self.producer.flush(self._flush_seconds)
        except Exception as e:  # noqa: BLE001
            logger.warning("shutdown step failed", extra={"demo.step": "kafka-flush", "error.type": dc.error_type(e)})
            return
        if remaining:
            logger.warning("kafka messages not delivered at shutdown", extra={"demo.messages": remaining})

    async def send(self, value: bytes) -> None:
        """Produce one message and wait for its delivery report; raise ``BrokerSendError`` on a failure."""
        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()

        def delivered(error: Any, message: Any) -> None:  # runs on the poll thread
            if error is not None and _error_code(error) in UNKNOWN_TOPIC_CODES:
                self.redeclare()
            try:
                loop.call_soon_threadsafe(_settle_future, future, error)
            except RuntimeError:  # the loop closed at shutdown: nobody waits any more
                pass

        try:
            self.producer.produce(KAFKA_TOPIC, value=value, on_delivery=delivered)
        except Exception as e:
            if _exception_code(e) in UNKNOWN_TOPIC_CODES:
                self.redeclare()
            raise
        error = await future
        if error is not None:
            raise BrokerSendError(kafka_error_type(error))

    def close(self) -> None:
        """Stop both threads; the poll thread flushes first (at most the flush timeout, then abandoned)."""
        self._stop.set()
        self._redeclare.set()  # wake the declaration thread
        poll = next((t for t in self._threads if t.name == "kafka-poll"), None)
        if poll is not None:
            # The thread may be inside one poll() when stopped, then flushes.
            timeout = self._poll_seconds + self._flush_seconds + KAFKA_JOIN_SLACK_SECONDS
            poll.join(timeout)
            if poll.is_alive():
                logger.warning("shutdown step abandoned",
                               extra={"demo.step": "kafka-flush", "demo.timeout_seconds": timeout})


class KafkaWorker:
    """The worker's Kafka hop: a consumer in its own thread (MQ-D25 item 3).

    Per message: ``consumer.process(msg)`` around ``handle``, then a synchronous commit. After an
    unknown-topic or topic-id error the consumer is closed, the topic declared again and a new consumer
    built (MQ-D25 item 2). At stop the current message and its commit finish, then one more commit and the
    close run in the same thread; :meth:`join` waits for them at most ``KAFKA_CONSUMER_CLOSE_SECONDS``.
    """

    def __init__(self, consumer_factory: Callable[[], Any], admin: Any, handle: Callable[[dict], None], *,
                 new_topic: Callable[[], Any] = _new_topic, poll_seconds: float = KAFKA_CONSUMER_POLL_SECONDS,
                 backoff: Backoff | None = None, stall_seconds: float = KAFKA_STALL_SECONDS,
                 check_every: float = KAFKA_HEALTH_CHECK_SECONDS,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._stall_seconds = stall_seconds
        self._check_every = check_every
        self._clock = clock
        self._factory = consumer_factory
        self._admin = admin
        self._handle = handle
        self._new_topic = new_topic
        self._poll_seconds = poll_seconds
        self._backoff = backoff or Backoff()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.processed = 0
        self.rebuilds = 0
        self.rebuild_reasons: list[str] = []
        self._rebuild_streak = _Streak("kafka consumer")

    @classmethod
    def from_env(cls, bootstrap: str, handle: Callable[[dict], None]) -> KafkaWorker:  # pragma: no cover
        from staffops_otel_helper.ext.kafka import kafka_consumer

        return cls(lambda: kafka_consumer(consumer_conf(bootstrap)),
                   kafka_admin(bootstrap, KAFKA_WORKER_CLIENT_ID), handle)

    def start(self) -> None:
        self._thread = threading.Thread(target=self.run, name="kafka-consumer", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def join(self, timeout: float = KAFKA_CONSUMER_CLOSE_SECONDS) -> bool:
        if self._thread is None:
            return True
        self._thread.join(timeout)
        if self._thread.is_alive():
            logger.warning("shutdown step abandoned",
                           extra={"demo.step": "kafka-consumer-close", "demo.timeout_seconds": timeout})
            return False
        return True

    def _declare(self, streak: _Streak) -> bool:
        try:
            declare_kafka_topic(self._admin, self._new_topic)
        except Exception as e:  # noqa: BLE001 - broker away: retry with backoff
            streak.failed(e)
            self._stop.wait(self._backoff.next())
            return False
        streak.recovered()
        return True

    def run(self) -> None:
        """The backoff grows over declaration failures and rebuilds; it is reset only once a message was
        consumed, so a topic that keeps vanishing does not make a tight rebuild loop."""
        streak = _Streak("kafka topic declaration")
        self._rebuild_streak = _Streak("kafka consumer")
        declare = True
        while not self._stop.is_set():
            if declare and not self._declare(streak):
                continue
            declare = False
            consumer = None
            try:
                consumer = self._factory()
                consumer.subscribe([KAFKA_TOPIC])
            except Exception as e:  # noqa: BLE001
                streak.failed(e)
                if consumer is not None:
                    self._close(consumer, commit=False)
                self._stop.wait(self._backoff.next())
                continue
            reason = self._consume(consumer)
            if reason is not None:
                self.rebuilds += 1
                self.rebuild_reasons.append(reason)
                if not self._rebuild_streak.failing:
                    text = ("kafka topic unknown, declaring it again" if reason == "unknown-topic"
                            else "kafka consumer stalled, declaring the topic and rebuilding it")
                    logger.warning(text, extra={"messaging.destination.name": KAFKA_TOPIC, "demo.reason": reason})
                self._rebuild_streak.failing = True  # one WARN per series of rebuilds
                self._close(consumer, commit=False)
                self._stop.wait(self._backoff.next())
                declare = True
            else:
                self._close(consumer, commit=True)

    def _health(self, consumer: Any, now: float, state: dict) -> str | None:
        """Why the consumer must be rebuilt, or None (see KAFKA_STALL_SECONDS).

        A recreated topic need not surface as an error: on k8s01 the consumer rejoined its group the second
        the api recreated the topic, librdkafka logged "partition count changed from 1 to 0", and it then
        consumed nothing, without an error (it can keep the deleted topic's id). So the thread also checks
        what it holds: no assignment for the stall time, or an assignment with unread messages (position
        behind the high watermark, or past it after a recreation) and nothing consumed for the stall time.
        """
        try:
            assignment = list(consumer.assignment() or ())
        except Exception:  # noqa: BLE001 - a closed or broken client: the next poll says more
            return None
        if not assignment:
            if state["unassigned_since"] is None:
                state["unassigned_since"] = now
            elif now - state["unassigned_since"] >= self._stall_seconds:
                return "no-assignment"
            return None
        state["unassigned_since"] = None
        if now - state["progress_at"] < self._stall_seconds:
            return None
        for tp in assignment:
            try:
                low, high = consumer.get_watermark_offsets(tp, timeout=KAFKA_WATERMARK_TIMEOUT_SECONDS,
                                                           cached=False)
                (current,) = consumer.position([tp])
                position = current.offset
            except Exception:  # noqa: BLE001 - broker away: the poll loop and the declaration handle it
                continue
            behind = position < high if position >= 0 else high > low
            if behind or position > high:
                return "stalled"
        return None

    def _consume(self, consumer: Any) -> str | None:
        """Poll until stopped; the reason to rebuild the consumer (``unknown-topic``, ``no-assignment``,
        ``stalled``), or None when stopped."""
        now = self._clock()
        state = {"unassigned_since": None, "progress_at": now, "checked_at": now}
        while not self._stop.is_set():
            now = self._clock()
            if now - state["checked_at"] >= self._check_every:
                state["checked_at"] = now
                reason = self._health(consumer, now, state)
                if reason is not None:
                    return reason
            try:
                message = consumer.poll(self._poll_seconds)
            except Exception as e:  # noqa: BLE001
                logger.warning("kafka poll failed", extra={"error.type": dc.error_type(e)})
                self._stop.wait(self._poll_seconds)
                continue
            if message is None:
                continue
            error = message.error()
            if error is not None:
                code = _error_code(error)
                if code in UNKNOWN_TOPIC_CODES:
                    return "unknown-topic"
                if code != KAFKA_PARTITION_EOF:
                    logger.warning("kafka consumer error", extra={"error.type": kafka_error_type(error)})
                continue
            state["progress_at"] = self._clock()
            fields = parse_body(message.value())
            try:
                with consumer.process(message):  # the helper marks its span and writes the record
                    self._handle(fields)
            except Exception as e:  # noqa: BLE001 - one bad message must not stop the consumer thread
                logger.warning("kafka message handling failed", extra={"error.type": dc.error_type(e)})
            else:
                self.processed += 1
                self._backoff.reset()
                self._rebuild_streak.recovered()
            try:
                consumer.commit(message=message, asynchronous=False)
            except Exception as e:  # noqa: BLE001 - redelivered later, which the soak margin allows
                logger.warning("kafka commit failed", extra={"error.type": dc.error_type(e)})
        return None

    @staticmethod
    def _close(consumer: Any, commit: bool) -> None:
        if commit:
            try:
                # One more commit on shutdown (MQ-D25 item 2); nothing stored to commit is not a failure.
                consumer.commit(asynchronous=False)
            except Exception as e:  # noqa: BLE001
                if _exception_code(e) != KAFKA_NO_OFFSET:
                    logger.warning("kafka commit failed", extra={"error.type": dc.error_type(e)})
        try:
            consumer.close()
        except Exception as e:  # noqa: BLE001
            logger.warning("shutdown step failed",
                           extra={"demo.step": "kafka-consumer-close", "error.type": dc.error_type(e)})


# ── RabbitMQ ──────────────────────────────────────────────────────────────

async def declare_rabbit_topology(channel: Any) -> tuple[Any, Any]:
    """Declare everything both apps use (MQ-D25 item 2 r4.3); return (exchange, queue).

    The direct exchange, the queue with ``x-dead-letter-exchange`` = the fanout DLX, its binding
    ``order``, the DLX, the dead-letter queue (``x-max-length`` 10) and its binding. Arguments are the
    same in the api and the worker, so a redeclaration is idempotent ("already exists" is success).
    """
    exchange = await channel.declare_exchange(RABBIT_EXCHANGE, "direct", durable=True)
    dlx = await channel.declare_exchange(RABBIT_DLX, "fanout", durable=True)
    queue = await channel.declare_queue(RABBIT_QUEUE, durable=True,
                                        arguments={"x-dead-letter-exchange": RABBIT_DLX})
    dlq = await channel.declare_queue(RABBIT_DLQ, durable=True, arguments={"x-max-length": DLQ_MAX_LENGTH})
    await queue.bind(exchange, routing_key=RABBIT_ROUTING_KEY)
    await dlq.bind(dlx, routing_key="")
    return exchange, queue


def rabbit_connector(settings: RabbitSettings) -> Callable[[], Awaitable[Any]]:  # pragma: no cover - needs a broker
    async def connect() -> Any:
        import aio_pika

        return await aio_pika.connect(host=settings.host, port=settings.port, login=settings.user,
                                      password=settings.password, virtualhost=RABBIT_VHOST,
                                      timeout=CONNECT_TIMEOUT_SECONDS)

    return connect


def _not_found(exc: BaseException) -> bool:
    """An AMQP 404 (aiormq ``ChannelNotFoundEntity``, or a reply code of 404)."""
    if any(c.__name__ == "ChannelNotFoundEntity" for c in type(exc).__mro__):
        return True
    code = getattr(exc, "reply_code", None)
    if code is None and exc.args and isinstance(exc.args[0], int):
        code = exc.args[0]
    return code == AMQP_NOT_FOUND


class RabbitLink:
    """One RabbitMQ connection, channel and topology, kept by one declaration loop (MQ-D25 item 2).

    The api passes no ``on_message`` and publishes through :meth:`publish` (publisher confirms, returns
    raise); the worker passes ``on_message``, which is registered with ``Queue.consume`` after every
    declaration. ``declared`` is latched after the first declaration.

    Known limit: a queue deleted while the connection stays up makes the broker send ``basic.cancel``
    to the worker's consumer; the channel stays open, so this loop does not notice and the worker
    receives nothing until the connection or channel is lost (a broker restart, the case of the soak).
    Deleting demo queues by hand needs a worker restart.
    """

    def __init__(self, connect: Callable[[], Awaitable[Any]], *,
                 on_message: Callable[[Any], Awaitable[None]] | None = None, prefetch: int = 10,
                 check_every: float = CHECK_EVERY_SECONDS, backoff: Backoff | None = None) -> None:
        self._connect = connect
        self._on_message = on_message
        self._prefetch = prefetch
        self._check_every = check_every
        self._backoff = backoff or Backoff()
        self._lost = asyncio.Event()
        self.declared = False
        self.declarations = 0
        self.exchange: Any = None
        self._connection: Any = None
        self._channel: Any = None
        self._queue: Any = None
        self._tag: Any = None

    def lost(self) -> None:
        """Declare again: the channel or the connection is gone, or the broker answered 404."""
        self._lost.set()

    async def run(self, stop: asyncio.Event) -> None:
        streak = _Streak("rabbitmq declaration")
        while not stop.is_set():
            try:
                await self._open()
            except Exception as e:  # noqa: BLE001 - broker away: retry with backoff
                streak.failed(e)
                await self._drop()
                await _wait(stop, self._backoff.next())
                continue
            streak.recovered()
            self._backoff.reset()
            while not stop.is_set() and not self._broken():
                await _wait(stop, self._check_every)
            if stop.is_set():
                break
            logger.warning("rabbitmq connection lost, declaring again",
                           extra={"messaging.destination.name": RABBIT_EXCHANGE})
            await self._drop()
        await self._stop_consumer()

    def _broken(self) -> bool:
        if self._lost.is_set():
            return True
        for item in (self._channel, self._connection):
            if item is not None and getattr(item, "is_closed", False):
                return True
        return False

    async def _open(self) -> None:
        self._lost.clear()
        self._connection = await self._connect()
        if self._on_message is None:
            # A returned mandatory message is a send failure (MQ-D25 item 2): aio-pika's default is False.
            self._channel = await self._connection.channel(publisher_confirms=True, on_return_raises=True)
        else:
            self._channel = await self._connection.channel()
            await self._channel.set_qos(prefetch_count=self._prefetch)
        exchange, queue = await declare_rabbit_topology(self._channel)
        if self._on_message is not None:
            self._queue = queue
            self._tag = await queue.consume(self._on_message)
        self.exchange = exchange
        self.declarations += 1
        if not self.declared:
            logger.info("rabbitmq topology declared", extra={"messaging.destination.name": RABBIT_EXCHANGE})
        self.declared = True

    async def _drop(self) -> None:
        """Forget the broken connection; closing it is best effort."""
        self.exchange = None
        self._queue = self._tag = None
        channel, connection, self._channel, self._connection = self._channel, self._connection, None, None
        for item, timeout in ((channel, RABBIT_CHANNEL_CLOSE_SECONDS), (connection, RABBIT_CONNECTION_CLOSE_SECONDS)):
            if item is not None and not getattr(item, "is_closed", False):
                try:
                    await asyncio.wait_for(item.close(), timeout)
                except Exception:  # noqa: BLE001 - already broken
                    pass

    async def _stop_consumer(self) -> None:
        """Stop receiving (basic.cancel); the message in progress finishes in its own task."""
        queue, tag, self._queue, self._tag = self._queue, self._tag, None, None
        if queue is not None and tag is not None:
            await await_bounded(queue.cancel(tag), RABBIT_CANCEL_SECONDS, "rabbitmq-cancel")

    async def publish(self, body: bytes) -> None:
        """Publish one mandatory message and wait for the broker's confirmation (MQ-D25 items 2, 3).

        Raises the client's error on a nack, a return or a closed channel; a 404 asks the loop to
        declare again.
        """
        exchange = self.exchange
        if exchange is None:
            raise BrokerSendError("rabbitmq-unavailable")
        import aio_pika

        message = aio_pika.Message(body, content_type="application/json", message_id=uuid.uuid4().hex)
        try:
            await exchange.publish(message, routing_key=RABBIT_ROUTING_KEY, mandatory=True)
        except Exception as e:
            if _not_found(e):
                self.lost()
            raise

    async def close(self) -> None:
        """Channels before the connection (MQ-D25 item 5, MX15), each with its own timeout."""
        self.exchange = None
        channel, connection, self._channel, self._connection = self._channel, self._connection, None, None
        if channel is not None:
            await await_bounded(channel.close(), RABBIT_CHANNEL_CLOSE_SECONDS, "rabbitmq-channel-close")
        if connection is not None:
            await await_bounded(connection.close(), RABBIT_CONNECTION_CLOSE_SECONDS, "rabbitmq-connection-close")


async def _wait(stop: asyncio.Event, seconds: float) -> None:
    try:
        await asyncio.wait_for(stop.wait(), timeout=seconds)
    except asyncio.TimeoutError:
        pass


class DeadLetterEvery:
    """The worker's RabbitMQ consumer: every ``every``-th message is nacked without requeue (MQ-D25 item 5).

    Runs inside the helper's automatic process span (``Queue.consume`` callback), so the log record and
    the settlement attributes belong to that span.
    """

    def __init__(self, every: int = NACK_EVERY) -> None:
        self.every = every
        self.received = 0

    async def __call__(self, message: Any) -> None:
        self.received += 1
        fields = parse_body(message.body)
        extra = {"order.id": fields["order_id"], "demo.scenario": fields["scenario"],
                 "messaging.system.name": "rabbitmq"}
        if self.received % self.every == 0:
            logger.info("order event dead-lettered", extra=extra)
            await message.nack(requeue=False)
        else:
            logger.info("order event processed", extra=extra)
            await message.ack()


def register_dlq_gauge(settings: RabbitSettings) -> Any:  # pragma: no cover - needs pika
    """``otelhelper.rabbitmq.queue.messages`` on the dead-letter queue (MQ-D25 item 5)."""
    import pika

    from staffops_otel_helper.ext.rabbitmq import register_queue_depth

    parameters = pika.ConnectionParameters(host=settings.host, port=settings.port, virtual_host=RABBIT_VHOST,
                                           credentials=pika.PlainCredentials(settings.user, settings.password))
    return register_queue_depth(parameters, [RABBIT_DLQ])
