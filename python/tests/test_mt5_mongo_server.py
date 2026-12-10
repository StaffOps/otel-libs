"""specs/mongodb-instrumentation MT5: the [mongo] extra against a real replica set (PARITY_MONGO_URI).

Sync and asyncio clients: one span per API call (retries inside, one attempt
event), getMore siblings with cursor ids and links, bulk spans and their codes,
two spans for create_collection(check_exists=True), unsampled records and
points, the caller's cancellation, a swallowed abort, no cleanup spans, the
record and metric scope. The server is the replica set of the mongo step of
the CI job (`.github/actions/mongo`, `--setParameter enableTestCommands=1`).
"""

from __future__ import annotations

import asyncio
import logging
import time

import pytest

pymongo = pytest.importorskip("pymongo")
from pymongo import AsyncMongoClient, InsertOne, MongoClient, UpdateOne, errors  # noqa: E402

from mongo_telemetry import (  # noqa: E402
    DB, SCOPE, Telemetry, failpoint, failpoint_off, mongo_uri, without_helper_listener)
from staffops_otel_helper import _scope  # noqa: E402
from staffops_otel_helper.ext import mongo  # noqa: E402


class Env:
    """The server, an uninstrumented admin client for set-up, and the instrumentation of one test."""

    def __init__(self, uri: str, name: str) -> None:
        self.uri, self.app = uri, f"mt5-{name}"[:120]
        self.admin = MongoClient(uri)
        self.tel = None
        failpoint_off(self.admin)
        self.admin.drop_database(DB)

    def seed(self, *ids: int, coll: str = "items") -> None:
        if ids:
            self.admin[DB][coll].insert_many([{"_id": i} for i in ids])

    def fail(self, commands: list, **data) -> None:
        failpoint(self.admin, self.app, commands, **data)

    def instrument(self, sampled: bool = True, metric_target: bool = True) -> Telemetry:
        """After every set-up call: pymongo is patched by class, so the admin client is traced from here on."""
        self.tel = Telemetry(sampled).__enter__()
        assert mongo.instrument_mongo(metric_target=metric_target, tracer_provider=self.tel.tracer_provider,
                                      meter_provider=self.tel.meter_provider)
        return self.tel

    def client(self, **kw) -> MongoClient:
        return MongoClient(self.uri, appname=self.app, **kw)

    def async_client(self, **kw) -> AsyncMongoClient:
        return AsyncMongoClient(self.uri, appname=self.app, **kw)

    def close(self) -> None:
        mongo._uninstrument()
        if self.tel is not None:
            self.tel.__exit__()
        failpoint_off(self.admin)
        self.admin.drop_database(DB)
        self.admin.close()


@pytest.fixture
def env(request):
    e = Env(mongo_uri(), request.node.name.replace("[", "-").replace("]", ""))
    yield e
    e.close()


def _run(call):
    try:
        asyncio.run(call()) if asyncio.iscoroutinefunction(call) else call()
    except BaseException as e:  # noqa: BLE001
        return e
    return None


def _ok(span) -> None:
    assert span.status.status_code.name == "UNSET" and "error.type" not in span.attributes


def _failed(span, code: str) -> None:
    assert span.status.status_code.name == "ERROR" and not span.status.description
    assert span.attributes["db.response.status_code"] == code and span.attributes["error.type"] == code


# ── one span per call ─────────────────────────────────────────────────────

def test_find_span_shape_scope_metric_and_exemplar(env):
    """MG2, MG6, MG8: name, keys, configured address, cursor id, peer, scope; one point whose exemplar is the span."""
    env.seed(1, 2, 3)
    tel = env.instrument()
    client = env.client()
    app = tel.tracer_provider.get_tracer("app")
    with app.start_as_current_span("app-span") as parent:
        cursor = client[DB]["items"].find({}).sort("_id", 1).batch_size(2)
        next(cursor)
        next(cursor)
        cursor.close()  # killCursors: no span
    client.close()  # endSessions: no span
    (span,) = tel.mongo_spans()
    assert span.name == "find items" and span.kind.name == "CLIENT" and span.parent.span_id == parent.context.span_id
    assert span.instrumentation_scope.name == SCOPE and span.instrumentation_scope.version == (_scope.version() or None)
    attrs = dict(span.attributes)
    assert attrs["db.system.name"] == attrs["db.system"] == "mongodb"
    assert (attrs["db.namespace"], attrs["db.collection.name"], attrs["db.operation.name"]) == (DB, "items", "find")
    assert attrs["server.address"] == mongo.configured_address(client)[0] and "server.port" not in attrs
    assert attrs["db.mongodb.cursor_id"] != 0 and attrs["network.peer.address"] and attrs["network.peer.port"]
    assert not {"db.query.text", "db.statement", "db.query.summary"} & set(attrs)
    assert not parent.attributes, "the application span is untouched (MG-D2 private key)"
    ((scope, metric, point),) = tel.points()
    assert scope.name == SCOPE and metric.unit == "s" and point.count == 1
    assert dict(point.attributes) == {"db.system.name": "mongodb", "db.namespace": DB, "db.collection.name": "items",
                                      "db.operation.name": "find", "server.address": attrs["server.address"]}
    assert point.exemplars[0].span_id == span.context.span_id
    assert tel.records() == []


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
def test_retry_recovered_is_one_span_with_one_attempt_event(env, asynchronous):
    """MG2 (owner Q16, Q19): the retried find is one Unset span covering both attempts, one attempt event."""
    env.seed(1)
    env.fail(["find"], blockConnection=True, blockTimeMS=200, errorCode=6)
    tel = env.instrument()
    if asynchronous:
        async def call():
            client = env.async_client()
            assert await client[DB]["items"].find_one({"_id": 1}) == {"_id": 1}
            await client.close()
    else:
        def call():
            client = env.client()
            assert client[DB]["items"].find_one({"_id": 1}) == {"_id": 1}
            client.close()
    assert _run(call) is None
    (span,) = tel.mongo_spans()
    _ok(span)
    assert (span.end_time - span.start_time) / 1e9 >= 0.2
    (event,) = span.events
    assert event.name == "otelhelper.db.attempt_failed"
    assert event.attributes["error.type"] == event.attributes["db.response.status_code"] == "6"
    assert event.attributes["network.peer.address"] and "exception.message" not in event.attributes
    assert tel.records() == [] and len(tel.points()) == 1


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("ordered,docs", [(True, [2, 1, 3]), (False, [1, 2, 2])], ids=["ordered", "unordered"])
def test_insert_many_duplicate_key(env, asynchronous, ordered, docs):
    """MG4, MG-D5: one span, ERROR 11000 from the lowest-index write error, one record, no batch size (Q20)."""
    env.seed(1)
    tel = env.instrument()
    documents = [{"_id": i} for i in docs]
    if asynchronous:
        async def call():
            client = env.async_client()
            try:
                await client[DB]["items"].insert_many(documents, ordered=ordered)
            finally:
                await client.close()
    else:
        def call():
            client = env.client()
            try:
                client[DB]["items"].insert_many(documents, ordered=ordered)
            finally:
                client.close()
    assert isinstance(_run(call), errors.BulkWriteError)
    (span,) = tel.mongo_spans()
    assert span.name == "insert items" and "db.operation.batch.size" not in span.attributes
    _failed(span, "11000")
    (record,) = tel.records()
    assert record.attributes["error.type"] == "11000" and record.attributes["exception.type"] == \
        "pymongo.errors.BulkWriteError"
    assert (record.trace_id, record.span_id) == (span.context.trace_id, span.context.span_id)
    assert tel.record_scopes() == [(SCOPE, _scope.version() or None)]
    ((_, _, point),) = tel.points()
    assert point.attributes["error.type"] == point.attributes["db.response.status_code"] == "11000"


def test_mixed_bulk_write_and_unordered_second_batch(env):
    """MG-D8 bulk cases: [insert, update, insert duplicate] -> bulkWrite 11000; unordered [dup, update] the same."""
    env.seed(1)
    tel = env.instrument()
    client = env.client()
    coll = client[DB]["items"]
    assert isinstance(_run(lambda: coll.bulk_write([InsertOne({"_id": 2}), UpdateOne({"_id": 2}, {"$set": {"n": 1}}),
                                                    InsertOne({"_id": 1})])), errors.BulkWriteError)
    assert isinstance(_run(lambda: coll.bulk_write([InsertOne({"_id": 1}), UpdateOne({"_id": 1}, {"$set": {"n": 1}})],
                                                   ordered=False)), errors.BulkWriteError)
    client.close()
    spans = tel.mongo_spans()
    assert [s.name for s in spans] == ["bulkWrite items", "bulkWrite items"]
    assert [s.attributes["db.operation.batch.size"] for s in spans] == [3, 2]
    for s in spans:
        _failed(s, "11000")
    assert len(tel.records()) == 2


def test_create_collection_check_exists_is_two_spans(env):
    """MG-D2 recorded exception: listCollections then create, two spans; check_exists=False one."""
    tel = env.instrument()
    client = env.client()
    client[DB].create_collection("c1")
    client[DB].create_collection("c2", check_exists=False)
    client.close()
    assert [(s.name, s.attributes["db.operation.name"]) for s in tel.mongo_spans()] == [
        (f"listCollections {DB}", "listCollections"), ("create c1", "create"), ("create c2", "create")]


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
def test_getmore_spans_are_siblings_with_cursor_id_and_link(env, asynchronous):
    """MG2: find + two getMore, siblings under the caller's span, the same cursor id, links to the find span."""
    env.seed(1, 2, 3, 4, 5)
    tel = env.instrument()
    app = tel.tracer_provider.get_tracer("app")
    if asynchronous:
        async def call():
            client = env.async_client()
            with app.start_as_current_span("app-span"):
                docs = [d async for d in client[DB]["items"].find({}).sort("_id", 1).batch_size(2)]
            await client.close()
            assert len(docs) == 5
    else:
        def call():
            client = env.client()
            with app.start_as_current_span("app-span"):
                assert len(list(client[DB]["items"].find({}).sort("_id", 1).batch_size(2))) == 5
            client.close()
    assert _run(call) is None
    spans = tel.mongo_spans()
    parent = next(s for s in tel.spans() if s.name == "app-span")
    assert [s.name for s in spans] == ["find items", "getMore items", "getMore items"]
    assert {s.parent.span_id for s in spans} == {parent.context.span_id}
    assert len({s.attributes["db.mongodb.cursor_id"] for s in spans}) == 1
    for s in spans[1:]:
        assert s.attributes["db.operation.name"] == "getMore"
        assert [link.context.span_id for link in s.links] == [spans[0].context.span_id]
    assert sum(p.count for _, _, p in tel.points()) == 3


# ── outcomes ─────────────────────────────────────────────────────────────

def test_unsampled_call_keeps_its_record_and_point(env):
    """MG5, MG6: no span, one record, one point without an exemplar."""
    env.seed(1)
    env.fail(["find"], errorCode=2)
    tel = env.instrument(sampled=False)
    client = env.client()
    assert isinstance(_run(lambda: client[DB]["items"].find_one({"_id": 1})), errors.OperationFailure)
    client.close()
    assert tel.mongo_spans() == []
    (record,) = tel.records()
    assert record.attributes["error.type"] == "2" and record.attributes["db.response.status_code"] == "2"
    ((_, _, point),) = tel.points()
    assert point.attributes["error.type"] == "2" and not point.exemplars


def test_cancellation_is_not_a_failure(env):
    """MG4, MG-D5 item 5: an asyncio task cancelled by the caller ends Unset, no record, a point without error."""
    env.seed(1)
    env.fail(["find"], blockConnection=True, blockTimeMS=2000)
    tel = env.instrument()

    async def call():
        client = env.async_client()
        task = asyncio.ensure_future(client[DB]["items"].find_one({"_id": 1}))
        await asyncio.sleep(0.2)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        await client.close()
    assert _run(call) is None
    (span,) = tel.mongo_spans()
    _ok(span)
    assert tel.records() == []
    assert all("error.type" not in p.attributes for _, _, p in tel.points())


def test_command_error_client_error_and_deadline(env):
    """MG4: a server code twice; a client-side failure the D15 name; a deadline 50 or the D15 name."""
    env.seed(1)
    env.fail(["find"], errorCode=2)
    tel = env.instrument()
    client = env.client(retryReads=False)
    coll = client[DB]["items"]
    assert isinstance(_run(lambda: coll.find_one({"_id": 1})), errors.OperationFailure)
    mongo._uninstrument()
    env.fail(["find"], closeConnection=True)
    mongo.instrument_mongo(tracer_provider=tel.tracer_provider, meter_provider=tel.meter_provider)
    assert isinstance(_run(lambda: coll.find_one({"_id": 1})), errors.AutoReconnect)
    client.close()
    mongo._uninstrument()
    env.fail(["find"], blockConnection=True, blockTimeMS=1000)
    mongo.instrument_mongo(tracer_provider=tel.tracer_provider, meter_provider=tel.meter_provider)
    # A fresh client, as parity case mongo.client_error_deadline: after the closed connection above, the old
    # client's deadline could fire while reconnecting, before any command (MT5 CI, 2026-12-10).
    fresh = env.client(retryReads=False)

    def deadline():
        with pymongo.timeout(0.3):
            fresh[DB]["items"].find_one({"_id": 1})
    assert isinstance(_run(deadline), errors.PyMongoError)
    fresh.close()
    first, second, third = tel.mongo_spans()
    _failed(first, "2")
    assert first.attributes["db.namespace"] == DB
    assert second.attributes["error.type"].startswith("pymongo.errors.") and \
        "db.response.status_code" not in second.attributes
    assert third.status.status_code.name == "ERROR"
    code = third.attributes.get("db.response.status_code")
    assert (code == "50" == third.attributes["error.type"]) or \
        (code is None and third.attributes["error.type"].startswith("pymongo.errors."))
    # MG-D2: the command started -> the namespace; a deadline before any command -> the reduced shape.
    if "db.namespace" in third.attributes:
        assert third.attributes["db.namespace"] == DB and third.name == "find items"
    else:
        address = mongo.configured_address(fresh)[0]
        assert code is None and third.name == f"find {address}" and "network.peer.address" not in third.attributes
    assert len(tel.records()) == 3


def test_sensitive_command_records_no_text(env):
    """MG3, MG5: createUser fails with code 2; the record has no body or message, the span keeps the code."""
    env.fail(["createUser"], errorCode=2)
    tel = env.instrument()
    client = env.client()
    secret = "mt5-" + "test-only"
    command = {"createUser": "mt5_user", "pwd": secret, "roles": []}
    assert isinstance(_run(lambda: client[DB].command(command)), errors.OperationFailure)
    client.close()
    (span,) = tel.mongo_spans()
    assert span.name == f"createUser {DB}"
    _failed(span, "2")
    (record,) = tel.records()
    assert record.body == "" and record.attributes["exception.message"] == ""
    assert secret not in record.attributes["exception.stacktrace"]


def test_transactions_commit_span_and_swallowed_abort(env):
    """MG4: commitTransaction / abortTransaction spans on admin; an abort error the driver swallows is Unset."""
    env.admin[DB].create_collection("items")
    env.fail(["abortTransaction"], errorCode=2)
    tel = env.instrument()
    client = env.client()
    coll = client[DB]["items"]
    for outcome in ("commit", "abort"):
        with client.start_session() as session:
            session.start_transaction()
            coll.insert_one({"_id": outcome}, session=session)
            session.commit_transaction() if outcome == "commit" else session.abort_transaction()
    client.close()
    names = [s.name for s in tel.mongo_spans()]
    assert names == ["insert items", "commitTransaction admin", "insert items", "abortTransaction admin"]
    for s in tel.mongo_spans():
        _ok(s)
    assert tel.records() == []


def test_no_spans_for_cleanup_commands(env):
    """MG2: killCursors (an unexhausted cursor closed) and endSessions (client close) have no span."""
    env.seed(1, 2, 3)
    tel = env.instrument()
    client = env.client()
    cursor = client[DB]["items"].find({}).batch_size(1)
    next(cursor)
    cursor.close()
    with client.start_session() as session:
        client[DB]["items"].find_one({"_id": 1}, session=session)
    client.close()
    assert [s.name for s in tel.mongo_spans()] == ["find items", "find items"]


def test_client_bulk_write_and_its_error_code(env):
    """MG-D2: bulkWrite admin with the request count; an unordered error batch reports the lower index's code."""
    env.admin[DB].create_collection("items2", validator={"$jsonSchema": {"required": ["x"]}})
    env.seed(1)
    tel = env.instrument()
    client = env.client()
    client.bulk_write([pymongo.InsertOne({"_id": 7}, namespace=f"{DB}.items"),
                       pymongo.InsertOne({"_id": 7, "x": 1}, namespace=f"{DB}.items2")])
    assert isinstance(_run(lambda: client.bulk_write([pymongo.InsertOne({"_id": 5}, namespace=f"{DB}.items2"),
                                                      pymongo.InsertOne({"_id": 1}, namespace=f"{DB}.items")],
                                                     ordered=False)), errors.ClientBulkWriteException)
    client.close()
    ok, bad = tel.mongo_spans()
    for s in (ok, bad):
        assert s.name == "bulkWrite admin" and s.attributes["db.operation.batch.size"] == 2
        assert s.attributes["db.namespace"] == "admin" and "db.collection.name" not in s.attributes
    _ok(ok)
    _failed(bad, "121")


def test_change_stream_resume(env):
    """MG4: the failed getMore is ERROR with one record; the resume aggregate and getMore are new spans."""
    op_time = env.admin[DB].command("ping")["operationTime"]
    env.seed(1)
    env.fail(["getMore"], errorCode=43)
    tel = env.instrument()
    client = env.client()
    with client[DB]["items"].watch(batch_size=0, start_at_operation_time=op_time) as stream:
        deadline, change = time.monotonic() + 30, None
        while change is None and time.monotonic() < deadline:
            change = stream.try_next()
    client.close()
    assert change is not None
    spans = tel.mongo_spans()
    assert [s.name for s in spans] == ["aggregate items", "getMore items", "aggregate items", "getMore items"]
    _failed(spans[1], "43")
    assert [link.context.span_id for link in spans[3].links] == [spans[2].context.span_id]
    assert len(tel.records()) == 1


def test_client_created_before_instrument(env, caplog):
    """MG-D3 (spec M9): a client built before instrument_mongo() has no listener: spans without the command facts."""
    env.seed(1)
    early = without_helper_listener(env.client)
    tel = env.instrument()
    with caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
        early[DB]["items"].find_one({"_id": 1})
    early.close()
    (span,) = tel.mongo_spans()
    assert span.name.startswith("find ") and "db.namespace" not in span.attributes
    assert any("created before instrument_mongo()" in r.getMessage() for r in caplog.records)


# ── MT5 review (2026-12-10) ───────────────────────────────────────────────

def test_records_carry_no_document(env):
    """Item 2: a duplicate key in insert_many and a validation failure: no document value, no `op` or `errInfo`
    in the body, exception.message or the stack (server messages only, as Go's BulkWriteException.Error())."""
    env.admin[DB].create_collection("items2", validator={"$jsonSchema": {"required": ["x"]}})
    env.seed(1)
    tel = env.instrument()
    client = env.client()
    secret = "doc-" + "value-11"
    payload = [{"_id": 2, "s": secret}, {"_id": 1, "s": secret}]
    assert isinstance(_run(lambda: client[DB]["items"].insert_many(payload)), errors.BulkWriteError)
    bad = {"_id": 9, "s": secret}
    assert isinstance(_run(lambda: client[DB]["items2"].insert_one(bad)), errors.WriteError)
    client.close()
    records = tel.records()
    assert len(records) == 2
    for record in records:
        for text in (record.body, record.attributes["exception.message"], record.attributes["exception.stacktrace"]):
            assert secret not in text and "'op'" not in text and "errInfo" not in text and "full error" not in text
    assert records[0].body.startswith("batch op errors occurred: E11000")


def test_exhaust_cursor_batches_per_pymongo_version(env):
    """Item 4: pymongo 4.17 to 4.20.0 read later exhaust batches over the pinned connection without
    _retry_internal (mongo_client.py `if operation.conn_mgr:`), so they have no span; from 4.20.1 they pass
    through _retryable_read and each batch is a getMore span (the command event is published for each)."""
    env.seed(1, 2, 3, 4, 5)
    tel = env.instrument()
    client = env.client()
    docs = list(client[DB]["items"].find({}, cursor_type=pymongo.CursorType.EXHAUST).sort("_id", 1).batch_size(2))
    client.close()
    assert len(docs) == 5
    names = [s.name for s in tel.mongo_spans()]
    assert names[0] == "find items"
    if tuple(pymongo.version_tuple[:3]) >= (4, 20, 1):
        assert len(names) >= 2 and set(names[1:]) == {"getMore items"}, names
    else:
        assert names == ["find items"], names
