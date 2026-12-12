"""specs/mongodb-instrumentation MT5: the [mongo] extra without a MongoDB server.

Pure rules (configured address, request types, failure codes), the version gate
and the patch-target checks, and the span shapes of calls that never reach a
server (a client pointed at a closed port: server selection fails, so no
command is sent; design MG-D2 "Python call that sends no command"). The calls
against a real replica set are in test_mt5_mongo_server.py.
"""

from __future__ import annotations

import asyncio
import builtins
import logging
import re
from importlib.metadata import requires
from pathlib import Path

import pytest

pymongo = pytest.importorskip("pymongo")
from pymongo import AsyncMongoClient, InsertOne, MongoClient, UpdateOne, errors  # noqa: E402
from pymongo.operations import DeleteMany, DeleteOne, ReplaceOne, UpdateMany  # noqa: E402

from mongo_telemetry import SCOPE, Telemetry, without_helper_listener  # noqa: E402
from staffops_otel_helper import _console, _scope  # noqa: E402
from staffops_otel_helper.ext import mongo  # noqa: E402

_PY = Path(__file__).resolve().parent.parent
#: A closed port: server selection fails without a command (connection refused at once).
_DEAD = "mongodb://127.0.0.1:1/?serverSelectionTimeoutMS=200&connectTimeoutMS=200"


@pytest.fixture(autouse=True)
def clean():
    mongo._uninstrument()
    yield
    mongo._uninstrument()


@pytest.fixture(params=[True, False], ids=["sampled", "unsampled"])
def tel(request):
    with Telemetry(request.param) as t:
        assert mongo.instrument_mongo(tracer_provider=t.tracer_provider, meter_provider=t.meter_provider)
        t.sampled = request.param
        yield t


@pytest.fixture
def sampled():
    with Telemetry(True) as t:
        assert mongo.instrument_mongo(tracer_provider=t.tracer_provider, meter_provider=t.meter_provider)
        yield t


def _raises(call):
    try:
        call()
    except BaseException as e:  # noqa: BLE001
        return e
    return None


# ── packaging ─────────────────────────────────────────────────────────────

def test_extra_range_matches_the_ci_files_and_the_gate():
    """MG1/MG-D3: [mongo] holds pymongo (not in "all"); CI installs the same range; SUPPORTED is that range."""
    text = (_PY / "pyproject.toml").read_text(encoding="utf-8")
    extra = re.search(r'^mongo = \["pymongo>=(\d+)\.(\d+),<(\d+)\.(\d+)"\]$', text, re.M)
    assert extra, "pyproject.toml has the mongo extra"
    low, cap = (int(extra[1]), int(extra[2])), (int(extra[3]), int(extra[4]))
    assert mongo.SUPPORTED == (low, (cap[0], cap[1] - 1))
    assert re.search(r'^all = \["staffops-otel-helper\[aws,redis,sql\]"\]$', text, re.M), "mongo is not in all"
    drivers = (_PY / "ci" / "test-drivers.txt").read_text(encoding="utf-8")
    assert f"pymongo>={low[0]}.{low[1]},<{cap[0]}.{cap[1]}" in drivers.splitlines()
    assert f"pymongo=={low[0]}.{low[1]}.0" in (_PY / "ci" / "lower.txt").read_text(encoding="utf-8").splitlines()
    minors = [line.split(";")[0].strip() for line in (_PY / "ci" / "pymongo-minors.txt").read_text().splitlines()
              if line.strip() and not line.startswith("#")]
    got = [tuple(int(p) for p in m.split("==")[1].split(".")[:2]) for m in minors]
    want = [(4, m) for m in range(low[1], cap[1])]
    assert got == want, "one newest patch per supported minor"
    # Installed metadata normalizes the specifier order and the marker quotes (MT5 CI, 2026-12-10): parse it.
    from packaging.requirements import Requirement
    from packaging.specifiers import SpecifierSet

    meta = [Requirement(r) for r in requires("staffops-otel-helper") if r.startswith("pymongo")]
    assert len(meta) == 1 and meta[0].specifier == SpecifierSet(f">={low[0]}.{low[1]},<{cap[0]}.{cap[1]}")
    assert meta[0].marker.evaluate({"extra": "mongo"}) and not meta[0].marker.evaluate({"extra": "all"})


# ── pure rules ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("seeds,want", [
    ({("127.0.0.1", 27017)}, ("127.0.0.1", None)),
    ({("db.example.com", 27018)}, ("db.example.com", 27018)),
    ({("/tmp/mongodb-27017.sock", None)}, ("/tmp/mongodb-27017.sock", None)),
    ({("b.example.com", 27017), ("a.example.com", 27017)}, ("a.example.com,b.example.com", None)),
    ({("b.example.com", 27017), ("a.example.com", 27018)}, ("a.example.com:27018,b.example.com:27017", None)),
    ({("::1", 27018), ("a.example.com", 27017)}, ("[::1]:27018,a.example.com:27017", None)),
    ({(f"{c}.example.com", 27017) for c in "fedcba"},
     ("a.example.com,b.example.com,c.example.com,d.example.com,e.example.com", None)),
    (None, (None, None)),
    ([("", 1), (3, 4), (None,)], (None, None)),
])
def test_address_from_seeds(seeds, want):
    """MG-D2: sorted, comma-joined, at most five, ports only with a non-default one; one endpoint's port."""
    assert mongo.address_from_seeds(seeds) == want


def test_configured_address_of_real_clients():
    """The Q2 spike: the seeds and the SRV name are read from the client, credentials and options never."""
    clients = [MongoClient("mongodb://user:secret@B.example.com:27017,a.example.com:27019/db?replicaSet=rs",
                           connect=False),
               MongoClient("db.example.com", 27018, connect=False)]
    try:
        assert mongo.configured_address(clients[0]) == ("a.example.com:27019,b.example.com:27017", None)
        assert mongo.configured_address(clients[1]) == ("db.example.com", 27018)
    finally:
        for c in clients:
            c.close()

    class Srv:
        _resolve_srv_info = {"is_srv": True, "fqdn": "cluster.example.com", "seeds": {("x", 1)}}
    assert mongo.configured_address(Srv()) == ("mongodb+srv://cluster.example.com", None)


def test_request_types_and_bulk_names():
    """MG-D2 "one request type": the six model types read from pymongo's queued requests."""
    coll = MongoClient(_DEAD, connect=False)["d"]["c"]
    try:
        cases = [([InsertOne({}), InsertOne({})], "insert"),
                 ([UpdateOne({}, {"$set": {"n": 1}}), UpdateOne({}, {"$set": {"n": 2}})], "update"),
                 ([ReplaceOne({}, {"n": 1}), ReplaceOne({}, {"n": 2})], "update"),
                 ([UpdateOne({}, {"$set": {"n": 1}}), UpdateMany({}, {"$set": {"n": 2}})], "bulkWrite"),
                 ([UpdateOne({}, {"$set": {"n": 1}}), ReplaceOne({}, {"n": 2})], "bulkWrite"),
                 ([UpdateMany({}, [{"$set": {"n": 1}}]), UpdateMany({}, {"$set": {"n": 2}})], "update"),
                 ([DeleteOne({}), DeleteOne({})], "delete"),
                 ([DeleteMany({}), DeleteMany({})], "delete"),
                 ([DeleteOne({}), DeleteMany({})], "bulkWrite"),  # two of the six types, as UpdateOne + UpdateMany
                 ([InsertOne({}), DeleteOne({})], "bulkWrite")]
        from pymongo.synchronous.bulk import _Bulk

        for models, want in cases:
            blk = _Bulk(coll, True, None)
            for model in models:
                model._add_to_bulk(blk)
            assert mongo.bulk_operation_name(blk.ops) == want, models
    finally:
        coll.database.client.close()
    assert mongo.request_type(1, {"u": {}}) == "ReplaceOne" and mongo.request_type(9, {}) is None
    assert mongo.bulk_operation_name([(9, {})]) == "bulkWrite" and mongo.bulk_operation_name([object()]) == "bulkWrite"


def test_collection_of():
    assert mongo.collection_of("find", {"find": "items"}) == "items"
    assert mongo.collection_of("getMore", {"getMore": 5, "collection": "items"}) == "items"
    assert mongo.collection_of("createUser", {"createUser": "u"}) is None
    assert mongo.collection_of("aggregate", {"aggregate": 1}) is None
    assert mongo.collection_of("ping", {"ping": 1}) is None


def test_failure_codes_in_the_mg_d5_order():
    """MG-D5: lowest-index write error, then write concern, then the client bulk's error; else the D15 name."""
    F = mongo.failure_info  # noqa: N806
    assert F(errors.OperationFailure("x", 2), errors) == ("2", "2")
    assert F(errors.OperationFailure("x", 0), errors) == (None, "pymongo.errors.OperationFailure")
    assert F(errors.AutoReconnect("x"), errors) == (None, "pymongo.errors.AutoReconnect")
    assert F(errors.ServerSelectionTimeoutError("x"), errors) == (None, "pymongo.errors.ServerSelectionTimeoutError")
    # NotPrimaryError: an AutoReconnect whose details are the server reply (MT5 review, item 5; Go: mongo.ErrorCodes)
    assert F(errors.NotPrimaryError("not primary", {"ok": 0, "code": 10107, "errmsg": "not primary"}), errors) == \
        ("10107", "10107")
    bwe = errors.BulkWriteError({"writeErrors": [{"index": 2, "code": 121}, {"index": 0, "code": 11000}],
                                 "writeConcernErrors": [{"code": 64}]})
    assert F(bwe, errors) == ("11000", "11000")
    assert F(errors.BulkWriteError({"writeErrors": [], "writeConcernErrors": [{"code": 64}]}), errors) == ("64", "64")
    assert F(errors.BulkWriteError({"writeErrors": [], "writeConcernErrors": []}), errors) == \
        (None, "pymongo.errors.BulkWriteError")

    def client_bulk(**details):
        base = {"writeErrors": [], "writeConcernErrors": [], "error": None, "nInserted": 0, "nUpserted": 0,
                "nMatched": 0, "nModified": 0, "nDeleted": 0, "insertResults": {}, "updateResults": {},
                "deleteResults": {}}
        return errors.ClientBulkWriteException({**base, **details}, False)
    assert F(client_bulk(writeErrors=[{"idx": 1, "code": 11000}, {"idx": 0, "code": 121}]), errors) == ("121", "121")
    assert F(client_bulk(writeErrors={1: {"code": 11000}, 0: {"code": 121}}), errors) == ("121", "121")
    assert F(client_bulk(writeConcernErrors=[{"code": 64}]), errors) == ("64", "64")
    assert F(client_bulk(error=errors.AutoReconnect("n")), errors) == (None, "pymongo.errors.AutoReconnect")
    assert F(client_bulk(error=errors.OperationFailure("y", 91)), errors) == ("91", "91")
    assert F(client_bulk(error={"code": 8}), errors) == ("8", "8")
    assert F(client_bulk(error={}), errors) == (None, "pymongo.errors.ClientBulkWriteException")
    assert mongo._first_code("not entries", "idx") is None
    assert mongo._first_code([{"index": 0}, {"index": 1, "code": 5}], "index") is None, "never a later request"


def test_small_readers():
    assert mongo._positive_code(True) is None and mongo._positive_code(-1) is None
    assert mongo._get(object(), "k") is None
    assert mongo._label_text(None) is None and mongo._label_text("find") == "find"
    from pymongo.operations import _Op

    assert mongo._label_text(_Op.RENAME) == "rename"
    assert mongo._peer(("h", 1)) == {"network.peer.address": "h", "network.peer.port": 1}
    assert mongo._peer(("/tmp/x.sock", None)) == {"network.peer.address": "/tmp/x.sock"}
    assert mongo._peer(None) == {} and mongo._peer(("", 1)) == {}
    assert mongo._link_key(None, 5) == (None, 5)
    assert mongo._type_from_name("AutoReconnect", errors) == "pymongo.errors.AutoReconnect"
    assert mongo._type_from_name("Nope", errors) == "_OTHER" and mongo._type_from_name(None, errors) == "_OTHER"


def test_cursor_links_are_bounded(monkeypatch):
    monkeypatch.setattr(mongo, "_CURSOR_LINKS_MAX", 2)
    for i in range(1, 4):
        mongo._remember_cursor((None, i), i)
    assert list(mongo._cursor_links) == [(None, 2), (None, 3)]
    assert mongo._cursor_context((None, 2), forget=True) == 2 and mongo._cursor_context((None, 2)) is None


# ── instrument_mongo: gate, targets, options ──────────────────────────────

def _originals():
    from pymongo.synchronous.bulk import _Bulk
    from pymongo.synchronous.collection import Collection

    return (MongoClient.__dict__["_retry_internal"], AsyncMongoClient.__dict__["_retry_internal"],
            _Bulk.__dict__["execute"], Collection.__dict__["insert_many"])


@pytest.mark.parametrize("version", [(4, 16, 0), (4, 12, 1), (4, 21, 0), (5, 0, 0), None])
def test_version_gate(monkeypatch, caplog, version):
    """MG-D3: outside the tested minors one diagnostics line, nothing patched, the application unaffected."""
    before = _originals()
    monkeypatch.setattr(pymongo, "version_tuple", version, raising=False)
    with caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
        assert mongo.instrument_mongo() is False
        assert mongo.instrument_mongo() is False
    lines = [r.getMessage() for r in caplog.records if r.name == "staffops_otel_helper.ext.mongo"]
    assert len(lines) == 1 and "outside the tested versions 4.17 to 4.20.x" in lines[0]
    assert _originals() == before and mongo._settings[0] is None


@pytest.mark.parametrize("target", [
    ("pymongo.synchronous.bulk", "_Bulk", "no_such_method", False, mongo._wrap_insert_many),
    ("pymongo.synchronous.bulk", "_Bulk", "execute", True, mongo._wrap_insert_many),  # not a coroutine
    ("pymongo.synchronous.collection", "Collection", "insert_many", False, mongo._wrap_retry),
])
def test_missing_or_changed_target_patches_nothing(monkeypatch, caplog, target):
    before = _originals()
    targets = list(mongo._TARGETS) + [target]
    if target[2] == "insert_many":  # an insert_many whose signature fails the _retry_internal check
        targets[-1] = ("pymongo.synchronous.collection", "Collection", "_retry_internal", False, mongo._wrap_retry)
        from pymongo.synchronous.collection import Collection

        monkeypatch.setattr(Collection, "_retry_internal", lambda self, func, session, operation: None, raising=False)
    monkeypatch.setattr(mongo, "_TARGETS", tuple(targets))
    with caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
        assert mongo.instrument_mongo() is False
    assert any("MongoDB is not instrumented" in r.getMessage() and "lacks" in r.getMessage() for r in caplog.records)
    assert _originals() == before and mongo._settings[0] is None


def test_import_error_names_the_extra(monkeypatch):
    real = builtins.__import__

    def fake(name, *args, **kwargs):
        if name == "pymongo":
            raise ModuleNotFoundError("No module named 'pymongo'", name="pymongo")
        return real(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake)
    with pytest.raises(ImportError, match=r"\[mongo\] extra"):
        mongo.instrument_mongo()


def test_metric_target_must_be_a_bool():
    with pytest.raises(TypeError, match="metric_target"):
        mongo.instrument_mongo(metric_target="no")


def test_instrument_twice_patches_once_and_uninstrument_restores():
    before = _originals()
    assert mongo.instrument_mongo() is True
    patched = _originals()
    assert all(getattr(p, "_staffops_original", None) is o for p, o in zip(patched, before))
    assert mongo.instrument_mongo(metric_target=False) is True
    assert _originals() == patched and mongo._settings[0].metric_target is False
    mongo._uninstrument()
    assert _originals() == before


def test_global_providers_followed(monkeypatch):
    """Without explicit providers the global ones are resolved at each call (setup may come later)."""
    assert mongo.instrument_mongo()
    settings = mongo._settings[0]
    first = settings.tracer()
    assert settings.tracer() is first and settings.histogram() is settings.histogram()


# ── calls that send no command (closed port) ──────────────────────────────

def test_server_selection_failure_has_the_reduced_shape(tel):
    """MG-D2: no namespace, collection, peer or code; name {op} {server.address:port}; record and point kept."""
    client = MongoClient(_DEAD, appname="mt5-dead")
    try:
        exc = _raises(lambda: client["parity_mt5"]["items"].find_one({"_id": 1}))
    finally:
        client.close()
    assert isinstance(exc, errors.ServerSelectionTimeoutError)
    (scope, metric, point), = tel.points()
    assert scope.name == SCOPE and scope.version == (_scope.version() or None) and metric.unit == "s"
    assert dict(point.attributes) == {"db.system.name": "mongodb", "db.operation.name": "find",
                                      "server.address": "127.0.0.1", "server.port": 1,
                                      "error.type": "pymongo.errors.ServerSelectionTimeoutError"}
    (record,) = tel.records()
    assert record.attributes["error.type"] == "pymongo.errors.ServerSelectionTimeoutError"
    assert record.attributes["db.system.name"] == "mongodb" and "db.response.status_code" not in record.attributes
    assert record.body and record.attributes["exception.stacktrace"].startswith("Traceback")
    assert tel.record_scopes() == [(SCOPE, _scope.version() or None)]
    assert [r.instrumentation_scope.schema_url for r in tel.logs.get_finished_logs()] == [_scope.SCHEMA_URL]
    if not tel.sampled:
        assert tel.mongo_spans() == [] and not point.exemplars
        return
    (span,) = tel.mongo_spans()
    assert span.name == "find 127.0.0.1:1" and span.kind.name == "CLIENT"
    assert span.status.status_code.name == "ERROR" and not span.status.description
    assert dict(span.attributes) == {"db.system.name": "mongodb", "db.system": "mongodb", "db.operation.name": "find",
                                     "server.address": "127.0.0.1", "server.port": 1,
                                     "error.type": "pymongo.errors.ServerSelectionTimeoutError"}
    assert [(e.name, dict(e.attributes)) for e in span.events] == \
        [("exception", {"exception.type": "pymongo.errors.ServerSelectionTimeoutError"})]
    assert (record.trace_id, record.span_id) == (span.context.trace_id, span.context.span_id)
    assert point.exemplars[0].span_id == span.context.span_id


def test_server_selection_failure_async(sampled):
    async def call():
        client = AsyncMongoClient(_DEAD, appname="mt5-dead-async")
        try:
            return await client["parity_mt5"]["items"].find_one({"_id": 1})
        finally:
            await client.close()

    assert isinstance(_raises(lambda: asyncio.run(call())), errors.ServerSelectionTimeoutError)
    (span,) = sampled.mongo_spans()
    assert span.name == "find 127.0.0.1:1" and span.status.status_code.name == "ERROR"
    assert len(sampled.records()) == 1


def test_bulk_spans_carry_the_bulk_facts_without_a_server(sampled):
    """MG-D2: a bulk's object gives namespace, collection, name and size; insert_many has no size (Q20)."""
    client = MongoClient(_DEAD)
    coll = client["parity_mt5"]["items"]
    try:
        _raises(lambda: coll.insert_many([{"_id": 1}, {"_id": 2}]))
        _raises(lambda: coll.bulk_write([InsertOne({"_id": 1}), InsertOne({"_id": 2})]))
        _raises(lambda: coll.bulk_write([InsertOne({"_id": 1}), UpdateOne({"_id": 1}, {"$set": {"n": 1}})]))
        _raises(lambda: coll.bulk_write([InsertOne({"_id": 3})]))
        _raises(lambda: client.bulk_write([pymongo.InsertOne({"_id": 1}, namespace="parity_mt5.items"),
                                           pymongo.InsertOne({"_id": 1}, namespace="parity_mt5.items2")]))
        assert isinstance(_raises(lambda: coll.bulk_write([])), errors.InvalidOperation)  # refused: no span
    finally:
        client.close()
    spans = sampled.mongo_spans()
    assert [s.name for s in spans] == ["insert items", "insert items", "bulkWrite items", "insert items",
                                       "bulkWrite admin"]
    assert [s.attributes.get("db.operation.batch.size") for s in spans] == [None, 2, 2, None, 2]
    assert all(s.attributes["db.namespace"] == "parity_mt5" for s in spans[:4])
    assert spans[4].attributes["db.namespace"] == "admin" and "db.collection.name" not in spans[4].attributes
    assert all(s.attributes["error.type"] == "pymongo.errors.ServerSelectionTimeoutError" for s in spans)
    assert len(sampled.records()) == 5 and len(sampled.points()) == 3  # three attribute sets


def test_bulk_async_without_a_server(sampled):
    async def call():
        client = AsyncMongoClient(_DEAD)
        coll = client["parity_mt5"]["items"]
        try:
            await coll.insert_many([{"_id": 1}, {"_id": 2}])
        except errors.PyMongoError:
            pass
        try:
            await client.bulk_write([pymongo.InsertOne({"_id": 1}, namespace="parity_mt5.items")])
        except errors.PyMongoError:
            pass
        await client.close()

    asyncio.run(call())
    spans = sampled.mongo_spans()
    assert [s.name for s in spans] == ["insert items", "bulkWrite admin"]
    assert all("db.operation.batch.size" not in s.attributes for s in spans)


def test_metric_target_off_drops_namespace_and_collection():
    with Telemetry(True) as t:
        assert mongo.instrument_mongo(metric_target=False, tracer_provider=t.tracer_provider,
                                      meter_provider=t.meter_provider)
        client = MongoClient(_DEAD)
        try:
            _raises(lambda: client["parity_mt5"]["items"].insert_many([{"_id": 1}]))
        finally:
            client.close()
        (span,) = t.mongo_spans()
        assert span.attributes["db.namespace"] == "parity_mt5" and span.attributes["db.collection.name"] == "items"
        ((_, _, point),) = t.points()
        assert "db.namespace" not in point.attributes and "db.collection.name" not in point.attributes


def test_client_created_before_instrument_is_reported_once(caplog):
    early = without_helper_listener(lambda: MongoClient(_DEAD))
    try:
        with Telemetry(True) as t, caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
            assert mongo.instrument_mongo(tracer_provider=t.tracer_provider, meter_provider=t.meter_provider)
            for _ in range(2):
                _raises(lambda: early["parity_mt5"]["items"].find_one({}))
            late = MongoClient(_DEAD)
            _raises(lambda: late["parity_mt5"]["items"].find_one({}))
            late.close()
        lines = [r.getMessage() for r in caplog.records if "created before instrument_mongo()" in r.getMessage()]
        assert len(lines) == 1
        assert len(t.mongo_spans()) == 3, "the early client is still traced"
    finally:
        early.close()


def test_scope_is_protected_and_records_use_the_package_scope_on_stdout():
    """MG-D9: StaffOps.OtelHelper.* is never disabled (SF10); the stdout fallback names the package scope."""
    from staffops_otel_helper._scope_filter import PROTECTED_PREFIX

    assert SCOPE.startswith(PROTECTED_PREFIX) and _scope.MONGO == SCOPE
    assert _scope.RECORD_LOGGERS["staffops_otel_helper.failure.mongo"] == SCOPE  # MX7/MX8 add their own
    assert _console.is_failure_record("staffops_otel_helper.failure.mongo")
    record = logging.LogRecord("staffops_otel_helper.failure.mongo", logging.ERROR, __file__, 1, "boom", None, None)
    import json

    assert json.loads(_console.JSONFormatter().format(record))["logger"] == SCOPE


def test_record_scope_falls_back_to_the_public_emit(monkeypatch):
    """HelperLogHandler: a failure of the versioned path still exports the record under the scope name."""
    with Telemetry(True) as t:
        monkeypatch.setattr(_scope, "version", lambda: (_ for _ in ()).throw(RuntimeError("x")))
        logging.getLogger("staffops_otel_helper.failure.mongo").error("boom")
        # The public path asks get_logger(name) without a version: API 1.42 defaults it to "" (_logs/_internal
        # get_logger, instrumenting_library_version: str = ""), 1.46 to None; either way no version (MT5 CI).
        ((name, version),) = t.record_scopes()
        assert name == SCOPE and not version


# ── wrappers with a stand-in driver (branches no server reaches) ──────────

class _Client:
    """The attributes the wrappers read from a pymongo client."""

    def __init__(self):
        self._resolve_srv_info = {"is_srv": False, "seeds": {("db.example.com", 27017)}}
        listener = mongo._listener[0]
        # pymongo 4.17-4.20: _EventListeners.event_listeners is a method (monitoring.py:1494 / :1476), not a property.
        self._event_listeners = type("L", (), {"event_listeners": lambda _self: [listener]})()


class _Event:
    def __init__(self, name, **kw):
        self.command_name, self.database_name = name, kw.pop("db", "d")
        self.connection_id = kw.pop("connection_id", ("10.0.0.1", 27017))
        self.command, self.reply, self.failure = kw.pop("command", {}), kw.pop("reply", {}), kw.pop("failure", {})


def test_cancellation_and_swallowed_abort_are_not_failures(sampled):
    """MG-D5 item 5 and MG-D2 transactions: KeyboardInterrupt (sync cancellation) and an abort error are Unset."""
    wrapped = mongo._wrap_retry(lambda self, func, session, bulk, operation: (_ for _ in ()).throw(KeyboardInterrupt()))
    assert isinstance(_raises(lambda: wrapped(_Client(), None, None, None, "find")), KeyboardInterrupt)

    def abort(self, func, session, bulk, operation):
        mongo._on_started(_Event("abortTransaction", db="admin"))
        raise errors.OperationFailure("abort failed", 2)
    assert isinstance(_raises(lambda: mongo._wrap_retry(abort)(_Client(), None, None, None, "abortTransaction")),
                      errors.OperationFailure)
    spans = sampled.mongo_spans()
    assert [s.name for s in spans] == ["find db.example.com", "abortTransaction admin"]
    assert all(s.status.status_code.name == "UNSET" and "error.type" not in s.attributes for s in spans)
    assert sampled.records() == []
    assert all("error.type" not in p.attributes for _, _, p in sampled.points())


def test_handshake_cleanup_and_foreign_events_are_ignored(sampled):
    app = sampled.tracer_provider.get_tracer("app")
    with app.start_as_current_span("app-span") as parent:
        mongo._on_started(_Event("find", command={"find": "items"}))  # no helper operation: nothing written

        def call(self, func, session, bulk, operation):
            mongo._on_started(_Event("saslStart", db="admin"))
            mongo._on_started(_Event("killCursors"))
            mongo._on_started(_Event("hello", command={"hello": 1, "speculativeAuthenticate": {}}))
            mongo._on_started(_Event("find", command={"find": "items"}))
            mongo._on_succeeded(_Event("find", reply={"cursor": {"id": 0}}))
            mongo._on_failed(_Event("saslContinue"))
            return "ok"
        assert mongo._wrap_retry(call)(_Client(), None, None, None, operation="find") == "ok"
    assert not parent.attributes
    (span,) = sampled.mongo_spans()
    assert span.name == "find items" and span.attributes["network.peer.address"] == "10.0.0.1"
    assert "db.mongodb.cursor_id" not in span.attributes and not span.events


def test_user_run_hello_is_named_and_speculative_auth_is_sensitive(sampled):
    secret = "secret" + " text"

    def call(self, func, session, bulk, operation):
        mongo._on_started(_Event("hello", db="admin", command={"hello": 1, "speculativeAuthenticate": {}}))
        raise errors.OperationFailure(secret, 18)
    _raises(lambda: mongo._wrap_retry(call)(_Client(), None, None, None, "hello"))
    (span,) = sampled.mongo_spans()
    assert span.name == "hello admin" and span.attributes["error.type"] == "18"
    (record,) = sampled.records()
    assert record.body == "" and record.attributes["exception.message"] == ""
    assert "secret text" not in record.attributes["exception.stacktrace"]


def test_attempt_event_from_a_network_failure(sampled):
    def call(self, func, session, bulk, operation):
        mongo._on_started(_Event("find", command={"find": "items"}, connection_id=("10.0.0.1", 27017)))
        mongo._on_failed(_Event("find", failure={"errmsg": "x", "errtype": "AutoReconnect"},
                                connection_id=("10.0.0.1", 27017)))
        mongo._on_started(_Event("find", command={"find": "items"}, connection_id=("10.0.0.2", 27017)))
        mongo._on_succeeded(_Event("find", reply={"cursor": {"id": 9}}, connection_id=("10.0.0.2", 27017)))
        return None
    mongo._wrap_retry(call)(_Client(), None, None, None, "find")
    (span,) = sampled.mongo_spans()
    (event,) = span.events
    assert event.name == "otelhelper.db.attempt_failed"
    assert dict(event.attributes) == {"error.type": "pymongo.errors.AutoReconnect",
                                      "network.peer.address": "10.0.0.1", "network.peer.port": 27017}
    assert span.attributes["network.peer.address"] == "10.0.0.2" and span.attributes["db.mongodb.cursor_id"] == 9


class _BrokenEvent:
    """An event whose payload cannot be read."""

    command_name, database_name, connection_id = "find", "d", None

    @property
    def command(self):
        raise RuntimeError("command")

    @property
    def reply(self):
        raise RuntimeError("reply")

    @property
    def failure(self):
        raise RuntimeError("failure")


def test_helper_failures_never_reach_the_call(sampled, monkeypatch, caplog):
    """A failure of the helper's own code is one diagnostics line; the call and its result are untouched."""
    def call(self, func, session, bulk, operation):
        mongo._on_started(_BrokenEvent())
        mongo._on_succeeded(_BrokenEvent())
        mongo._on_failed(_BrokenEvent())
        return 42

    settings = mongo._settings[0]
    with caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
        assert mongo._wrap_retry(call)(_Client(), None, None, None, "find") == 42
        monkeypatch.setattr(settings, "histogram", lambda: (_ for _ in ()).throw(RuntimeError("h")))
        assert mongo._wrap_retry(call)(_Client(), None, None, None, "find") == 42
        monkeypatch.setattr(settings, "tracer", lambda: (_ for _ in ()).throw(RuntimeError("t")))
        assert mongo._wrap_retry(call)(_Client(), None, None, None, "find") == 42
    text = "\n".join(r.getMessage() for r in caplog.records)
    for line in ("MongoDB command event not recorded", "was not completed", "A MongoDB call is not traced"):
        assert line in text
    assert len(sampled.mongo_spans()) == 2


def test_bulk_facts_failure_runs_untraced(sampled, caplog):
    class Broken:
        ops = [(0, {})]
        executed = False
        collection = property(lambda self: 1 / 0)
    with caplog.at_level(logging.WARNING, logger="staffops_otel_helper"):
        assert mongo._wrap_bulk(lambda self: "done", mongo._collection_bulk)(Broken()) == "done"
    assert sampled.mongo_spans() == []
    assert any("bulk write is not traced" in r.getMessage() for r in caplog.records)


def test_inner_calls_are_suppressed_inside_a_helper_operation(sampled):
    inner = mongo._wrap_retry(lambda self, *a, **k: "inner")

    def outer(self, func, session, bulk, operation):
        return inner(_Client(), None, None, None, "getMore")
    assert mongo._wrap_retry(outer)(_Client(), None, None, None, "find") == "inner"
    assert [s.name for s in sampled.mongo_spans()] == ["find db.example.com"]


def test_uninstrumented_wrappers_pass_through():
    wrapped = mongo._wrap_retry(lambda self, *a, **k: "plain")
    assert wrapped(_Client(), None, None, None, "find") == "plain"
    assert mongo._wrap_bulk(lambda self: "plain", mongo._client_bulk)(object()) == "plain"
    mongo._on_started(_Event("find"))  # no settings: ignored


# ── MT5 review (2026-12-10) ───────────────────────────────────────────────

def test_record_text_holds_server_messages_only():
    """Item 2: no ", full error:" details, no bulk ``op`` document or ``errInfo`` in the record text."""
    secret = "doc-" + "value-7"
    failure = errors.OperationFailure("E11000 duplicate key", 11000,
                                      {"ok": 0, "code": 11000, "errmsg": "E11000 dup", "keyValue": {"k": secret}})
    assert mongo.record_message(failure, errors) == "E11000 dup"
    assert mongo.record_message(errors.OperationFailure("plain"), errors) == "plain"
    bulk = errors.BulkWriteError({"writeErrors": [{"index": 1, "code": 121, "errmsg": "later", "op": {"x": secret}},
                                                  {"index": 0, "code": 11000, "errmsg": "first",
                                                   "op": {"_id": secret}, "errInfo": {"v": secret}}],
                                  "writeConcernErrors": []})
    assert mongo.record_message(bulk, errors) == "batch op errors occurred: first"
    assert mongo.record_message(errors.BulkWriteError({"writeErrors": [], "writeConcernErrors": [{"errmsg": "wc"}]}),
                                errors) == "batch op errors occurred: wc"
    assert mongo.record_message(errors.BulkWriteError({}), errors) == "batch op errors occurred"
    inner = errors.NotPrimaryError("not primary", {"errmsg": "not primary", "code": 10107, "x": secret})
    client_bulk = errors.ClientBulkWriteException({"writeErrors": [], "writeConcernErrors": [], "error": inner}, False)
    assert mongo.record_message(client_bulk, errors) == "batch op errors occurred: not primary"
    assert mongo.record_message(errors.ClientBulkWriteException({"error": {"errmsg": "boom"}}, False), errors) == \
        "batch op errors occurred: boom"


def test_bulk_record_has_no_document(sampled):
    """Item 2 through the wrapper: body, exception.message and the stack carry no document value."""
    secret = "doc-" + "value-8"
    details = {"writeErrors": [{"index": 0, "code": 11000, "errmsg": "E11000 dup", "op": {"_id": secret}}],
               "writeConcernErrors": [], "nInserted": 0, "nUpserted": 0, "nMatched": 0, "nModified": 0,
               "nRemoved": 0, "upserted": []}

    def call(self, func, session, bulk, operation):
        raise errors.BulkWriteError(details)
    _raises(lambda: mongo._wrap_retry(call)(_Client(), None, None, None, "insert"))
    (record,) = sampled.records()
    for text in (record.body, record.attributes["exception.message"], record.attributes["exception.stacktrace"]):
        assert secret not in text and "'op'" not in text
    assert record.body == "batch op errors occurred: E11000 dup"
    assert record.attributes["exception.stacktrace"].rstrip().endswith("batch op errors occurred: E11000 dup")


def test_commit_labelled_abort_is_still_a_commit(sampled):
    """Item 3: pymongo 4.13 / 4.14 passed the label _Op.ABORT for commit too (client_session.py:858); the command
    name comes from _finish_transaction_with_retry whatever the label, so a commit that fails before sending is
    ERROR and recorded (the label shape is kept in the test although the floor is now 4.17)."""
    from pymongo.operations import _Op

    def retry_internal(self, func, session, bulk, operation, **kwargs):
        raise errors.ServerSelectionTimeoutError("no server")
    wrapped = mongo._wrap_retry(retry_internal)

    class Session:
        def _finish_transaction_with_retry(self, command_name):
            return wrapped(_Client(), None, self, None, retryable=True, operation=_Op.ABORT)
    finish = mongo._wrap_finish(Session._finish_transaction_with_retry)
    assert isinstance(_raises(lambda: finish(Session(), "commitTransaction")), errors.ServerSelectionTimeoutError)
    assert isinstance(_raises(lambda: finish(Session(), command_name="abortTransaction")), errors.PyMongoError)
    commit, abort = sampled.mongo_spans()
    assert commit.name == "commitTransaction db.example.com" and commit.status.status_code.name == "ERROR"
    assert commit.attributes["error.type"] == "pymongo.errors.ServerSelectionTimeoutError"
    assert abort.name == "abortTransaction db.example.com" and abort.status.status_code.name == "UNSET"
    assert len(sampled.records()) == 1

    async def run():
        async def retry_async(self, func, session, bulk, operation, **kwargs):
            raise errors.ServerSelectionTimeoutError("no server")
        inner = mongo._wrap_retry_async(retry_async)

        class AsyncSession:
            async def _finish_transaction_with_retry(self, command_name):
                return await inner(_Client(), None, self, None, retryable=True, operation=_Op.ABORT)
        await mongo._wrap_finish_async(AsyncSession._finish_transaction_with_retry)(AsyncSession(), "commitTransaction")
    assert isinstance(_raises(lambda: asyncio.run(run())), errors.ServerSelectionTimeoutError)
    assert sampled.mongo_spans()[-1].name == "commitTransaction db.example.com"


def test_a_context_copied_from_an_ended_call_starts_its_own_span(sampled):
    """Item 7: a task created during a call copies the context, _ACTIVE included; once the call ended, its own
    calls get spans and its command events touch no ended span."""
    import contextvars

    copies = []

    def first(self, func, session, bulk, operation):
        copies.append(contextvars.copy_context())
        return 1
    mongo._wrap_retry(first)(_Client(), None, None, None, "find")

    def second(self, func, session, bulk, operation):
        mongo._on_started(_Event("count", command={"count": "items"}))
        return 2
    assert copies[0].run(lambda: mongo._wrap_retry(second)(_Client(), None, None, None, "count")) == 2
    copies[0].run(lambda: mongo._on_started(_Event("find", command={"find": "late"})))
    names = [s.name for s in sampled.mongo_spans()]
    assert names == ["find db.example.com", "count items"]


def test_sensitive_stack_has_no_source_lines(sampled):
    """Item 9: a sensitive command written inline: its arguments never reach the stack."""
    def call(self, func, session, bulk, operation):
        mongo._on_started(_Event("createUser", command={}))
        raise errors.OperationFailure("bad", 2, {"errmsg": "bad", "code": 2, "pwd": "inline-literal-9"})  # noqa: E501
    _raises(lambda: mongo._wrap_retry(call)(_Client(), None, None, None, "createUser"))
    (record,) = sampled.records()
    stack = record.attributes["exception.stacktrace"]
    assert "inline-literal-9" not in stack and record.body == "" and record.attributes["exception.message"] == ""
    assert stack.startswith("Traceback") and '  File "' in stack
    assert not any(line.startswith("    ") for line in stack.splitlines())
