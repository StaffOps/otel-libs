"""A52 (ADR-014): a failed Redis call has a type-only event and one correlated ERROR record.

The same calls and text vectors as Go (``ext/otelredis/a52_test.go``) and Node.js.
Server: an in-process RESP2 fake, and a real Redis when ``REDIS_TEST_URL`` is set.
"""

import asyncio
import logging
import os
import socket
import threading

import pytest

from call_records import Telemetry
from test_a26_redis import resp_fake  # noqa: F401 - the fixture

from staffops_otel_helper import _call_failure, _db_status, _diag
from staffops_otel_helper._db_status import redis_record_text
from staffops_otel_helper._record_text import CUT_MARKER, MAX_TEXT, safe_redis_text

redis = pytest.importorskip("redis")
pytest.importorskip("opentelemetry.instrumentation.redis")
import redis.asyncio  # noqa: E402
from opentelemetry.instrumentation.redis import RedisInstrumentor  # noqa: E402

SECRET = "secret-a52"


@pytest.fixture(params=["fake", "server"])
def url(request, resp_fake):  # noqa: F811
    if request.param == "fake":
        return resp_fake
    if not os.environ.get("REDIS_TEST_URL"):
        pytest.skip("REDIS_TEST_URL unset (a real Redis)")
    return os.environ["REDIS_TEST_URL"]


@pytest.fixture(params=[True, False], ids=["sampled", "unsampled"])
def telemetry(request):
    with Telemetry(request.param) as t:
        RedisInstrumentor().instrument(
            tracer_provider=_db_status._ErrorDescriptionDroppingTracerProvider(t.provider, redis=True))
        yield t
        RedisInstrumentor().uninstrument()


def run(call):
    """What ``call`` raises, or None. A coroutine function is run."""
    try:
        asyncio.run(call()) if asyncio.iscoroutinefunction(call) else call()
    except BaseException as e:  # noqa: BLE001
        return e
    return None


def asynchronous(url, body):
    async def call():
        client = redis.asyncio.Redis.from_url(url, protocol=2)
        try:
            await body(client)
        finally:
            await (getattr(client, "aclose", None) or client.close)()
    return call


def pipeline(client, *commands, **options):
    p = client.pipeline(**options)
    for command in commands:
        p.execute_command(*command)
    return p


def calls(url):
    """name → (call, its record's text and code; None: no failure)."""
    client = redis.Redis.from_url(url, protocol=2)
    wrong = ("WRONGTYPE Operation against a key holding the wrong kind of value", "WRONGTYPE")
    lpush, unknown = ("LPUSH", "a52-py", SECRET), ("NOSUCHCMD", SECRET, f"it's {SECRET}")
    quoted = "unknown command 'NOSUCHCMD', with args beginning with: ?"  # redis-py strips ERR
    return {
        "success": (lambda: client.set("a52-py", "v"), None),
        "wrong type": (lambda: client.lpush("a52-py", SECRET), wrong),
        "unknown command": (lambda: client.execute_command(*unknown), (quoted, "ERR")),
        "pipeline": (lambda: pipeline(client, ("SET", "a52-p", SECRET), lpush, transaction=False).execute(),
                     (f"Command # 2 (LPUSH ? ?) of pipeline caused error: {wrong[0]}", wrong[1])),
        "pipeline, quoted": (lambda: pipeline(client, unknown, transaction=False).execute(),
                             (f"Command # 1 (NOSUCHCMD ? ? ?) of pipeline caused error: {quoted}", "ERR")),
        "pipeline, errors returned": (lambda: pipeline(client, lpush, transaction=False).execute(raise_on_error=False), None),
        "asyncio": (asynchronous(url, lambda c: c.lpush("a52-py", SECRET)), wrong),
        "asyncio pipeline": (asynchronous(url, lambda c: pipeline(c, lpush, transaction=False).execute()),
                             (f"Command # 1 (LPUSH ? ?) of pipeline caused error: {wrong[0]}", wrong[1])),
    }


def test_failed_calls_write_one_record(url, telemetry):
    redis.Redis.from_url(url, protocol=2).set("a52-py", "v")
    for name, (call, expected) in calls(url).items():
        telemetry.clear()
        error = run(call)
        assert (error is None) == (expected is None), (name, error)
        record = telemetry.check(fails=expected is not None, record=expected is not None)
        if expected is None:
            continue
        assert (record["body"], record["db.response.status_code"], record["error.type"]) == (
            expected[0], expected[1], expected[1]), name
        assert record["db.system.name"] == "redis" and record["exception.type"] == "redis.exceptions.ResponseError"
        assert SECRET not in repr(record), (name, record)
        assert "test_a52_redis.py" in record["exception.stacktrace"], name
        assert "/staffops_otel_helper/" not in record["exception.stacktrace"]


def test_calls_on_a_real_server(telemetry):
    if not os.environ.get("REDIS_TEST_URL"):
        pytest.skip("REDIS_TEST_URL unset (a real Redis)")
    client = redis.Redis.from_url(os.environ["REDIS_TEST_URL"], protocol=2)
    client.set("a52-py", "v")
    modifier = f"x>{SECRET}' {SECRET}"
    for call, body in (
        (lambda: client.execute_command("ACL", "SETUSER", "a52", modifier),
         "Error in ACL SETUSER modifier '?': Syntax error"),
        (lambda: client.xreadgroup(SECRET, "c", {SECRET: ">"}),
         "NOGROUP No such key '?' in XREADGROUP with GROUP option"),
        (lambda: client.execute_command("AUTH", "nobody", SECRET),
         "invalid username-password pair or user is disabled."),
        (lambda: pipeline(client, ("SET", "a52-p", "v"), ("LPUSH", "a52-py", SECRET), transaction=True).execute(),
         "Command # 2 (LPUSH ? ?) of pipeline caused error: WRONGTYPE Operation against a key holding the wrong kind of value"),
    ):
        telemetry.clear()
        assert run(call) is not None
        record = telemetry.check(fails=True, record=True)
        assert record["body"].removeprefix("NOGROUP ") == body.removeprefix("NOGROUP ")
        assert SECRET not in repr(record), record
    for call in (lambda: client.get("a52-missing"), lambda: client.hget("a52-missing", "f")):
        telemetry.clear()
        assert call() is None
        telemetry.check(fails=False, record=False)
    # WATCH: the transaction was not applied; contrib reports no failure.
    telemetry.clear()
    with client.pipeline() as p:
        p.watch("a52-py")
        redis.Redis.from_url(os.environ["REDIS_TEST_URL"], protocol=2).set("a52-py", "other")
        p.multi()
        p.set("a52-py", "mine")
        telemetry.clear()
        assert isinstance(run(p.execute), redis.WatchError)
    telemetry.check(fails=False, record=False)


def test_connection_error_timeout_and_cancellation(telemetry):
    from redis.backoff import NoBackoff
    from redis.retry import Retry

    with socket.create_server(("127.0.0.1", 0)) as listening:  # accepts, never answers
        port = listening.getsockname()[1]
        telemetry.clear()
        error = run(lambda: redis.Redis(port=port, protocol=2, socket_timeout=0.05, retry=Retry(NoBackoff(), 2),
                                        retry_on_error=[redis.TimeoutError]).get("k"))
        assert isinstance(error, redis.TimeoutError)
        record = telemetry.check(fails=True, record=True)  # three attempts, one record
        assert record["error.type"] == "_OTHER" and "db.response.status_code" not in record

        async def cancelled():
            client = redis.asyncio.Redis(port=port, protocol=2)
            try:
                await asyncio.wait_for(client.get("k"), 0.05)
            finally:
                await client.connection_pool.disconnect()

        telemetry.clear()
        assert isinstance(run(cancelled), (asyncio.TimeoutError, TimeoutError))
        telemetry.check(fails=False, record=False)  # the call itself was cancelled
    telemetry.clear()
    assert isinstance(run(lambda: redis.Redis(port=port, protocol=2).get("k")), redis.ConnectionError)
    record = telemetry.check(fails=True, record=True)
    assert record["exception.type"] == "redis.exceptions.ConnectionError" and "ConnectionRefusedError" in record["exception.stacktrace"]


def reply_server(*replies, port=0):
    """A server that answers each command with the next of ``replies`` (the last one repeats); CLIENT with OK."""
    server = socket.create_server(("127.0.0.1", port))
    queue = list(replies)

    def handle(connection):
        while data := connection.recv(1 << 20):
            if b"SETINFO" in data or b"READONLY" in data:
                connection.sendall(b"+OK\r\n" * (data.count(b"SETINFO") + data.count(b"READONLY")))
                continue
            if callable(queue[0]):
                connection.sendall(queue[0](data))
            else:
                connection.sendall(queue.pop(0) if len(queue) > 1 else queue[0])

    def accept():
        while True:
            try:
                connection, _ = server.accept()
            except OSError:
                return
            threading.Thread(target=handle, args=(connection,), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()
    return server


def parsers():
    """redis-py's own parser, and hiredis when it is installed (redis-py then uses it by default)."""
    from redis._parsers import _HiredisParser, _RESP2Parser
    from redis.utils import HIREDIS_AVAILABLE

    return [_RESP2Parser, *([_HiredisParser] if HIREDIS_AVAILABLE else [])]


@pytest.mark.parametrize("parser", parsers(), ids=lambda p: p.__name__)
def test_a_rejected_reply_is_no_failure(telemetry, parser):
    """The owner's row-value ruling (_row_values): the server answered, and the text can be the value."""
    def reject(reply, **_options):
        raise ValueError(f"bad value {SECRET}")

    from redis.connection import Connection, ConnectionPool

    secret = SECRET.encode()
    with reply_server(b"$%d\r\n%s\r\n" % (len(secret), secret)) as server, \
            reply_server(b"$2\r\n\xff\xfe\r\n") as binary:
        def client(of, **options):
            return redis.Redis(connection_pool=ConnectionPool(
                connection_class=Connection, host="127.0.0.1", port=of.getsockname()[1], protocol=2, parser_class=parser, **options))

        mine, builtin = client(server), client(server)
        mine.set_response_callback("GET", reject)
        builtin.set_response_callback("GET", int)  # no frame of its own
        for call in (lambda: mine.get("k"), lambda: builtin.get("k"), lambda: client(binary, decode_responses=True).get("k")):
            telemetry.clear()
            assert isinstance(run(call), ValueError)
            telemetry.check(fails=False, record=False)
        # A pipeline that stops reading its replies failed; its record has no text.
        telemetry.clear()
        assert isinstance(run(lambda: pipeline(mine, ("GET", "k"), ("GET", "k"), transaction=False).execute()), ValueError)
        [record] = telemetry.records
        assert SECRET not in repr(record) and record["exception.type"] == "ValueError"
        assert "exception.message" not in record


def node_server():
    """A cluster of two nodes, whose first also serves a single client: GET answers the secret, MULTI/EXEC work."""
    value = b"$%d\r\n%s\r\n" % (len(SECRET), SECRET.encode())

    def answer(data):
        words, replies, queued = data.upper().split(b"\r\n"), [], None
        for i, word in enumerate(words):
            if not word.startswith(b"*") or not word[1:].isdigit():
                continue
            name = words[i + 2]
            if name == b"CLUSTER":
                replies.append(b"*2\r\n" + b"".join(
                    b"*3\r\n:%d\r\n:%d\r\n*3\r\n$9\r\n127.0.0.1\r\n:%d\r\n$40\r\n%s\r\n" % (*slots, s.getsockname()[1], i * 40)
                    for s, i, slots in ((servers[0], b"a", (0, 16382)), (servers[1], b"b", (16383, 16383)))))
            elif name == b"COMMAND":
                replies.append(b"*1\r\n*6\r\n$3\r\nget\r\n:2\r\n*1\r\n+readonly\r\n:1\r\n:1\r\n:1\r\n")
            elif name == b"INFO":
                replies.append(b"$17\r\ncluster_enabled:1\r\n")
            elif name == b"MULTI":
                queued = 0
                replies.append(b"+OK\r\n")
            elif name == b"EXEC":
                replies.append(b"*%d\r\n" % queued + value * queued)
                queued = None
            elif name in (b"GET", b"FLUSHALL") and queued is not None:
                queued += 1
                replies.append(b"+QUEUED\r\n")
            else:
                replies.append(b"+OK\r\n" if name == b"FLUSHALL" else value)
        return b"".join(replies)

    servers = reply_server(answer), reply_server(answer)
    return servers


@pytest.mark.parametrize("command", ["GET", "FLUSHALL"])  # FLUSHALL: every node of a cluster
@pytest.mark.parametrize("how", ["call", "pipeline", "transaction"])
@pytest.mark.parametrize("client", ["single", "single-asyncio", "cluster", "cluster-asyncio"])
def test_a_rejected_value_is_in_no_record(telemetry, client, how, command):
    """Every client calls the callback from another function: the value it rejects never reaches telemetry."""
    def reject(reply, **_options):
        raise ValueError(f"bad value {SECRET}")

    def start(c):
        args = (command, "k") if command == "GET" else (command,)
        if how == "call":
            return c.execute_command(*args)
        return pipeline(c, args, **({} if client.startswith("cluster") and how == "pipeline" else {"transaction": how == "transaction"})).execute()

    if client.startswith("cluster") and how == "transaction" and int(redis.__version__.split(".")[0]) < 8:
        pytest.skip("no cluster transactions in this redis-py")
    if client.startswith("cluster") and how == "transaction" and command == "FLUSHALL":
        pytest.skip("a transaction has one slot")
    server, other = node_server()
    with server, other:
        address = {"host": "127.0.0.1", "port": server.getsockname()[1], "protocol": 2}
        if client.endswith("asyncio"):
            from redis.asyncio.cluster import RedisCluster

            async def call():
                c = (RedisCluster if client.startswith("cluster") else redis.asyncio.Redis)(**address)
                try:
                    await c.initialize()
                    c.set_response_callback(command, reject)
                    telemetry.clear()
                    await start(c)
                finally:
                    await (getattr(c, "aclose", None) or c.close)()
        else:
            from redis.cluster import RedisCluster

            c = (RedisCluster if client.startswith("cluster") else redis.Redis)(**address)
            c.set_response_callback(command, reject)
            telemetry.clear()

            def call():
                start(c)

        error = run(call)
    if "Too many targets" in str(error):
        pytest.skip("this redis-py sends no such command in a cluster pipeline")
    assert type(error) is ValueError
    # A pipeline that stops before every reply is handled failed: one record, without a text.
    incomplete = how == "pipeline" and client != "cluster-asyncio"
    record = telemetry.records[0] if incomplete else None
    assert len(telemetry.records) == int(incomplete), telemetry.records
    assert record is None or (record["exception.type"] == "ValueError" and "exception.message" not in record)
    assert SECRET not in repr(telemetry.records)
    if telemetry.sampled:
        span = telemetry.exporter.get_finished_spans()[-1]
        assert span.status.status_code.name == ("ERROR" if incomplete else "UNSET") and SECRET not in span.to_json()


def test_an_error_of_the_cluster_client_itself_keeps_its_text(telemetry):
    """``RedisClusterException`` is no ``RedisError``, and the pipeline raises it where it also calls the callbacks."""
    from redis.cluster import RedisCluster

    server, other = node_server()
    with server, other:
        client = RedisCluster(host="127.0.0.1", port=server.getsockname()[1], protocol=2)
        p = client.pipeline()
        if hasattr(p, "node_flags"):
            p.execute_command("PING", target_nodes=RedisCluster.REPLICAS)  # there is none
        else:
            p.execute_command("FLUSHALL")  # redis-py 5: one node per pipeline command
        telemetry.clear()
        error = run(p.execute)
    assert type(error) is redis.exceptions.RedisClusterException and not isinstance(error, redis.RedisError), repr(error)
    record = telemetry.check(fails=True, record=True)
    assert record["body"] == safe_redis_text(str(error)) and "arget" in record["body"]


@pytest.mark.parametrize("parser", parsers(), ids=lambda p: p.__name__)
@pytest.mark.parametrize("head", [b":", b"$", b"*"])
def test_a_reply_that_cannot_be_read_is_a_failure(telemetry, head, parser):
    """redis-py before 8: the parser's ``int()`` raises a plain ValueError for a corrupt length."""
    from redis.connection import Connection, ConnectionPool

    with reply_server(head + b"garbage\r\n") as server:
        pool = ConnectionPool(connection_class=Connection, host="127.0.0.1", port=server.getsockname()[1], protocol=2,
                              parser_class=parser)
        error = run(lambda: redis.Redis(connection_pool=pool).get("k"))
        assert error is not None
        telemetry.check(fails=True, record=True)
        telemetry.clear()
        assert run(lambda: pipeline(redis.Redis(connection_pool=pool), ("GET", "k"), transaction=False).execute()) is not None
        telemetry.check(fails=True, record=True)

        async def asynchronous_get(client):
            await client.get("k")

        telemetry.clear()
        assert run(asynchronous(f"redis://127.0.0.1:{server.getsockname()[1]}/0", asynchronous_get)) is not None
        telemetry.check(fails=True, record=True)


def test_a_linked_exception_prints_without_its_text(telemetry):
    """Causes, contexts and group members can come from any library: no one rule fits their text."""
    signed = f"GET https://b.example.com/k?X-Amz-Signature={SECRET} SessionToken={SECRET}"

    def chain():
        try:
            try:
                raise RuntimeError(signed)
            except RuntimeError:
                raise ValueError(f"bad {SECRET}")
        except ValueError as cause:
            error = redis.ResponseError(f"wrapped '{SECRET}' {signed}")
            if hasattr(error, "add_note"):
                error.add_note(f"key '{SECRET}'")
            raise error from cause

    telemetry.clear()
    tracer = _db_status._ErrorDescriptionDroppingTracer(telemetry.provider.get_tracer("t"), redis=True)
    with pytest.raises(redis.ResponseError):
        with tracer.start_as_current_span("GET"):
            chain()
    record = telemetry.check(fails=True, record=True)
    texts = [line for line in record["exception.stacktrace"].splitlines() if not line.startswith((" ", "Traceback"))]
    assert not any(SECRET in line for line in (*texts, record["body"])), texts
    assert "direct cause" in record["exception.stacktrace"]
    assert {"RuntimeError", "ValueError"} <= set(texts), "the type and the frames stay"


class ClusterNodes:
    """Two nodes: every slot is on the first one, which answers GET with ``first``; the second with ``second``."""

    def __init__(self, first, second):
        self.first, self.second = first, second
        self.a, self.b = reply_server(self.answer_a), reply_server(self.answer_b)
        self.ports = [s.getsockname()[1] for s in (self.a, self.b)]

    def _topology(self, data):
        if b"SLOTS" in data.upper():
            node = b"$9\r\n127.0.0.1\r\n:%d\r\n$40\r\n"
            owner = self.ports[1] if self.moved else self.ports[0]
            return b"*1\r\n*3\r\n:0\r\n:16383\r\n*3\r\n" + node % owner + b"a" * 40 + b"\r\n"
        if b"COMMAND" in data.upper():
            return b"*1\r\n*6\r\n$3\r\nget\r\n:2\r\n*1\r\n+readonly\r\n:1\r\n:1\r\n:1\r\n"
        if b"INFO" in data.upper():
            return b"$17\r\ncluster_enabled:1\r\n"
        return None

    moved = False

    def answer_a(self, data):
        topology = self._topology(data)
        if topology is not None:
            return topology
        reply = self.first % self.ports[1] if b"%d" in self.first else self.first
        type(self).moved = self.moves
        return reply * max(data.count(b"GET"), 1)

    def answer_b(self, data):
        return self._topology(data) or self.second * max(data.count(b"GET"), 1)

    moves = True

    def __enter__(self):
        type(self).moved = False
        return self

    def __exit__(self, *exc):
        self.a.close()
        self.b.close()


MOVED, WRONG, VALUE = b"-MOVED 12182 127.0.0.1:%d\r\n", b"-WRONGTYPE Operation\r\n", b"$1\r\nv\r\n"


@pytest.mark.parametrize("kind", ["sync", "asyncio"])
@pytest.mark.parametrize("piped", [False, True], ids=["command", "pipeline"])
@pytest.mark.parametrize(("second", "code"), [(VALUE, None), (WRONG, "WRONGTYPE")], ids=["then a reply", "then an error"])
def test_cluster_redirect(telemetry, kind, piped, second, code):
    """One span per call: a redirect the client follows is no failure, and the record has the error the caller gets."""
    with ClusterNodes(MOVED, second) as nodes:
        if kind == "sync":
            from redis.cluster import RedisCluster

            client = RedisCluster(host="127.0.0.1", port=nodes.ports[0], protocol=2)
            call = (lambda: pipeline(client, ("GET", "foo")).execute()) if piped else (lambda: client.get("foo"))
        else:
            from redis.asyncio.cluster import RedisCluster

            async def call():
                client = RedisCluster(host="127.0.0.1", port=nodes.ports[0], protocol=2)
                await client.initialize()
                telemetry.clear()
                try:
                    await (pipeline(client, ("GET", "foo")).execute() if piped else client.get("foo"))
                finally:
                    await (getattr(client, "aclose", None) or client.close)()
        telemetry.clear()
        error = run(call)
        assert (error is None) == (code is None), repr(error)
        # A pipeline sends a redirected command again on its own: a span inside the pipeline's, without a record.
        record = telemetry.check(fails=code is not None, record=code is not None, nested=piped)
        assert record is None or record["error.type"] == code


@pytest.mark.parametrize(("target", "what"), [("redis_record_text", "no error text"), ("_redis_record_attributes", "no attributes")])
def test_an_internal_failure_keeps_the_record(monkeypatch, caplog, telemetry, target, what):
    def boom(*_a):
        raise LookupError(SECRET)

    _diag._reset()
    monkeypatch.setattr(_db_status, target, boom)
    tracer = _db_status._ErrorDescriptionDroppingTracer(telemetry.provider.get_tracer("t"), redis=True)
    for _ in range(2):
        with pytest.raises(redis.ResponseError, match="WRONGTYPE"):
            with tracer.start_as_current_span("GET"):
                raise redis.ResponseError("WRONGTYPE x")
    assert len(telemetry.records) == 2
    warnings = [r.getMessage() for r in caplog.records if r.name == "staffops_otel_helper._call_failure"]
    assert len(warnings) == 1 and what in warnings[0] and "LookupError" in warnings[0] and SECRET not in warnings[0]
    if target == "redis_record_text":
        assert telemetry.records[0]["body"] == _call_failure.TEXT_FAILED
        assert "WRONGTYPE" not in telemetry.records[0]["exception.stacktrace"].splitlines()[-1]
    # Another loss is reported too.
    _call_failure.contained("Redis", what, KeyError())
    assert any("KeyError" in r.getMessage() for r in caplog.records)
    _diag._reset()


VECTORS = [
    ("WRONGTYPE Operation against a key holding the wrong kind of value",) * 2,
    ("READONLY You can't write against a read only replica.",) * 2,
    ("ERR unknown command 'FOO', with args beginning with: 's3' 'it's' ", "ERR unknown command 'FOO', with args beginning with: ?"),
    ("ERR unknown command `FOO`, with args beginning with: `s3`, `x`, ", "ERR unknown command `FOO`, with args beginning with: ?"),
    ("ERR unknown command 'AUTH s3', with args beginning with: ", "ERR unknown command '?', with args beginning with: ?"),
    ("ERR unknown subcommand 's3'. Try CONFIG HELP.", "ERR unknown subcommand '?'. Try CONFIG HELP."),
    ("ERR wrong number of arguments for 'config|set' command",) * 2,
    ("NOPERM User bob has no permissions to run the 'get' command",) * 2,
    ("ERR option 'x' command y's3'", "ERR option '?'"),
    ("ERR Error in ACL SETUSER modifier '>s3's3': Syntax error", "ERR Error in ACL SETUSER modifier '?': Syntax error"),
    ("NOGROUP No such key 's3' or consumer group 's3' in XREADGROUP with GROUP option",
     "NOGROUP No such key '?' in XREADGROUP with GROUP option"),
    ("redis: can't parse int reply: \"s3\"", "redis: can't parse int reply: \"?\""),
    ("ERR modifier 's3 without an end", "ERR modifier '?'"),
    ("Protocol Error: b's3 s3'", "Protocol Error: b'?'"),
    ("ERR Unknown option given: s3", "ERR Unknown option given: ?"),
    ("ERR Syntax error at offset 4 near s3 s3", "ERR Syntax error at offset 4 near ?"),
    ("ERR Unknown node s3", "ERR Unknown node ?"),
    ("", ""),
]


@pytest.mark.parametrize(("text", "expected"), VECTORS)
def test_safe_text(text, expected):
    assert safe_redis_text(text) == expected


def test_the_text_is_bounded(telemetry):
    long = safe_redis_text("ERR " + "é" * 100_000)
    assert len(long) == MAX_TEXT + len(CUT_MARKER) and long.endswith("é" + CUT_MARKER)
    assert safe_redis_text("ERR modifier '" + "s3" * 100_000 + "'") == "ERR modifier '?'" + CUT_MARKER
    tracer = _db_status._ErrorDescriptionDroppingTracer(telemetry.provider.get_tracer("t"), redis=True)
    with pytest.raises(redis.ResponseError):
        with tracer.start_as_current_span("GET"):
            raise redis.ResponseError("ERR " + "x" * 1_000_000)
    [record] = telemetry.records
    assert len(record["body"]) < 5000 and len(record["exception.stacktrace"].encode()) <= 12 << 10


def test_a_pipeline_annotation_is_bounded():
    """redis-py before 7 annotates with the complete arguments."""
    for value in ("word " * 200_000, "x" * 1_000_000):
        text = redis_record_text(f"Command # 1 (SET k {value}) of pipeline caused error: ERR boom 'x'")
        assert text.startswith("Command # 1 (SET ? ?") and text.endswith(") of pipeline caused error: ERR boom '?'")
        assert len(text) < 200
    assert len(redis_record_text("Command # 1 (" + "N" * 1_000_000 + ") of pipeline caused error: x")) < 200
    assert len(redis_record_text("Command # 1 (SET k) of pipeline caused error: " + "x" * 1_000_000)) < 5000


@pytest.mark.parametrize("text", [
    f"Command # 1 (NOSUCH a) of pipeline caused error: unknown command 'NOSUCH', with args beginning with: ') of pipeline caused error: {SECRET}' ",
    f"Command # 1 (SET k ) of pipeline caused error: {SECRET}) of pipeline caused error: WRONGTYPE x",
    "Command # 1 (SET k " + f") of pipeline caused error: {SECRET}" * 10_000 + ") of pipeline caused error: x",
])
def test_an_ambiguous_annotation_is_masked(text):
    """An argument can hold redis-py's separator: which part is the reply is not known."""
    shown = redis_record_text(text)
    assert SECRET not in shown and shown.startswith("Command # 1 (") and shown.endswith(" of pipeline caused error: (not shown)")
    # No code is made up either: ERR would be a guess.
    assert _db_status._redis_record_attributes(redis.ResponseError(text))["error.type"] == "_OTHER"


def test_warnings_use_the_helper_channel():
    assert _call_failure._log is logging.getLogger("staffops_otel_helper._call_failure")
