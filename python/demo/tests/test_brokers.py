"""demobrokers: names, declaration (all objects, idempotent, again after 404 / unknown topic),
the Kafka sender and consumer threads, the RabbitMQ link, the every-10th nack, bounded closes
(specs/messaging-instrumentation MQ-D25 items 1-5)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import time
from types import SimpleNamespace

import pytest

import demobrokers as mb
import democommon as dc

def fast_backoff() -> mb.Backoff:
    return mb.Backoff(first=0.001, cap=0.002)


def wait_until(predicate, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.002)
    return predicate()


# ── names and settings ────────────────────────────────────────────────────

def test_names_follow_mq_d25_item_1():
    assert mb.KAFKA_TOPIC == "demo.python.orders.kafka"
    assert mb.KAFKA_GROUP == "demo-workers-python"
    assert (mb.KAFKA_API_CLIENT_ID, mb.KAFKA_WORKER_CLIENT_ID) == ("demo-python-api", "demo-python-worker")
    assert mb.RABBIT_EXCHANGE == mb.RABBIT_QUEUE == "demo.python.orders.rabbitmq"
    assert mb.RABBIT_DLX == mb.RABBIT_DLQ == "demo.python.orders.rabbitmq.dlq"
    assert (mb.RABBIT_ROUTING_KEY, mb.DLQ_MAX_LENGTH, mb.NACK_EVERY) == ("order", 10, 10)
    assert mb.SEND_BOUND_SECONDS == 2.0


def test_close_timeouts_fit_the_budget():
    api = mb.KAFKA_POLL_SECONDS + mb.KAFKA_FLUSH_TIMEOUT_SECONDS + mb.KAFKA_JOIN_SLACK_SECONDS \
        + mb.RABBIT_CANCEL_SECONDS \
        + mb.RABBIT_CHANNEL_CLOSE_SECONDS + mb.RABBIT_CONNECTION_CLOSE_SECONDS
    worker = mb.KAFKA_CONSUMER_CLOSE_SECONDS + mb.RABBIT_CHANNEL_CLOSE_SECONDS \
        + mb.RABBIT_CONNECTION_CLOSE_SECONDS + mb.QUEUE_DEPTH_UNREGISTER_SECONDS
    assert api <= mb.BROKER_CLOSE_BUDGET_SECONDS + 1e-9
    assert worker <= mb.BROKER_CLOSE_BUDGET_SECONDS + 1e-9
    assert mb.BROKER_CLOSE_BUDGET_SECONDS == 1.5


def test_settings_from_env_never_read_the_service_link_ports(tmp_path, caplog):
    pw = tmp_path / "rmq"
    pw.write_text("s3cret\n")
    env = {"DEMO_RABBITMQ_HOST": "rmq.test", "DEMO_RABBITMQ_PORT_AMQP": "5673", "DEMO_RABBITMQ_USER": "u1",
           "DEMO_RABBITMQ_PASSWORD_FILE": str(pw), "DEMO_RABBITMQ_PORT": "tcp://10.0.0.1:5672",
           "DEMO_KAFKA_PORT": "tcp://10.0.0.2:9092", "DEMO_KAFKA_BOOTSTRAP": " kafka.test:9093 "}
    s = mb.rabbit_settings(env)
    assert (s.host, s.port, s.user, s.password) == ("rmq.test", 5673, "u1", "s3cret")
    assert "s3cret" not in repr(s)
    assert mb.kafka_bootstrap(env) == "kafka.test:9093"
    assert mb.kafka_bootstrap({}) == "demo-kafka:9092"
    d = mb.rabbit_settings({"DEMO_RABBITMQ_PASSWORD_FILE": str(pw)})
    assert (d.host, d.port, d.user) == ("demo-rabbitmq", 5672, "demo")
    with pytest.raises(RuntimeError, match="DEMO_RABBITMQ_PASSWORD_FILE"):
        mb.rabbit_settings({})


def test_client_configurations():
    cb = lambda e: None  # noqa: E731
    assert mb.producer_conf("k:9092", cb) == {
        "bootstrap.servers": "k:9092", "client.id": "demo-python-api", "acks": "all",
        "message.timeout.ms": mb.KAFKA_MESSAGE_TIMEOUT_MS, "error_cb": cb}
    assert mb.consumer_conf("k:9092") == {
        "bootstrap.servers": "k:9092", "client.id": "demo-python-worker", "group.id": "demo-workers-python",
        "enable.auto.commit": False, "auto.offset.reset": "earliest"}


@pytest.mark.parametrize("value, want", [
    (b'{"order_id":"ok-1","scenario":"ok"}', {"order_id": "ok-1", "scenario": "ok"}),
    (b"not json", {"order_id": "", "scenario": ""}),
    (b"[1]", {"order_id": "", "scenario": ""}),
    (None, {"order_id": "", "scenario": ""}),
])
def test_parse_body(value, want):
    assert mb.parse_body(value) == want


def test_order_body_round_trip():
    assert mb.parse_body(mb.order_body("ok-7", "ok")) == {"order_id": "ok-7", "scenario": "ok"}


def test_backoff_doubles_up_to_the_cap_and_resets():
    b = mb.Backoff(first=0.5, cap=2.0)
    assert [b.next() for _ in range(4)] == [0.5, 1.0, 2.0, 2.0]
    b.reset()
    assert b.next() == 0.5


def test_broker_send_error_pins_its_error_type():
    e = mb.BrokerSendError("_MSG_TIMED_OUT")
    assert dc.error_type(e) == "_MSG_TIMED_OUT"


# ── bounded shutdown steps ────────────────────────────────────────────────

def test_run_bounded_ok_overrun_and_failure(caplog):
    assert mb.run_bounded(lambda: None, 0.5, "fast") is True
    release = threading.Event()
    assert mb.run_bounded(lambda: release.wait(2), 0.01, "slow") is False
    release.set()

    def boom():
        raise ConnectionError("x")

    assert mb.run_bounded(boom, 0.5, "boom") is False
    steps = [(r.getMessage(), r.__dict__["demo.step"]) for r in caplog.records]
    assert ("shutdown step abandoned", "slow") in steps and ("shutdown step failed", "boom") in steps


def test_await_bounded_ok_overrun_and_failure(caplog):
    async def go():
        async def fail():
            raise ConnectionError("x")

        return (await mb.await_bounded(asyncio.sleep(0), 0.5, "ok"),
                await mb.await_bounded(asyncio.sleep(5), 0.01, "slow"),
                await mb.await_bounded(fail(), 0.5, "fail"))

    assert asyncio.run(go()) == (True, False, False)
    assert [r.__dict__["demo.step"] for r in caplog.records] == ["slow", "fail"]


# ── Kafka declaration ─────────────────────────────────────────────────────

class KErr:
    def __init__(self, code, name="ERR"):
        self._code, self._name = code, name

    def code(self):
        return self._code

    def name(self):
        return self._name


class KafkaException(Exception):
    pass


class FakeFuture:
    def __init__(self, error=None):
        self.error = error

    def result(self, timeout=None):
        assert timeout == mb.DECLARE_TIMEOUT_SECONDS
        if self.error is not None:
            raise self.error


class FakeAdmin:
    """create_topics answers from ``outcomes`` in order (None = created), then created."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    def create_topics(self, topics, operation_timeout=None, request_timeout=None):
        self.calls.append((topics, operation_timeout, request_timeout))
        outcome = self.outcomes.pop(0) if self.outcomes else None
        if isinstance(outcome, BaseException) and not isinstance(outcome, KafkaException):
            raise outcome
        return {mb.KAFKA_TOPIC: FakeFuture(outcome)}


def new_topic():
    return ("topic", mb.KAFKA_TOPIC, 1, 1)


def test_declare_kafka_topic_created_existing_and_failing():
    admin = FakeAdmin(None, KafkaException(KErr(mb.KAFKA_TOPIC_ALREADY_EXISTS)), KafkaException(KErr(7)))
    assert mb.declare_kafka_topic(admin, new_topic) is True
    assert mb.declare_kafka_topic(admin, new_topic) is False  # "already exists" is success
    with pytest.raises(KafkaException):
        mb.declare_kafka_topic(admin, new_topic)
    assert admin.calls[0] == ([new_topic()], mb.DECLARE_TIMEOUT_SECONDS, mb.DECLARE_TIMEOUT_SECONDS)


# ── Kafka sender (api) ────────────────────────────────────────────────────

class FakeProducer:
    """produce() queues a report; poll() serves them on the calling thread (the poll thread)."""

    def __init__(self, outcome=None, produce_error=None, remaining=0):
        self.outcome, self.produce_error, self.remaining = outcome, produce_error, remaining
        self.produced, self.flushes = [], []
        self._queue: list = []
        self._lock = threading.Lock()
        self.poll_threads = set()

    def produce(self, topic, value=None, on_delivery=None):
        if self.produce_error is not None:
            raise self.produce_error
        self.produced.append((topic, value))
        with self._lock:
            self._queue.append(on_delivery)

    def poll(self, timeout):
        self.poll_threads.add(threading.current_thread().name)
        with self._lock:
            ready, self._queue = self._queue, []
        for cb in ready:
            if self.outcome != "never":
                cb(self.outcome, SimpleNamespace())
        if not ready:
            time.sleep(min(timeout, 0.005))
        return len(ready)

    def flush(self, timeout):
        self.flushes.append(timeout)
        return self.remaining


def make_sender(producer, admin=None):
    return mb.KafkaSender(producer, admin or FakeAdmin(), new_topic=new_topic, poll_seconds=0.005,
                          flush_seconds=0.05, backoff=fast_backoff())


def test_sender_declares_then_sends_through_the_poll_thread():
    producer = FakeProducer()
    admin = FakeAdmin(ConnectionError("down"), None)
    sender = make_sender(producer, admin)
    sender.start()
    try:
        assert sender.declared.wait(2)  # after one failure and a retry
        asyncio.run(sender.send(b"v"))
    finally:
        sender.close()
    assert producer.produced == [(mb.KAFKA_TOPIC, b"v")]
    assert producer.poll_threads == {"kafka-poll"}  # reports are served by the dedicated thread
    assert producer.flushes == [0.05] and len(admin.calls) == 2


def test_sender_declaration_failure_warns_once_then_recovers(caplog):
    caplog.set_level(logging.INFO)
    admin = FakeAdmin(ConnectionError("a"), ConnectionError("b"), None)
    sender = make_sender(FakeProducer(), admin)
    sender.start()
    try:
        assert sender.declared.wait(2)
    finally:
        sender.close()
    msgs = [r.getMessage() for r in caplog.records if r.name == "demo.brokers"]
    assert msgs.count("kafka topic declaration failed, retrying") == 1
    assert "kafka topic declaration recovered" in msgs


def test_sender_delivery_error_raises_with_the_error_name_and_unknown_topic_redeclares():
    producer = FakeProducer(outcome=KErr(3, "UNKNOWN_TOPIC_OR_PART"))
    admin = FakeAdmin()
    sender = make_sender(producer, admin)
    sender.start()
    try:
        assert sender.declared.wait(2)
        with pytest.raises(mb.BrokerSendError) as info:
            asyncio.run(sender.send(b"v"))
        assert dc.error_type(info.value) == "UNKNOWN_TOPIC_OR_PARTITION"  # the protocol name, as the span
        assert wait_until(lambda: len(admin.calls) == 2)  # declared again
    finally:
        sender.close()


def test_sender_produce_failure_with_unknown_topic_redeclares_and_raises():
    sender = make_sender(FakeProducer(produce_error=KafkaException(KErr(-188, "_UNKNOWN_TOPIC"))))
    sender._redeclare.clear()
    with pytest.raises(KafkaException):
        asyncio.run(sender.send(b"v"))
    assert sender._redeclare.is_set()


def test_sender_all_brokers_down_redeclares_other_errors_do_not():
    sender = make_sender(FakeProducer())
    sender._redeclare.clear()
    sender.on_client_error(KErr(-195, "_TRANSPORT"))
    assert not sender._redeclare.is_set()
    sender.on_client_error(KErr(mb.KAFKA_ALL_BROKERS_DOWN, "_ALL_BROKERS_DOWN"))
    assert sender._redeclare.is_set()
    sender.on_client_error(object())  # not a KafkaError: ignored


def test_sender_report_after_the_loop_closed_is_ignored():
    producer = FakeProducer(outcome="never")
    sender = make_sender(producer)

    async def go():
        task = asyncio.create_task(sender.send(b"v"))
        await asyncio.sleep(0)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    asyncio.run(go())
    producer.outcome = None
    producer.poll(0)  # the report arrives after asyncio.run closed the loop: no exception


def test_sender_flush_leftovers_and_poll_failures_warn(caplog):
    class Flaky(FakeProducer):
        def poll(self, timeout):
            raise RuntimeError("poll")

    producer = Flaky(remaining=3)
    sender = make_sender(producer)
    sender.start()
    time.sleep(0.02)
    sender.close()
    msgs = [r.getMessage() for r in caplog.records]
    assert "kafka poll failed" in msgs and "kafka messages not delivered at shutdown" in msgs

    class FlushFails(FakeProducer):
        def flush(self, timeout):
            raise RuntimeError("flush")

    sender = make_sender(FlushFails())
    sender.start()
    sender.close()
    assert any(r.__dict__.get("demo.step") == "kafka-flush" for r in caplog.records)


def test_sender_flush_overrun_is_abandoned(caplog):
    gate = threading.Event()

    class Slow(FakeProducer):
        def flush(self, timeout):
            gate.wait(2)
            return 0

    sender = make_sender(Slow())
    sender.start()
    sender.close()
    gate.set()
    assert any(r.getMessage() == "shutdown step abandoned" for r in caplog.records)


# ── Kafka consumer (worker) ───────────────────────────────────────────────

class Msg:
    def __init__(self, value=b'{"order_id":"ok-1","scenario":"ok"}', error=None):
        self._value, self._error = value, error

    def value(self):
        return self._value

    def error(self):
        return self._error


class FakeConsumer:
    def __init__(self, items, on_empty, commit_error=None, final_commit_error=None):
        self.items = list(items)
        self.on_empty = on_empty
        self.commit_error, self.final_commit_error = commit_error, final_commit_error
        self.subscribed, self.commits, self.processed, self.closed = None, [], [], False
        self.in_process = False

    def subscribe(self, topics):
        self.subscribed = topics

    def poll(self, timeout):
        if self.items:
            item = self.items.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item
        self.on_empty()
        return None

    @contextlib.contextmanager
    def process(self, message):
        self.in_process = True
        try:
            yield
        finally:
            self.in_process = False
            self.processed.append(message)

    def commit(self, message=None, asynchronous=True):
        assert asynchronous is False
        self.commits.append(message)
        if message is not None and self.commit_error is not None:
            raise self.commit_error
        if message is None and self.final_commit_error is not None:
            raise self.final_commit_error

    def close(self):
        self.closed = True


def test_worker_processes_commits_rebuilds_after_unknown_topic_and_closes(caplog):
    handled = []
    consumers = []
    worker = None

    def factory():
        if not consumers:
            c = FakeConsumer([None, Msg(error=KErr(mb.KAFKA_PARTITION_EOF)), Msg(error=KErr(3))], lambda: None)
        else:
            c = FakeConsumer([Msg(), Msg(b'{"order_id":"ok-2","scenario":"ok"}')], lambda: worker.stop())
        consumers.append(c)
        return c

    def handle(fields):
        assert consumers[-1].in_process  # inside the helper's process span
        handled.append(fields["order_id"])

    admin = FakeAdmin()
    worker = mb.KafkaWorker(factory, admin, handle, new_topic=new_topic, poll_seconds=0.001,
                            backoff=fast_backoff())
    worker.start()
    assert worker.join(2)
    first, second = consumers
    assert first.subscribed == second.subscribed == [mb.KAFKA_TOPIC]
    assert first.closed and first.commits == []  # rebuilt after the unknown topic, no final commit
    assert len(admin.calls) == 2 and worker.rebuilds == 1  # declared at start and again
    assert handled == ["ok-1", "ok-2"] and worker.processed == 2
    assert second.commits == [second.processed[0], second.processed[1], None]  # one per message, one at stop
    assert second.closed
    assert any(r.getMessage() == "kafka topic unknown, declaring it again" for r in caplog.records)


def test_worker_warns_on_errors_and_failed_commits_and_keeps_going(caplog):
    worker = None

    def factory():
        return FakeConsumer([RuntimeError("poll"), Msg(error=KErr(5, "LEADER_NOT_AVAILABLE")), Msg()],
                            lambda: worker.stop(), commit_error=RuntimeError("commit"),
                            final_commit_error=KafkaException(KErr(mb.KAFKA_NO_OFFSET)))

    worker = mb.KafkaWorker(factory, FakeAdmin(), lambda f: None, new_topic=new_topic, poll_seconds=0.001,
                            backoff=fast_backoff())
    worker.run()
    msgs = [r.getMessage() for r in caplog.records]
    assert "kafka poll failed" in msgs and "kafka consumer error" in msgs
    assert msgs.count("kafka commit failed") == 1  # the final commit's _NO_OFFSET is not a failure
    assert worker.processed == 1


class TP:
    def __init__(self, offset=-1001):
        self.topic, self.partition, self.offset = mb.KAFKA_TOPIC, 0, offset


class HealthConsumer(FakeConsumer):
    """A consumer that receives nothing; assignment, watermarks and position are scripted."""

    def __init__(self, assignment, watermarks=(0, 0), position=-1001, polls=None, on_stop=None):
        super().__init__([], lambda: None)
        self._assignment, self._watermarks, self._position = assignment, watermarks, position
        self.polls, self._limit, self._on_stop = 0, polls, on_stop
        self.watermark_args = []

    def poll(self, timeout):
        self.polls += 1
        if self._limit is not None and self.polls >= self._limit:
            self._on_stop()
        return None

    def assignment(self):
        return self._assignment() if callable(self._assignment) else self._assignment

    def get_watermark_offsets(self, tp, timeout=None, cached=True):
        self.watermark_args.append((timeout, cached))
        if isinstance(self._watermarks, BaseException):
            raise self._watermarks
        return self._watermarks

    def position(self, partitions):
        return [TP(self._position)]


def ticking(step=1.0):
    now = [0.0]

    def clock():
        now[0] += step
        return now[0]

    return clock


def health_worker(factory, admin=None):
    return mb.KafkaWorker(factory, admin or FakeAdmin(), lambda f: None, new_topic=new_topic, poll_seconds=0.001,
                          backoff=fast_backoff(), stall_seconds=60, check_every=10, clock=ticking(1.0))


@pytest.mark.parametrize("first, reason", [
    (dict(assignment=[]), "no-assignment"),  # rejoined the group but holds no partition
    (dict(assignment=[TP()], watermarks=(0, 5), position=3), "stalled"),  # unread messages, nothing consumed
    (dict(assignment=[TP()], watermarks=(0, 2), position=7), "stalled"),  # position past the end: recreated
    (dict(assignment=[TP()], watermarks=(0, 4), position=-1001), "stalled"),  # never fetched, data waiting
])
def test_worker_rebuilds_a_consumer_that_holds_nothing_or_stalls(caplog, first, reason):
    worker = None
    made = []

    def factory():
        c = HealthConsumer(**first) if not made else HealthConsumer([TP()], (0, 0), 0, polls=3,
                                                                   on_stop=lambda: worker.stop())
        made.append(c)
        return c

    admin = FakeAdmin()
    worker = health_worker(factory, admin)
    worker.run()
    assert worker.rebuild_reasons == [reason]
    assert made[0].closed and made[0].commits == []  # closed without a commit, then rebuilt
    assert len(admin.calls) == 2  # the topic is declared again before the new consumer
    (warn,) = [r for r in caplog.records if r.getMessage().startswith("kafka consumer stalled")]
    assert warn.__dict__["demo.reason"] == reason
    if reason == "stalled":
        assert made[0].watermark_args[0] == (mb.KAFKA_WATERMARK_TIMEOUT_SECONDS, False)
    assert made[0].polls >= 50  # not before the stall time (60 s on the ticking clock)


@pytest.mark.parametrize("kwargs", [
    dict(assignment=[TP()], watermarks=(0, 5), position=5),  # idle at the end: healthy
    dict(assignment=[TP()], watermarks=ConnectionError("broker away"), position=3),  # unknown: no rebuild
])
def test_worker_keeps_an_idle_or_unreadable_consumer(kwargs):
    worker = None
    consumer = HealthConsumer(**kwargs, polls=200, on_stop=lambda: worker.stop())
    worker = health_worker(lambda: consumer)
    worker.run()
    assert worker.rebuilds == 0 and consumer.closed


def test_worker_assignment_back_within_the_stall_time_is_not_a_rebuild():
    worker = None
    calls = [0]

    def assignment():
        calls[0] += 1
        return [] if calls[0] % 4 else [TP(0)]  # lost for ~30 s at a time, then assigned again

    consumer = HealthConsumer(assignment, (0, 0), 0, polls=300, on_stop=lambda: worker.stop())
    worker = health_worker(lambda: consumer)
    worker.run()
    assert worker.rebuilds == 0


def test_stall_rebuilds_warn_once_per_series(caplog):
    worker = None
    made = []

    def factory():
        c = HealthConsumer([]) if len(made) < 3 else HealthConsumer([TP(0)], polls=2, on_stop=lambda: worker.stop())
        made.append(c)
        return c

    worker = health_worker(factory)
    worker.run()
    assert worker.rebuild_reasons == ["no-assignment"] * 3
    assert len([r for r in caplog.records if r.getMessage().startswith("kafka consumer stalled")]) == 1


def test_assignment_read_failure_is_not_a_rebuild():
    worker = None

    class Broken(HealthConsumer):
        def assignment(self):
            raise RuntimeError("closed")

    consumer = Broken([], polls=150, on_stop=lambda: worker.stop())
    worker = health_worker(lambda: consumer)
    worker.run()
    assert worker.rebuilds == 0


def test_worker_handler_failure_is_a_warning_and_the_thread_goes_on(caplog):
    worker = None

    def handle(fields):
        if fields["order_id"] == "bad":
            raise ValueError("bad order")

    consumer = FakeConsumer([Msg(b'{"order_id":"bad","scenario":"ok"}'), Msg()], lambda: worker.stop())
    worker = mb.KafkaWorker(lambda: consumer, FakeAdmin(), handle, new_topic=new_topic, poll_seconds=0.001,
                            backoff=fast_backoff())
    worker.run()
    (warn,) = [r for r in caplog.records if r.getMessage() == "kafka message handling failed"]
    assert warn.__dict__["error.type"] == "ValueError"
    assert worker.processed == 1 and len(consumer.commits) == 3  # both messages committed, then the final one


def test_worker_rebuilds_with_backoff_and_one_warning_per_series(caplog):
    delays = []

    class Recording(mb.Backoff):
        def next(self):
            delays.append(self.current)
            return super().next()

        def reset(self):
            delays.append("reset")
            super().reset()

    worker = None
    made = []

    def factory():
        made.append(1)
        if len(made) <= 2:
            return FakeConsumer([Msg(error=KErr(3))], lambda: None)
        return FakeConsumer([Msg()], lambda: worker.stop())

    worker = mb.KafkaWorker(factory, FakeAdmin(), lambda f: None, new_topic=new_topic, poll_seconds=0.001,
                            backoff=Recording(first=0.001, cap=0.004))
    worker.run()
    assert worker.rebuilds == 2
    assert delays == [0.001, 0.002, "reset"]  # growing between rebuilds, reset after a consumed message
    warns = [r for r in caplog.records if r.getMessage() == "kafka topic unknown, declaring it again"]
    assert len(warns) == 1


def test_worker_closes_a_consumer_whose_subscribe_failed():
    worker = None
    made = []

    class BadSubscribe(FakeConsumer):
        def subscribe(self, topics):
            raise RuntimeError("subscribe")

    def factory():
        c = BadSubscribe([], lambda: None) if not made else FakeConsumer([], lambda: worker.stop())
        made.append(c)
        return c

    worker = mb.KafkaWorker(factory, FakeAdmin(), lambda f: None, new_topic=new_topic, poll_seconds=0.001,
                            backoff=fast_backoff())
    worker.run()
    assert made[0].closed and made[0].commits == [] and made[1].closed


def test_send_error_type_matches_the_helper_span_names():
    assert mb.send_error_type("kafka", BufferError("full")) == "_QUEUE_FULL"
    assert mb.send_error_type("kafka", KafkaException(KErr(3, "UNKNOWN_TOPIC_OR_PART"))) \
        == "UNKNOWN_TOPIC_OR_PARTITION"
    assert mb.send_error_type("rabbitmq", ConnectionError("x")) == "ConnectionError"
    assert mb.send_error_type("rabbitmq", mb.BrokerSendError("rabbitmq-unavailable")) == "rabbitmq-unavailable"
    assert mb.kafka_error_type(KErr(-192, "_MSG_TIMED_OUT")) == "_MSG_TIMED_OUT"


def test_sender_declaration_request_during_a_call_is_kept():
    sender = make_sender(FakeProducer())

    class Admin(FakeAdmin):
        def create_topics(self, *a, **k):
            if not self.calls:
                sender.redeclare()  # an unknown-topic report arrives while declaring
            return super().create_topics(*a, **k)

    sender._admin = admin = Admin()
    sender.start()
    try:
        assert wait_until(lambda: len(admin.calls) == 2)
    finally:
        sender.close()


def test_worker_retries_declaration_and_consumer_creation(caplog):
    attempts = []
    worker = None

    def factory():
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("no client")
        return FakeConsumer([], lambda: worker.stop())

    admin = FakeAdmin(ConnectionError("down"))
    worker = mb.KafkaWorker(factory, admin, lambda f: None, new_topic=new_topic, poll_seconds=0.001,
                            backoff=fast_backoff())
    worker.run()
    assert len(admin.calls) == 2 and len(attempts) == 2


def test_worker_join_without_start_and_overrun(caplog):
    worker = mb.KafkaWorker(lambda: None, FakeAdmin(), lambda f: None)
    assert worker.join(0.01) is True
    gate = threading.Event()
    worker._thread = threading.Thread(target=lambda: gate.wait(2), daemon=True)
    worker._thread.start()
    assert worker.join(0.01) is False
    gate.set()


def test_worker_close_failure_is_a_warning(caplog):
    class BadClose(FakeConsumer):
        def close(self):
            raise RuntimeError("close")

    mb.KafkaWorker._close(BadClose([], lambda: None), commit=True)
    assert any(r.__dict__.get("demo.step") == "kafka-consumer-close" for r in caplog.records)


# ── RabbitMQ topology and link ────────────────────────────────────────────

class Recorder:
    def __init__(self):
        self.calls = []


class FakeQueue:
    def __init__(self, rec, name):
        self.rec, self.name = rec, name

    async def bind(self, exchange, routing_key=None):
        self.rec.calls.append(("bind", self.name, exchange.name, routing_key))

    async def consume(self, callback):
        self.rec.calls.append(("consume", self.name))
        self.rec.callback = callback
        return "ctag-1"

    async def cancel(self, tag):
        self.rec.calls.append(("cancel", tag))


class FakeExchange:
    def __init__(self, rec, name):
        self.rec, self.name = rec, name

    async def publish(self, message, routing_key=None, mandatory=None):
        self.rec.calls.append(("publish", self.name, routing_key, mandatory))
        error = getattr(self.rec, "publish_error", None)
        if error is not None:
            raise error


class FakeChannel:
    def __init__(self, rec, kwargs):
        self.rec, self.kwargs, self.is_closed = rec, kwargs, False

    async def set_qos(self, prefetch_count):
        self.rec.calls.append(("qos", prefetch_count))

    async def declare_exchange(self, name, type_, durable=None):
        self.rec.calls.append(("exchange", name, type_, durable))
        return FakeExchange(self.rec, name)

    async def declare_queue(self, name, durable=None, arguments=None):
        self.rec.calls.append(("queue", name, durable, arguments))
        return FakeQueue(self.rec, name)

    async def close(self):
        self.rec.calls.append(("close-channel",))
        self.is_closed = True


class FakeConnection:
    def __init__(self, rec):
        self.rec, self.is_closed = rec, False

    async def channel(self, **kwargs):
        self.rec.calls.append(("channel", kwargs))
        ch = FakeChannel(self.rec, kwargs)
        self.rec.channels.append(ch)
        return ch

    async def close(self):
        self.rec.calls.append(("close-connection",))
        self.is_closed = True


def connector(rec, failures=0):
    rec.channels, rec.connections = [], []

    async def connect():
        if failures and len(rec.connections) < failures:
            rec.connections.append(None)
            raise ConnectionError("refused")
        conn = FakeConnection(rec)
        rec.connections.append(conn)
        return conn

    return connect


TOPOLOGY = [
    ("exchange", "demo.python.orders.rabbitmq", "direct", True),
    ("exchange", "demo.python.orders.rabbitmq.dlq", "fanout", True),
    ("queue", "demo.python.orders.rabbitmq", True, {"x-dead-letter-exchange": "demo.python.orders.rabbitmq.dlq"}),
    ("queue", "demo.python.orders.rabbitmq.dlq", True, {"x-max-length": 10}),
    ("bind", "demo.python.orders.rabbitmq", "demo.python.orders.rabbitmq", "order"),
    ("bind", "demo.python.orders.rabbitmq.dlq", "demo.python.orders.rabbitmq.dlq", ""),
]


def topology_calls(rec):
    return [c for c in rec.calls if c[0] in ("exchange", "queue", "bind")]


async def run_until(link, stop, predicate, timeout=2.0):
    task = asyncio.create_task(link.run(stop))
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        assert asyncio.get_running_loop().time() < deadline, "condition not reached"
        await asyncio.sleep(0.002)
    return task


def test_declare_topology_declares_every_object():
    rec = Recorder()
    exchange, queue = asyncio.run(mb.declare_rabbit_topology(FakeChannel(rec, {})))
    assert topology_calls(rec) == TOPOLOGY
    assert (exchange.name, queue.name) == (mb.RABBIT_EXCHANGE, mb.RABBIT_QUEUE)


def test_publisher_link_uses_confirms_and_returns_and_latches_declared():
    rec = Recorder()
    link = mb.RabbitLink(connector(rec), check_every=0.002)

    async def go():
        stop = asyncio.Event()
        task = await run_until(link, stop, lambda: link.declared)
        await link.publish(b"{}")
        stop.set()
        await task
        await link.close()

    asyncio.run(go())
    assert rec.calls[0] == ("channel", {"publisher_confirms": True, "on_return_raises": True})
    assert topology_calls(rec) == TOPOLOGY
    assert ("publish", mb.RABBIT_EXCHANGE, "order", True) in rec.calls
    assert rec.calls[-2:] == [("close-channel",), ("close-connection",)]  # channel before connection
    assert link.declared and link.exchange is None


def test_consumer_link_registers_the_callback_and_cancels_at_stop():
    rec = Recorder()

    async def on_message(message):
        pass

    link = mb.RabbitLink(connector(rec), on_message=on_message, check_every=0.002)

    async def go():
        stop = asyncio.Event()
        task = await run_until(link, stop, lambda: link.declared)
        stop.set()
        await task
        await link.close()

    asyncio.run(go())
    assert rec.calls[0] == ("channel", {}) and rec.calls[1] == ("qos", 10)
    assert topology_calls(rec) == TOPOLOGY  # the worker declares everything too
    assert ("consume", mb.RABBIT_QUEUE) in rec.calls and rec.callback is on_message
    assert rec.calls.index(("cancel", "ctag-1")) < rec.calls.index(("close-channel",))


def test_link_declares_again_after_a_lost_channel_and_after_a_404(caplog):
    rec = Recorder()
    link = mb.RabbitLink(connector(rec), check_every=0.002)

    class ChannelNotFoundEntity(Exception):
        pass

    async def go():
        stop = asyncio.Event()
        task = await run_until(link, stop, lambda: link.declarations == 1)
        rec.channels[-1].is_closed = True  # broker replaced: the channel is gone
        while link.declarations < 2:
            await asyncio.sleep(0.002)
        rec.publish_error = ChannelNotFoundEntity("NOT_FOUND - no exchange")
        with pytest.raises(ChannelNotFoundEntity):
            await link.publish(b"{}")
        while link.declarations < 3:
            await asyncio.sleep(0.002)
        stop.set()
        await task
        await link.close()

    asyncio.run(go())
    assert topology_calls(rec) == TOPOLOGY * 3  # identical arguments every time: idempotent
    lost = [r for r in caplog.records if r.getMessage() == "rabbitmq connection lost, declaring again"]
    assert len(lost) == 2


def test_link_retries_the_connection_with_one_warning(caplog):
    caplog.set_level(logging.INFO)
    rec = Recorder()
    link = mb.RabbitLink(connector(rec, failures=2), check_every=0.002, backoff=fast_backoff())

    async def go():
        stop = asyncio.Event()
        task = await run_until(link, stop, lambda: link.declared)
        stop.set()
        await task

    asyncio.run(go())
    assert len(rec.connections) == 3
    msgs = [r.getMessage() for r in caplog.records]
    assert msgs.count("rabbitmq declaration failed, retrying") == 1 and "rabbitmq declaration recovered" in msgs


def test_publish_without_a_channel_is_a_send_error():
    link = mb.RabbitLink(connector(Recorder()))
    with pytest.raises(mb.BrokerSendError) as info:
        asyncio.run(link.publish(b"{}"))
    assert dc.error_type(info.value) == "rabbitmq-unavailable"


@pytest.mark.parametrize("exc, lost", [
    (type("E", (Exception,), {"reply_code": 404})(), True),
    (Exception(404, "NOT_FOUND"), True),
    (Exception(312, "NO_ROUTE"), False),
    (ConnectionError("x"), False),
])
def test_not_found_detection(exc, lost):
    assert mb._not_found(exc) is lost


def test_close_overrun_goes_on_to_the_connection(caplog):
    rec = Recorder()

    class SlowChannel(FakeChannel):
        async def close(self):
            await asyncio.sleep(5)

    link = mb.RabbitLink(connector(rec))
    link._channel = SlowChannel(rec, {})
    link._connection = FakeConnection(rec)
    asyncio.run(link.close())
    assert rec.calls == [("close-connection",)]
    assert any(r.__dict__.get("demo.step") == "rabbitmq-channel-close" for r in caplog.records)


# ── the worker's RabbitMQ consumer ────────────────────────────────────────

class FakeMessage:
    def __init__(self, n):
        self.body = mb.order_body(f"ok-{n}", "ok")
        self.settled = None

    async def ack(self):
        self.settled = ("ack",)

    async def nack(self, requeue=True):
        self.settled = ("nack", requeue)


def test_every_tenth_message_is_nacked_without_requeue(caplog):
    caplog.set_level(logging.INFO)
    consumer = mb.DeadLetterEvery()
    messages = [FakeMessage(n) for n in range(1, 21)]

    async def go():
        for m in messages:
            await consumer(m)

    asyncio.run(go())
    nacked = [i + 1 for i, m in enumerate(messages) if m.settled == ("nack", False)]
    assert nacked == [10, 20]
    assert all(m.settled == ("ack",) for i, m in enumerate(messages) if i + 1 not in nacked)
    bodies = [r.getMessage() for r in caplog.records if r.name == "demo.brokers"]
    assert bodies.count("order event dead-lettered") == 2 and bodies.count("order event processed") == 18
