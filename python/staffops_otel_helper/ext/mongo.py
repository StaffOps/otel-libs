"""Opt-in MongoDB instrumentation for pymongo (specs/mongodb-instrumentation, task MT5).

One CLIENT span per API call, retries, server selection and pool checkout
included (design MG-D2), created by the helper itself: pymongo has no operation
hook and contrib's pymongo instrumentation makes one span per command, so it is
not used (owner Q18, 2026-12-04). Two patch points, sync and async (MG-D3):

1. ``MongoClient._retry_internal`` / ``AsyncMongoClient._retry_internal``: every
   retryable read and write, every cursor batch (``getMore``), commit and abort.
2. ``_Bulk.execute`` / ``_AsyncBulk.execute`` and ``_ClientBulk.execute`` /
   ``_AsyncClientBulk.execute``: ``insert_many``, ``bulk_write`` and the client
   ``bulk_write``, whose errors are raised outside patch point 1. While a helper
   span is active (a private ``ContextVar``), patch point 1 starts none.

The public ``Collection.insert_many`` / ``AsyncCollection.insert_many`` are
wrapped only to set a private flag: an ``insert_many`` carries no
``db.operation.batch.size`` (owner Q20, 2026-12-07). The helper's own
``CommandListener`` (registered by :func:`instrument_mongo`) writes the first
command's name, namespace and collection, ``network.peer.*``, the cursor id and
the attempt events, onto the helper's span only (never onto the current span).

The wrappers take ``*args, **kwargs`` and read only the bulk object and
``operation`` (by name, else by the position checked at patch time). The
installed pymongo must be in :data:`SUPPORTED` (minor versions), else nothing
is patched and one diagnostics line says why; a missing patch target behaves
the same.
"""

from __future__ import annotations

import collections
import contextvars
import functools
import inspect
import logging
import threading
import time
from collections.abc import Mapping
from typing import Any

from opentelemetry import metrics, trace
from opentelemetry.trace import SpanKind, Status, StatusCode

from staffops_otel_helper import _scope
from staffops_otel_helper._diag import warn_contained, warn_once_per_process
from staffops_otel_helper._failure import (
    _qualified,
    db_stacktrace,
    emit_exception_record,
    error_type,
    is_cancellation,
)
from staffops_otel_helper._semconv import legacy_db_keys_enabled
from staffops_otel_helper._support import missing_dependency_hint as _missing_hint

_log = logging.getLogger("staffops_otel_helper.ext.mongo")
#: The record channel of this package: scope StaffOps.OtelHelper.Mongo (MG-D9, owner Q14; _scope.RECORD_LOGGERS).
_record_log = logging.getLogger("staffops_otel_helper.failure.mongo")

SCOPE = _scope.MONGO
METRIC_NAME = "db.client.operation.duration"
#: semconv v1.45 advice for ``db.client.operation.duration`` (as Go and the SQL path).
BUCKETS = (0.001, 0.005, 0.01, 0.05, 0.1, 0.5, 1.0, 5.0, 10.0)
#: The span event of a failed attempt that was retried (owner Q16 and Q19, design MG-D2).
ATTEMPT_EVENT = "otelhelper.db.attempt_failed"
#: Tested pymongo minor versions, inclusive. 4.17 is the first where every command-sending collection and
#: database method runs through ``_retry_internal`` (4.16.0 still checks out a connection directly in
#: ``Collection._create``, ``create_indexes``, ``drop_indexes``, ``rename``, ``Database.command``,
#: ``drop_collection``, ``MongoClient.drop_database``: no span there; MT5 CI, 2026-12-10); 4.20 the newest.
SUPPORTED = ((4, 17), (4, 20))
_SYSTEM = "mongodb"
_DEFAULT_PORT = 27017
_MAX_ENDPOINTS = 5
_OTHER = "_OTHER"
#: Cursor id -> creating span, for the getMore links (bounded; oldest entries leave first).
_CURSOR_LINKS_MAX = 4096

#: MongoDB command logging and monitoring specification, "Security" (design MG-D4): no failure text.
_SENSITIVE = frozenset({"authenticate", "saslstart", "saslcontinue", "getnonce", "createuser", "updateuser",
                        "copydbgetnonce", "copydbsaslstart", "copydb"})
#: Commands a new connection sends (handshake, authentication): never the operation's command.
_HANDSHAKE = frozenset({"hello", "ismaster", "saslstart", "saslcontinue", "authenticate", "getnonce"})
#: Internal cleanup: no span, and their events touch no span (MG-D2).
_CLEANUP = frozenset({"killcursors", "endsessions"})
#: Commands whose first value names the collection (any other command: no ``db.collection.name``).
_COLLECTION_COMMANDS = frozenset({
    "find", "insert", "update", "delete", "findandmodify", "aggregate", "count", "distinct", "createindexes",
    "dropindexes", "listindexes", "create", "drop", "collmod", "validate", "createsearchindexes",
    "dropsearchindex", "updatesearchindex", "mapreduce",
})
#: pymongo's ``operation`` label -> the command name, used only when no command was sent (MG-D2).
_LABEL_NAMES = {"rename": "renameCollection", "dropSearchIndexes": "dropSearchIndex",
                "listSearchIndexes": "aggregate"}
#: The six request types of .NET's native rule (MG-D2 "one request type") -> db.operation.name.
_TYPE_NAMES = {"InsertOne": "insert", "UpdateOne": "update", "UpdateMany": "update", "ReplaceOne": "update",
               "DeleteOne": "delete", "DeleteMany": "delete"}

#: The operation the current call belongs to (MG-D2 private key): inner-span suppression and listener target.
_ACTIVE: contextvars.ContextVar = contextvars.ContextVar("staffops_otel_helper_mongo_operation", default=None)
#: Set by the public insert_many wrappers for the bulk patch point (owner Q20).
_INSERT_MANY: contextvars.ContextVar = contextvars.ContextVar("staffops_otel_helper_mongo_insert_many",
                                                              default=False)
#: The command a ``_finish_transaction_with_retry`` call sends (``commitTransaction`` / ``abortTransaction``):
#: pymongo 4.13 and 4.14 passed the label ``_Op.ABORT`` for both (``client_session.py:858``); kept from 4.17 on,
#: so the name never depends on the label (MT5 review 2026-12-10).
_FINISH: contextvars.ContextVar = contextvars.ContextVar("staffops_otel_helper_mongo_finish", default=None)

_lock = threading.Lock()
_settings: list = [None]  # the active _Settings; None: not instrumented (patches inert)
_patched: dict = {}  # (class, attribute) -> original
_listener: list = [None]  # the registered CommandListener (pymongo cannot unregister one)
_cursor_links: collections.OrderedDict = collections.OrderedDict()
_cursor_lock = threading.Lock()


# ── pure helpers ──────────────────────────────────────────────────────────

def _positive_code(value: Any) -> str | None:
    """A server code: a positive int (not a bool) as a decimal string; ``0`` is not a server code (MG4)."""
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return str(value)
    return None


def _get(document: Any, key: str) -> Any:
    """``document[key]`` for a mapping (dict, SON, RawBSONDocument), else None; never raises."""
    try:
        return document.get(key) if isinstance(document, Mapping) else None
    except Exception:  # noqa: BLE001 - an undecodable raw document
        return None


def _label_text(label: Any) -> str | None:
    """pymongo's ``operation`` argument (an ``_Op`` str enum or a str) as plain text."""
    value = getattr(label, "value", label)
    return value if isinstance(value, str) and value else None


def address_from_seeds(seeds: Any) -> tuple[str | None, int | None]:
    """``server.address`` / ``server.port`` from a client's seed list, as Go's ``configuredAddress`` (MG-D2).

    One endpoint: its host, and the port only when it is not 27017 (a socket has none). Several: the
    endpoints sorted and comma-joined, at most five, with their ports when one of them is not 27017
    (IPv6 in brackets), and no ``server.port``. Hosts are as pymongo parsed them (lower case).
    """
    endpoints = []
    for item in seeds or ():
        try:
            host, port = item[0], item[1]
        except Exception:  # noqa: BLE001 - not a (host, port) pair
            continue
        if not isinstance(host, str) or not host:
            continue
        port = port if isinstance(port, int) and not isinstance(port, bool) else None
        endpoints.append((host, port, host.endswith(".sock") or port is None))
    if not endpoints:
        return None, None
    if len(endpoints) == 1:
        host, port, socket = endpoints[0]
        return (host, None) if socket or port == _DEFAULT_PORT else (host, port)
    with_ports = any(not socket and port != _DEFAULT_PORT for _, port, socket in endpoints)
    names = []
    for host, port, socket in endpoints:
        if not with_ports or socket:
            names.append(host)
        else:
            names.append(f"[{host}]:{port}" if ":" in host else f"{host}:{port}")
    return ",".join(sorted(set(names))[:_MAX_ENDPOINTS]), None


def configured_address(client: Any) -> tuple[str | None, int | None]:
    """The configured address of a pymongo client (MG-D2; the Q2 spike of MT5, 2026-12-10).

    ``mongodb+srv://<host>`` for an SRV string (``_resolve_srv_info["is_srv"]`` and ``["fqdn"]``), else
    the seeds pymongo parsed from the host argument (``_seeds``, a set of ``(host, port)``): both set
    in ``MongoClient.__init__`` / ``AsyncMongoClient.__init__`` from 4.13 to 4.20, before any DNS lookup.
    """
    info = getattr(client, "_resolve_srv_info", None)
    if isinstance(info, Mapping) and info.get("is_srv"):
        fqdn = info.get("fqdn")
        if isinstance(fqdn, str) and fqdn:
            return f"mongodb+srv://{fqdn}", None
    seeds = info.get("seeds") if isinstance(info, Mapping) else None
    return address_from_seeds(seeds if seeds is not None else getattr(client, "_seeds", None))


def request_type(op_type: Any, document: Any, kinds: tuple = (0, 1, 2)) -> str | None:
    """The model type of one queued ``_Bulk`` request (MG-D2): ``multi`` / ``limit`` and the update document.

    pymongo validates when the request is queued that an update's first key starts with ``$`` (or is a
    pipeline) and a replacement's does not (``validate_ok_for_update`` / ``validate_ok_for_replace``).
    """
    insert, update, delete = kinds
    if op_type == insert:
        return "InsertOne"
    if op_type == update:
        u = _get(document, "u")
        if isinstance(u, list):
            modifier = True
        else:
            try:
                first = next(iter(u), "") if isinstance(u, Mapping) else ""
            except Exception:  # noqa: BLE001
                first = ""
            modifier = isinstance(first, str) and first.startswith("$")
        if not modifier:
            return "ReplaceOne"
        return "UpdateMany" if _get(document, "multi") else "UpdateOne"
    if op_type == delete:
        return "DeleteMany" if _get(document, "limit") == 0 else "DeleteOne"
    return None


def bulk_operation_name(ops: Any, kinds: tuple = (0, 1, 2)) -> str:
    """``db.operation.name`` of a collection bulk: one request type -> its command, else ``bulkWrite``."""
    types = set()
    for item in ops or ():
        try:
            types.add(request_type(item[0], item[1], kinds))
        except Exception:  # noqa: BLE001
            types.add(None)
    if len(types) == 1:
        (only,) = types
        if only in _TYPE_NAMES:
            return _TYPE_NAMES[only]
    return "bulkWrite"


def collection_of(command_name: str, command: Any) -> str | None:
    """``db.collection.name`` from a command document: the first value of a collection command, getMore's
    ``collection``; none for any other command (``createUser``'s value is a user name)."""
    lower = command_name.lower()
    if lower == "getmore":
        value = _get(command, "collection")
    elif lower in _COLLECTION_COMMANDS:
        value = _get(command, command_name)
    else:
        return None
    return value if isinstance(value, str) and value else None


def _type_from_name(name: Any, errors: Any) -> str:
    """The D15 name of a pymongo exception class named in a failed event's ``errtype``, else ``_OTHER``."""
    cls = getattr(errors, name, None) if isinstance(name, str) and name else None
    return _qualified(cls) if isinstance(cls, type) and issubclass(cls, BaseException) else _OTHER


def _first_code(entries: Any, order: str) -> str | None:
    """The code of the entry with the lowest request index (list or index-keyed mapping)."""
    if isinstance(entries, Mapping):
        try:
            entries = [entries[k] for k in sorted(entries)]
        except Exception:  # noqa: BLE001
            entries = list(entries.values())
    elif isinstance(entries, (list, tuple)):
        try:
            entries = sorted(entries, key=lambda e: _get(e, order) if isinstance(_get(e, order), int) else 0)
        except Exception:  # noqa: BLE001
            entries = list(entries)
    else:
        return None
    for entry in entries:
        code = _positive_code(_get(entry, "code"))
        if code is not None:
            return code
        break  # the lowest index has no server code: the next rule, never a later request
    return None


def failure_info(exc: BaseException, errors: Any) -> tuple[str | None, str]:
    """``(db.response.status_code, error.type)`` of a raised pymongo error (design MG-D5, Python).

    ``BulkWriteError`` (whose own code is the generic 65): the write error with the lowest index, then
    the first write-concern error. ``ClientBulkWriteException`` (also 65): the same, then ``error``, an
    exception (its code, else its D15 name) or a reply document (its code). ``OperationFailure``: its
    ``code``. No server code: the D15 name of the raised exception (``module.qualname``).
    """
    bulk_error = getattr(errors, "BulkWriteError", None)
    client_bulk = getattr(errors, "ClientBulkWriteException", None)
    failure = getattr(errors, "OperationFailure", None)
    details = getattr(exc, "details", None) if isinstance(exc, BaseException) else None
    if (isinstance(bulk_error, type) and isinstance(exc, bulk_error)) or \
            (isinstance(client_bulk, type) and isinstance(exc, client_bulk)):
        order = "idx" if isinstance(client_bulk, type) and isinstance(exc, client_bulk) else "index"
        code = _first_code(_get(details, "writeErrors"), order) or _first_code(_get(details, "writeConcernErrors"), "")
        if code is not None:
            return code, code
        if order == "idx":
            inner = _get(details, "error")
            if isinstance(inner, BaseException):
                code = _positive_code(getattr(inner, "code", None)) if isinstance(failure, type) and \
                    isinstance(inner, failure) else None
                return (code, code) if code is not None else (None, error_type(inner))
            code = _positive_code(_get(inner, "code"))
            if code is not None:
                return code, code
        return None, error_type(exc)
    if isinstance(failure, type) and isinstance(exc, failure):
        code = _positive_code(getattr(exc, "code", None))
    else:  # NotPrimaryError (an AutoReconnect) keeps the server reply in details: its code, as Go's mongo.ErrorCodes
        code = _positive_code(_get(details, "code"))
    if code is not None:
        return code, code
    return None, error_type(exc)


def _peer(connection_id: Any) -> dict:
    """``network.peer.address`` / ``network.peer.port`` from an event's ``connection_id`` (host, port)."""
    try:
        host, port = connection_id[0], connection_id[1]
    except Exception:  # noqa: BLE001
        return {}
    if not isinstance(host, str) or not host:
        return {}
    out: dict = {"network.peer.address": host}
    if isinstance(port, int) and not isinstance(port, bool):
        out["network.peer.port"] = port
    return out


def _link_key(connection_id: Any, cursor_id: int) -> tuple:
    try:
        return (tuple(connection_id), cursor_id)
    except Exception:  # noqa: BLE001
        return (None, cursor_id)


def _remember_cursor(key: tuple, context: Any) -> None:
    with _cursor_lock:
        _cursor_links[key] = context
        _cursor_links.move_to_end(key)
        while len(_cursor_links) > _CURSOR_LINKS_MAX:
            _cursor_links.popitem(last=False)


def _cursor_context(key: tuple, forget: bool = False) -> Any:
    with _cursor_lock:
        return _cursor_links.pop(key, None) if forget else _cursor_links.get(key)


# ── settings and state ────────────────────────────────────────────────────

class _Settings:
    """What :func:`instrument_mongo` configured; providers resolved per call (a later setup is followed)."""

    def __init__(self, metric_target: bool, tracer_provider: Any, meter_provider: Any, errors: Any,
                 kinds: tuple) -> None:
        self.metric_target = metric_target
        self.legacy = legacy_db_keys_enabled()
        self.errors = errors
        self.kinds = kinds
        self.swallowed = tuple(t for t in (getattr(errors, "OperationFailure", None),
                                           getattr(errors, "ConnectionFailure", None)) if isinstance(t, type))
        self._tracer_provider = tracer_provider
        self._meter_provider = meter_provider
        self._tracer: tuple = (None, None)
        self._histogram: tuple = (None, None)

    def tracer(self) -> Any:
        provider = self._tracer_provider if self._tracer_provider is not None else trace.get_tracer_provider()
        owner, tracer = self._tracer
        if owner is not provider:
            tracer = provider.get_tracer(SCOPE, _scope.version() or None, schema_url=_scope.SCHEMA_URL)
            self._tracer = (provider, tracer)
        return tracer

    def histogram(self) -> Any:
        provider = self._meter_provider if self._meter_provider is not None else metrics.get_meter_provider()
        owner, histogram = self._histogram
        if owner is not provider:
            histogram = provider.get_meter(SCOPE, _scope.version() or None, _scope.SCHEMA_URL).create_histogram(
                METRIC_NAME, unit="s", description="Duration of database client operations.",
                explicit_bucket_boundaries_advisory=list(BUCKETS))
            self._histogram = (provider, histogram)
        return histogram


class _Operation:
    """One operation span and what the listener learned about it."""

    __slots__ = ("settings", "span", "start_ns", "label", "op_name", "namespace", "collection", "batch",
                 "address", "port", "sensitive", "fixed", "bulk", "named", "pending", "txn", "cursor_id",
                 "peer", "done")

    def __init__(self, settings: _Settings, client: Any, label: str | None) -> None:
        self.settings = settings
        self.label = label
        self.op_name = _LABEL_NAMES.get(label, label) if label else None
        self.namespace = self.collection = None
        self.batch = 0
        self.address, self.port = configured_address(client)
        self.sensitive = (self.op_name or "").lower() in _SENSITIVE
        self.fixed = self.bulk = self.named = False
        self.pending = None  # (command name, txnNumber, event attributes, time) of a failed command
        self.txn = None  # txnNumber of the last command started
        self.cursor_id = None
        self.peer: dict = {}
        self.span = None
        self.start_ns = 0
        self.done = False  # ended: a context copied from the call (a task it created) must not see it as active

    def name(self) -> str:
        """semconv v1.45 span name: {op} {collection} -> {op} {namespace} -> {op} {server.address[:port]} -> {op}."""
        if not self.op_name:
            return _SYSTEM
        target = self.collection or self.namespace
        if not target and self.address:
            target = f"{self.address}:{self.port}" if self.port else self.address
        return f"{self.op_name} {target}" if target else self.op_name

    def server_attributes(self) -> dict:
        out: dict = {}
        if self.address:
            out["server.address"] = self.address
            if self.port:
                out["server.port"] = self.port
        return out

    def target_attributes(self) -> dict:
        out: dict = {}
        if self.namespace:
            out["db.namespace"] = self.namespace
        if self.collection:
            out["db.collection.name"] = self.collection
        if self.op_name:
            out["db.operation.name"] = self.op_name
        return out

    def span_attributes(self) -> dict:
        out: dict = {"db.system.name": _SYSTEM}
        if self.settings.legacy:
            out["db.system"] = _SYSTEM
        out.update(self.target_attributes())
        if self.batch >= 2:
            out["db.operation.batch.size"] = self.batch
        out.update(self.server_attributes())
        return out

    def metric_attributes(self, failure: dict | None) -> dict:
        """MG6: never network.peer.*, cursor ids or the legacy key; namespace and collection with the target on."""
        out: dict = {"db.system.name": _SYSTEM}
        if self.settings.metric_target:
            if self.namespace:
                out["db.namespace"] = self.namespace
            if self.collection:
                out["db.collection.name"] = self.collection
        if self.op_name:
            out["db.operation.name"] = self.op_name
        out.update(self.server_attributes())
        out.update(failure or {})
        return out

    # listener side (MG-D2): only this operation's span is written
    def started(self, name: str, lower: str, database: Any, command: Any, connection_id: Any) -> None:
        txn = _get(command, "txnNumber")
        pending, self.pending = self.pending, None
        if pending is not None and pending[0] == name and self._is_retry(pending[1], txn, command):
            self.span.add_event(ATTEMPT_EVENT, pending[2], timestamp=pending[3])
        self.txn = txn
        self.peer = _peer(connection_id)
        if self.peer:
            self.span.set_attributes(self.peer)
        if not self.named:
            self.named = True
            if not self.fixed:
                self.op_name = name
                self.namespace = database if isinstance(database, str) and database else None
                self.collection = collection_of(name, command)
                self.sensitive = lower in _SENSITIVE or (
                    lower in ("hello", "ismaster") and _get(command, "speculativeAuthenticate") is not None)
                self.span.update_name(self.name())
                self.span.set_attributes(self.target_attributes())
        if lower == "getmore":
            cursor_id = _get(command, "getMore")
            if isinstance(cursor_id, int) and not isinstance(cursor_id, bool) and cursor_id:
                self.cursor_id = cursor_id
                self.span.set_attribute("db.mongodb.cursor_id", cursor_id)
                context = _cursor_context(_link_key(connection_id, cursor_id))
                if context is not None:
                    self.span.add_link(context)

    def _is_retry(self, failed_txn: Any, txn: Any, command: Any) -> bool:
        """The same command after a failed one: a retry; in a bulk only with the same txnNumber, outside a
        transaction (two absent numbers are not equal; inside one every command shares it, MG-D2)."""
        if not self.bulk:
            return True
        return txn is not None and failed_txn is not None and txn == failed_txn and \
            _get(command, "autocommit") is None

    def succeeded(self, lower: str, reply: Any, connection_id: Any) -> None:
        cursor = _get(reply, "cursor")
        cursor_id = _get(cursor, "id")
        if not isinstance(cursor_id, int) or isinstance(cursor_id, bool):
            return
        if lower == "getmore":
            if cursor_id == 0 and self.cursor_id:
                _cursor_context(_link_key(connection_id, self.cursor_id), forget=True)
            return
        if cursor_id and self.cursor_id is None:
            self.cursor_id = cursor_id
            self.span.set_attribute("db.mongodb.cursor_id", cursor_id)
            context = self.span.get_span_context()
            if context.is_valid:
                _remember_cursor(_link_key(connection_id, cursor_id), context)

    def failed(self, name: str, failure: Any, connection_id: Any) -> None:
        code = _positive_code(_get(failure, "code"))
        attributes: dict = {"error.type": code or _type_from_name(_get(failure, "errtype"), self.settings.errors)}
        if code is not None:
            attributes["db.response.status_code"] = code
        attributes.update(_peer(connection_id))
        self.pending = (name, self.txn, attributes, time.time_ns())


# ── the command listener ──────────────────────────────────────────────────

def _active() -> _Operation | None:
    """The operation the current call belongs to; an ended one (a copied context, MT5 review 2026-12-10) is none."""
    operation = _ACTIVE.get()
    return None if operation is None or operation.done else operation


def _relevant(event: Any) -> tuple[_Operation, str, str] | None:
    """The active operation and the command name, or None: no helper operation, or a command it ignores."""
    operation = _active()
    if operation is None or _settings[0] is None:
        return None
    name = getattr(event, "command_name", None)
    if not isinstance(name, str) or not name:
        return None
    lower = name.lower()
    if (lower in _HANDSHAKE or lower in _CLEANUP) and name != operation.label:
        return None
    return operation, name, lower


def _on_started(event: Any) -> None:
    try:
        found = _relevant(event)
        if found is not None:
            operation, name, lower = found
            operation.started(name, lower, event.database_name, event.command, event.connection_id)
    except Exception as e:  # noqa: BLE001 - never into the driver
        warn_contained(_log, "mongo:started", e, "[OtelHelper] MongoDB command event not recorded (%s).",
                       type(e).__name__)


def _on_succeeded(event: Any) -> None:
    try:
        found = _relevant(event)
        if found is not None:
            operation, _, lower = found
            operation.succeeded(lower, event.reply, event.connection_id)
    except Exception as e:  # noqa: BLE001
        warn_contained(_log, "mongo:succeeded", e, "[OtelHelper] MongoDB command event not recorded (%s).",
                       type(e).__name__)


def _on_failed(event: Any) -> None:
    try:
        found = _relevant(event)
        if found is not None:
            operation, name, _ = found
            operation.failed(name, event.failure, event.connection_id)
    except Exception as e:  # noqa: BLE001
        warn_contained(_log, "mongo:failed", e, "[OtelHelper] MongoDB command event not recorded (%s).",
                       type(e).__name__)


def _make_listener(monitoring: Any) -> Any:
    class _HelperCommandListener(monitoring.CommandListener):
        """Writes command facts onto the helper's operation span only (MG-D2 private key)."""

        def started(self, event: Any) -> None:
            _on_started(event)

        def succeeded(self, event: Any) -> None:
            _on_succeeded(event)

        def failed(self, event: Any) -> None:
            _on_failed(event)

    return _HelperCommandListener()


def _check_listener(client: Any) -> None:
    """A client created before :func:`instrument_mongo` has no listener (pymongo copies the registered
    listeners at construction): one diagnostics line per process (spec M9)."""
    listener = _listener[0]
    if listener is None:
        return
    state = client.__dict__ if hasattr(client, "__dict__") else {}
    if state.get("_staffops_mongo_listener") is not None:
        return
    try:
        listeners = client._event_listeners.event_listeners  # a method in pymongo 4.13-4.20 (monitoring.py)
        present = listener in (listeners() if callable(listeners) else listeners)
    except Exception:  # noqa: BLE001 - an unknown client layout: not reported
        present = True
    state["_staffops_mongo_listener"] = present
    if not present:
        warn_once_per_process(
            _log, "mongo:no-listener",
            "[OtelHelper] a MongoDB client created before instrument_mongo() is used: its spans have no "
            "namespace, collection, network.peer.*, cursor id or attempt events; create clients after "
            "instrument_mongo().")


# ── spans ─────────────────────────────────────────────────────────────────

def _start(client: Any, label: Any, bulk: dict | None = None) -> _Operation | None:
    """A new operation span, or None (not instrumented, inside another helper operation, a helper failure)."""
    settings = _settings[0]
    if settings is None or _active() is not None:
        return None
    try:
        _check_listener(client)
        finish = _FINISH.get() if bulk is None else None
        operation = _Operation(settings, client, finish if isinstance(finish, str) and finish else _label_text(label))
        if bulk is not None:
            operation.op_name, operation.namespace, operation.collection = bulk["name"], bulk["db"], bulk["coll"]
            operation.batch = bulk["batch"]
            operation.fixed = operation.bulk = True
            operation.sensitive = False
        operation.start_ns = time.time_ns()
        operation.span = settings.tracer().start_span(
            operation.name(), kind=SpanKind.CLIENT, attributes=operation.span_attributes(),
            start_time=operation.start_ns)
        return operation
    except Exception as e:  # noqa: BLE001 - the call runs untraced
        warn_contained(_log, "mongo:start", e, "[OtelHelper] A MongoDB call is not traced (%s).", type(e).__name__)
        return None


def _current(operation: _Operation) -> Any:
    return trace.use_span(operation.span, end_on_exit=False, record_exception=False,
                          set_status_on_exception=False)


_FULL_ERROR = ", full error: "
_BULK_TEXT = "batch op errors occurred"


def _server_text(entries: Any, order: str) -> str | None:
    """The ``errmsg`` of the entry with the lowest request index (list or index-keyed mapping)."""
    if isinstance(entries, Mapping):
        try:
            entries = [entries[k] for k in sorted(entries)]
        except Exception:  # noqa: BLE001
            entries = list(entries.values())
    elif isinstance(entries, (list, tuple)):
        try:
            entries = sorted(entries, key=lambda e: _get(e, order) if isinstance(_get(e, order), int) else 0)
        except Exception:  # noqa: BLE001
            entries = list(entries)
    else:
        return None
    for entry in entries:
        text = _get(entry, "errmsg")
        return text if isinstance(text, str) else None
    return None


def record_message(exc: BaseException, errors: Any, depth: int = 0) -> str:
    """The record text of a pymongo error: server messages only, never a document (MT5 review 2026-12-10).

    ``str()`` of an ``OperationFailure`` appends ``, full error: {details}``, and the details of a bulk error
    hold each failed request (``op``: the inserted document, the update) and ``errInfo``. So: a reply's
    ``errmsg``; for a bulk error ``batch op errors occurred: `` and the ``errmsg`` of the lowest-index write
    error, else of the first write-concern error, else the client bulk's ``error``; otherwise the text before
    ``, full error:``. Go's ``BulkWriteException.Error()`` also lists server messages only.
    """
    details = getattr(exc, "details", None)
    bulk_types = tuple(t for t in (getattr(errors, "BulkWriteError", None),
                                   getattr(errors, "ClientBulkWriteException", None)) if isinstance(t, type))
    if bulk_types and isinstance(exc, bulk_types):
        client = getattr(errors, "ClientBulkWriteException", None)
        order = "idx" if isinstance(client, type) and isinstance(exc, client) else "index"
        text = _server_text(_get(details, "writeErrors"), order) or _server_text(_get(details, "writeConcernErrors"), "")
        if text is None and order == "idx":
            inner = _get(details, "error")
            if isinstance(inner, BaseException) and depth < 4:
                text = record_message(inner, errors, depth + 1)
            elif isinstance(_get(inner, "errmsg"), str):
                text = _get(inner, "errmsg")
        return f"{_BULK_TEXT}: {text}" if text else _BULK_TEXT
    text = _get(details, "errmsg")
    if isinstance(text, str) and text:
        return text
    try:
        text = str(exc)
    except Exception:  # noqa: BLE001 - a raising __str__
        return f"[unprintable {type(exc).__name__}]"
    return text.split(_FULL_ERROR, 1)[0]


def _without_source(stack: str) -> str:
    """A formatted stack without its source lines (indented four spaces) and carets: a sensitive command's
    arguments can be written inline in the calling line (MT5 review 2026-12-10)."""
    return "\n".join(line for line in stack.splitlines() if not line.startswith("    "))


def _emit_record(operation: _Operation, exc: BaseException, failure: dict) -> None:
    """One ERROR record in the span's context (ADR-014, MG5); a sensitive command records no text (MG3)."""
    type_value = error_type(exc)
    if operation.sensitive:
        message = ""
        attributes = {"exception.type": type_value, "exception.message": "",
                      "exception.stacktrace": _without_source(db_stacktrace(exc, text=False))}
    else:
        message = record_message(exc, operation.settings.errors)
        attributes = {"exception.type": type_value, "exception.message": message,
                      "exception.stacktrace": db_stacktrace(exc, clean=lambda _text: message)}
    attributes["db.system.name"] = _SYSTEM
    attributes.update(failure)
    emit_exception_record(operation.span, message, attributes, logger=_record_log)


def _end(operation: _Operation, token: Any, exc: BaseException | None) -> None:
    """End the span with the outcome of ``exc`` (MG-D5), write the record and the point (MG-D6). Never raises."""
    operation.done = True
    try:
        _ACTIVE.reset(token)
    except Exception:  # noqa: BLE001 - a token of another context: the variable is left as it is
        pass
    try:
        end_ns = time.time_ns()
        failure = None
        settings = operation.settings
        swallowed = operation.op_name == "abortTransaction" and isinstance(exc, settings.swallowed)
        if exc is not None and not swallowed and not is_cancellation(exc):
            code, type_value = failure_info(exc, settings.errors)
            failure = {"error.type": type_value}
            if code is not None:
                failure["db.response.status_code"] = code
            operation.span.set_attributes(failure)
            operation.span.set_status(Status(StatusCode.ERROR))
            operation.span.add_event("exception", {"exception.type": error_type(exc)}, timestamp=end_ns)
            _emit_record(operation, exc, failure)
        operation.span.end(end_time=end_ns)
        with _current(operation):
            settings.histogram().record(max(0, end_ns - operation.start_ns) / 1e9,
                                        operation.metric_attributes(failure))
    except Exception as e:  # noqa: BLE001
        warn_contained(_log, "mongo:end", e, "[OtelHelper] A MongoDB span or point was not completed (%s).",
                       type(e).__name__)


def _run(operation: _Operation, call: Any) -> Any:
    token = _ACTIVE.set(operation)
    try:
        with _current(operation):
            result = call()
    except BaseException as exc:
        _end(operation, token, exc)
        raise
    _end(operation, token, None)
    return result


async def _run_async(operation: _Operation, call: Any) -> Any:
    token = _ACTIVE.set(operation)
    try:
        with _current(operation):
            result = await call()
    except BaseException as exc:
        _end(operation, token, exc)
        raise
    _end(operation, token, None)
    return result


# ── patch point 1: _retry_internal ────────────────────────────────────────

_OPERATION_INDEX = 3  # (func, session, bulk, operation, ...) after self: checked at patch time


def _label(args: tuple, kwargs: dict) -> Any:
    if "operation" in kwargs:
        return kwargs["operation"]
    return args[_OPERATION_INDEX] if len(args) > _OPERATION_INDEX else None


def _wrap_retry(original: Any) -> Any:
    @functools.wraps(original)
    def _retry_internal(self: Any, *args: Any, **kwargs: Any) -> Any:
        operation = _start(self, _label(args, kwargs))
        if operation is None:
            return original(self, *args, **kwargs)
        return _run(operation, lambda: original(self, *args, **kwargs))
    return _retry_internal


def _wrap_retry_async(original: Any) -> Any:
    @functools.wraps(original)
    async def _retry_internal(self: Any, *args: Any, **kwargs: Any) -> Any:
        operation = _start(self, _label(args, kwargs))
        if operation is None:
            return await original(self, *args, **kwargs)
        return await _run_async(operation, lambda: original(self, *args, **kwargs))
    return _retry_internal


# ── patch point 2: the bulk paths ─────────────────────────────────────────

def _collection_bulk(bulk: Any) -> tuple[Any, dict] | None:
    """(client, span facts) of a collection bulk, or None for an empty or executed one (refused before any
    command by the driver: no span, MG-D2)."""
    ops = getattr(bulk, "ops", None)
    if not ops or getattr(bulk, "executed", False):
        return None
    collection = bulk.collection
    settings = _settings[0]
    kinds = settings.kinds if settings is not None else (0, 1, 2)
    batch = len(ops) if len(ops) >= 2 and not _INSERT_MANY.get() else 0
    return collection.database.client, {"name": bulk_operation_name(ops, kinds), "db": collection.database.name,
                                        "coll": collection.name, "batch": batch}


def _client_bulk(bulk: Any) -> tuple[Any, dict] | None:
    """(client, span facts) of a client bulk: ``bulkWrite admin``, no collection (MG-D2), or None."""
    ops = getattr(bulk, "ops", None)
    if not ops or getattr(bulk, "executed", False):
        return None
    return bulk.client, {"name": "bulkWrite", "db": "admin", "coll": None, "batch": len(ops) if len(ops) >= 2 else 0}


def _bulk_operation(bulk: Any, facts: Any) -> _Operation | None:
    if _settings[0] is None or _active() is not None:
        return None
    try:
        found = facts(bulk)
    except Exception as e:  # noqa: BLE001
        warn_contained(_log, "mongo:bulk", e, "[OtelHelper] A MongoDB bulk write is not traced (%s).",
                       type(e).__name__)
        return None
    if found is None:
        return None
    client, spec = found
    return _start(client, spec["name"], bulk=spec)


def _wrap_bulk(original: Any, facts: Any) -> Any:
    @functools.wraps(original)
    def execute(self: Any, *args: Any, **kwargs: Any) -> Any:
        operation = _bulk_operation(self, facts)
        if operation is None:
            return original(self, *args, **kwargs)
        return _run(operation, lambda: original(self, *args, **kwargs))
    return execute


def _wrap_bulk_async(original: Any, facts: Any) -> Any:
    @functools.wraps(original)
    async def execute(self: Any, *args: Any, **kwargs: Any) -> Any:
        operation = _bulk_operation(self, facts)
        if operation is None:
            return await original(self, *args, **kwargs)
        return await _run_async(operation, lambda: original(self, *args, **kwargs))
    return execute


def _wrap_insert_many(original: Any) -> Any:
    @functools.wraps(original)
    def insert_many(self: Any, *args: Any, **kwargs: Any) -> Any:
        token = _INSERT_MANY.set(True)
        try:
            return original(self, *args, **kwargs)
        finally:
            _INSERT_MANY.reset(token)
    return insert_many


def _wrap_insert_many_async(original: Any) -> Any:
    @functools.wraps(original)
    async def insert_many(self: Any, *args: Any, **kwargs: Any) -> Any:
        token = _INSERT_MANY.set(True)
        try:
            return await original(self, *args, **kwargs)
        finally:
            _INSERT_MANY.reset(token)
    return insert_many


def _wrap_finish(original: Any) -> Any:
    @functools.wraps(original)
    def _finish_transaction_with_retry(self: Any, *args: Any, **kwargs: Any) -> Any:
        token = _FINISH.set(kwargs.get("command_name", args[0] if args else None))
        try:
            return original(self, *args, **kwargs)
        finally:
            _FINISH.reset(token)
    return _finish_transaction_with_retry


def _wrap_finish_async(original: Any) -> Any:
    @functools.wraps(original)
    async def _finish_transaction_with_retry(self: Any, *args: Any, **kwargs: Any) -> Any:
        token = _FINISH.set(kwargs.get("command_name", args[0] if args else None))
        try:
            return await original(self, *args, **kwargs)
        finally:
            _FINISH.reset(token)
    return _finish_transaction_with_retry


#: (module, class, attribute, asynchronous, wrapper factory)
_TARGETS = (
    ("pymongo.synchronous.mongo_client", "MongoClient", "_retry_internal", False, _wrap_retry),
    ("pymongo.asynchronous.mongo_client", "AsyncMongoClient", "_retry_internal", True, _wrap_retry_async),
    ("pymongo.synchronous.bulk", "_Bulk", "execute", False, lambda o: _wrap_bulk(o, _collection_bulk)),
    ("pymongo.asynchronous.bulk", "_AsyncBulk", "execute", True, lambda o: _wrap_bulk_async(o, _collection_bulk)),
    ("pymongo.synchronous.client_bulk", "_ClientBulk", "execute", False, lambda o: _wrap_bulk(o, _client_bulk)),
    ("pymongo.asynchronous.client_bulk", "_AsyncClientBulk", "execute", True,
     lambda o: _wrap_bulk_async(o, _client_bulk)),
    ("pymongo.synchronous.collection", "Collection", "insert_many", False, _wrap_insert_many),
    ("pymongo.asynchronous.collection", "AsyncCollection", "insert_many", True, _wrap_insert_many_async),
    ("pymongo.synchronous.client_session", "ClientSession", "_finish_transaction_with_retry", False, _wrap_finish),
    ("pymongo.asynchronous.client_session", "AsyncClientSession", "_finish_transaction_with_retry", True,
     _wrap_finish_async),
)


#: The leading parameters the wrappers read by position, checked at patch time.
_SIGNATURES = {"_retry_internal": ["self", "func", "session", "bulk", "operation"],
               "_finish_transaction_with_retry": ["self", "command_name"]}


def _resolve_targets() -> list:
    """Every patch target as (class, attribute, original, wrapper factory); raises LookupError naming the first
    that is missing or not of the expected shape (the version gate's "missing attribute", MG-D3)."""
    import importlib

    found = []
    for module_name, class_name, attribute, asynchronous, factory in _TARGETS:
        cls = getattr(importlib.import_module(module_name), class_name, None)
        original = cls.__dict__.get(attribute) if isinstance(cls, type) else None
        original = _patched.get((cls, attribute), original)
        if not callable(original) or inspect.iscoroutinefunction(original) is not asynchronous:
            raise LookupError(f"{class_name}.{attribute}")
        expected = _SIGNATURES.get(attribute)
        if expected is not None and list(inspect.signature(original).parameters)[:len(expected)] != expected:
            raise LookupError(f"{class_name}.{attribute} signature")
        found.append((cls, attribute, original, factory))
    return found


def _version(pymongo: Any) -> tuple | None:
    value = getattr(pymongo, "version_tuple", None)
    try:
        return int(value[0]), int(value[1])
    except Exception:  # noqa: BLE001
        return None


def instrument_mongo(*, metric_target: bool = True, tracer_provider: Any = None, meter_provider: Any = None) -> bool:
    """Trace pymongo (sync and asyncio) and record ``db.client.operation.duration`` (specs/mongodb-instrumentation).

    One CLIENT span per API call under the scope ``StaffOps.OtelHelper.Mongo``: retries, server selection
    and pool checkout inside it; a cursor batch the caller requests (``getMore``) is its own span, with the
    cursor id and a link to the span that created the cursor; ``killCursors`` and ``endSessions`` have no
    span. A failed call ends ERROR without a description, with ``db.response.status_code`` and
    ``error.type`` = the server code (else the exception's qualified class name); its text and stack go to
    one ERROR record in the span's context, on the ``staffops_otel_helper.failure.mongo`` logger, exported
    under the same scope. The caller's cancellation and a swallowed ``abortTransaction`` error are not
    failures. ``server.address`` (and ``server.port``) is the client's configured address.

    Call it before creating clients: pymongo copies command listeners into a client when it is built, so
    a client created earlier gets spans without namespace, collection, ``network.peer.*``, cursor id or
    attempt events (one diagnostics line). A second call replaces the options; it patches nothing twice.

    Args:
        metric_target: False drops ``db.namespace`` and ``db.collection.name`` from the metric (spans keep them).
        tracer_provider: the provider of the spans; default the global one, resolved at each call.
        meter_provider: the provider of the metric; default the global one, resolved at each call.

    Returns True when pymongo is patched. False, with one diagnostics line and nothing patched, when the
    installed pymongo is outside the tested minor versions (:data:`SUPPORTED`) or lacks a patch target.

    Raises:
        TypeError: ``metric_target`` is not a bool (contract R8: an invalid value in code fails fast).
        ImportError: pymongo is not installed (install the ``[mongo]`` extra).
    """
    if not isinstance(metric_target, bool):
        raise TypeError(f"instrument_mongo(metric_target=...) must be a bool, got {type(metric_target).__name__}")
    try:
        import pymongo
        from pymongo import errors, monitoring
    except ImportError as e:
        raise ImportError(_missing_hint(e, "mongo", "MongoDB", library="pymongo", module="pymongo")) from e
    version = _version(pymongo)
    if version is None or not SUPPORTED[0] <= version <= SUPPORTED[1]:
        warn_once_per_process(
            _log, "mongo:unsupported-version",
            "[OtelHelper] MongoDB is not instrumented: pymongo %s is outside the tested versions %d.%d to %d.%d.x; "
            "the application is not affected.", getattr(pymongo, "__version__", "?"), *SUPPORTED[0], *SUPPORTED[1])
        return False
    with _lock:
        try:
            targets = _resolve_targets()
        except (ImportError, LookupError, TypeError, ValueError) as e:
            warn_once_per_process(
                _log, "mongo:missing-target",
                "[OtelHelper] MongoDB is not instrumented: pymongo %s lacks %s; the application is not affected.",
                getattr(pymongo, "__version__", "?"), str(e) if isinstance(e, LookupError) else type(e).__name__)
            return False
        try:
            from pymongo.message import _DELETE, _INSERT, _UPDATE

            kinds = (_INSERT, _UPDATE, _DELETE)
        except ImportError:
            kinds = (0, 1, 2)
        _settings[0] = _Settings(metric_target, tracer_provider, meter_provider, errors, kinds)
        if _listener[0] is None:
            _listener[0] = _make_listener(monitoring)
            monitoring.register(_listener[0])
        for cls, attribute, original, factory in targets:
            if (cls, attribute) in _patched:
                continue
            wrapper = factory(original)
            wrapper._staffops_original = original  # type: ignore[attr-defined]
            setattr(cls, attribute, wrapper)
            _patched[(cls, attribute)] = original
    return True


def _uninstrument() -> None:
    """Restore pymongo and forget the options (tests). The listener stays registered, inert."""
    with _lock:
        for (cls, attribute), original in _patched.items():
            setattr(cls, attribute, original)
        _patched.clear()
        _settings[0] = None
    with _cursor_lock:
        _cursor_links.clear()
