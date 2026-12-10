'use strict';
// The patch points with driver-shaped fakes (specs/mongodb-instrumentation,
// task MT6; no server): one span per call, inner-span suppression in bulks,
// client bulks and commit / abort, attempt events, cursor ids and links,
// failures, records, cancellation, sensitive commands, the metric and its
// target option, the private context key, command monitoring. The real
// driver: server.test.cjs; the shared cases: parity/cases.json.
const test = require('node:test');
const assert = require('node:assert/strict');
const { context, trace, ROOT_CONTEXT, SpanStatusCode } = require('@opentelemetry/api');
const helper = require('@staffops/otel-helper');
const testing = require('@staffops/otel-helper/testing');
const { mongoInstrumentation } = require('@staffops/otel-helper-mongo');
const patches = require('../dist/internal/patches.js');
const events = require('../dist/internal/events.js');
const { activeOperation, newOperation } = require('../dist/internal/operation.js');
const state = require('../dist/internal/state.js');
const {
  MongoBulkWriteError, MongoClientBulkWriteError, MongoNetworkError, MongoServerError,
  captureRecords, fakeClient, fakeOperation, points, start, started, writeError,
} = require('./fixtures/fakes.cjs');

const instrumentation = mongoInstrumentation();
let rec;

test.beforeEach(() => {
  rec = start(instrumentation);
  state.clearCursorLinks();
});
test.afterEach(async () => {
  await helper.shutdown().catch(() => undefined);
  testing.reset();
});

/** Runs `fn` under an application span; returns that span. */
async function inApp(fn) {
  const parent = trace.getTracer('app').startSpan('parent', {}, ROOT_CONTEXT);
  try {
    await context.with(trace.setSpan(ROOT_CONTEXT, parent), fn);
  } finally {
    parent.end();
  }
  return parent;
}

const attrs = (span) => ({ ...span.attributes });

test('MG2: one CLIENT span per executeOperation call, configured address, peer and cursor from the command events', async () => {
  const client = fakeClient();
  const execute = patches.wrapExecuteOperation(async function original(c, op) {
    c.emit('commandStarted', started('find'));
    c.emit('commandSucceeded', { commandName: 'find', reply: { cursor: { id: 77, firstBatch: [] } }, address: 'db1.example.com:27018' });
    return { op: op.commandName };
  });
  let result;
  const parent = await inApp(async () => {
    result = await execute(client, fakeOperation('find'));
  });
  assert.deepEqual(result, { op: 'find' });
  assert.equal(client.monitorCommands, true, 'command monitoring turned on before the pools exist');
  assert.equal(rec.spans.length, 1);
  const [span] = rec.spans;
  assert.equal(span.name, 'find items');
  assert.equal(span.kind, 2);
  assert.equal(span.parentSpanContext.spanId, parent.spanContext().spanId);
  assert.deepEqual(attrs(span), {
    'db.system.name': 'mongodb', 'db.system': 'mongodb', 'db.namespace': 'shop', 'db.collection.name': 'items', 'db.operation.name': 'find',
    'server.address': 'db.example.com', 'network.peer.address': 'db1.example.com', 'network.peer.port': 27018, 'db.mongodb.cursor_id': 77,
  });
  assert.equal(span.status.code, SpanStatusCode.UNSET);
  assert.deepEqual(Object.keys(parent.attributes), [], 'the parent application span is untouched (MG-D2 private key)');
  const [point] = await points();
  assert.equal(point.value.count, 1);
  assert.deepEqual(point.attributes, { 'db.system.name': 'mongodb', 'db.namespace': 'shop', 'db.collection.name': 'items', 'db.operation.name': 'find', 'server.address': 'db.example.com' });
});

test('MG2: getMore spans are siblings with the cursor id and a link to the creating span; the last batch forgets it', async () => {
  const client = fakeClient();
  const execute = patches.wrapExecuteOperation(async function original(c, op) {
    c.emit('commandStarted', started(op.commandName));
    const id = op.commandName === 'find' ? { toString: () => '9007199254740993' } : 0;
    c.emit('commandSucceeded', { commandName: op.commandName, reply: { cursor: { id } } });
  });
  await inApp(async () => {
    await execute(client, fakeOperation('find'));
    await execute(client, fakeOperation('getMore', { cursorId: { toString: () => '9007199254740993' } }));
  });
  const [find, getMore] = rec.spans;
  assert.equal(getMore.name, 'getMore items');
  assert.equal(getMore.attributes['db.mongodb.cursor_id'], find.attributes['db.mongodb.cursor_id']);
  assert.equal(getMore.links.length, 1);
  assert.equal(getMore.links[0].context.spanId, find.spanContext().spanId);
  assert.equal(getMore.parentSpanContext.spanId, find.parentSpanContext.spanId);
  assert.equal(state.cursorCreator('9007199254740993'), undefined, 'cursor 0 in the getMore reply: the link entry is gone');
});

test('MG2 attempt events: a retried failure is one event with the code and the peer, no message; the span stays Unset', async () => {
  const client = fakeClient();
  const execute = patches.wrapExecuteOperation(async function original(c) {
    c.emit('commandStarted', started('find', {}, 'db1.example.com:27017'));
    c.emit('commandFailed', { commandName: 'find', failure: new MongoServerError('host unreachable with a value', 6), address: 'db1.example.com:27017' });
    c.emit('commandStarted', started('find', {}, 'db2.example.com:27017'));
    c.emit('commandSucceeded', { commandName: 'find', reply: { ok: 1 } });
  });
  const { records } = await captureRecords(() => inApp(() => execute(client, fakeOperation('find'))));
  const [span] = rec.spans;
  assert.equal(span.status.code, SpanStatusCode.UNSET);
  assert.equal(span.attributes['error.type'], undefined);
  assert.equal(span.attributes['network.peer.address'], 'db2.example.com', 'the last attempt');
  assert.deepEqual(span.events.map((e) => e.name), ['otelhelper.db.attempt_failed']);
  assert.deepEqual({ ...span.events[0].attributes }, { 'error.type': '6', 'db.response.status_code': '6', 'network.peer.address': 'db1.example.com', 'network.peer.port': 27017 });
  assert.deepEqual(records, []);
});

test('MG4 / MG5: a server error is ERROR without description, code twice, type-only event, one record in the span context', async () => {
  const client = fakeClient();
  const execute = patches.wrapExecuteOperation(async function original() {
    throw new MongoServerError('Failing command via failCommand failpoint', 2, { errInfo: { doc: 'document-value' } });
  });
  const { records, error } = await captureRecords(() => inApp(() => execute(client, fakeOperation('find'))));
  assert.equal(error.code, 2, 'the caller gets the driver error unchanged');
  const [span] = rec.spans;
  assert.equal(span.status.code, SpanStatusCode.ERROR);
  assert.equal(span.status.message, undefined);
  assert.equal(span.attributes['db.response.status_code'], '2');
  assert.equal(span.attributes['error.type'], '2');
  assert.deepEqual(span.events.map((e) => [e.name, { ...e.attributes }]), [['exception', { 'exception.type': 'MongoServerError' }]]);
  assert.equal(records.length, 1);
  const [record] = records;
  assert.equal(record.logger, 'StaffOps.OtelHelper.Mongo');
  assert.equal(record.msg, 'Failing command via failCommand failpoint');
  assert.equal(record['exception.type'], 'MongoServerError');
  assert.equal(record['db.system.name'], 'mongodb');
  assert.equal(record['error.type'], '2');
  assert.equal(record['db.response.status_code'], '2');
  assert.equal(record.span_id, span.spanContext().spanId);
  assert.match(record['exception.stacktrace'], /^MongoServerError: Failing command via failCommand failpoint\n\s+at /);
  assert.ok(!JSON.stringify(record).includes('document-value'), 'no errInfo');
  const [point] = await points();
  assert.equal(point.attributes['error.type'], '2');
  assert.equal(point.attributes['db.response.status_code'], '2');
});

test('MG4: a client-side error carries its type and no code; the caller\'s cancellation is Unset without a record', async () => {
  const client = fakeClient();
  const network = patches.wrapExecuteOperation(async () => {
    throw new MongoNetworkError('connection 3 to 127.0.0.1:27017 closed');
  });
  const aborted = patches.wrapExecuteOperation(async () => {
    throw new DOMException('This operation was aborted', 'AbortError');
  });
  const { records } = await captureRecords(async () => {
    await inApp(() => network(client, fakeOperation('find'))).catch(() => undefined);
    await inApp(() => aborted(client, fakeOperation('find'))).catch(() => undefined);
  });
  const [failed, cancelled] = rec.spans;
  assert.equal(failed.attributes['error.type'], 'MongoNetworkError');
  assert.equal(failed.attributes['db.response.status_code'], undefined);
  assert.equal(cancelled.status.code, SpanStatusCode.UNSET);
  assert.equal(cancelled.attributes['error.type'], undefined);
  assert.equal(records.length, 1);
  const series = await points();
  assert.equal(series.reduce((n, p) => n + p.value.count, 0), 2);
  assert.ok(series.some((p) => p.attributes['error.type'] === undefined), 'the cancelled call has no error.type on the metric');
});

test('MG3: a sensitive command records no text, and its stack has no message line', async () => {
  const client = fakeClient();
  const execute = patches.wrapExecuteOperation(async () => {
    throw new MongoServerError('pwd: "secret-value" is not valid', 2);
  });
  const operation = { commandName: 'runCommand', ns: { db: 'shop', collection: '$cmd' }, command: { createUser: 'u', pwd: 'secret-value', roles: [] } };
  const { records } = await captureRecords(() => inApp(() => execute(client, operation)).catch(() => undefined));
  const [span] = rec.spans;
  assert.equal(span.name, 'createUser shop');
  assert.equal(span.attributes['db.operation.name'], 'createUser');
  assert.equal(span.attributes['db.response.status_code'], '2');
  const [record] = records;
  assert.equal(record.msg, '');
  assert.equal(record['exception.message'], '');
  assert.match(record['exception.stacktrace'], /^MongoServerError\n\s+at /);
  assert.ok(!JSON.stringify(record).includes('secret-value'));
});

test('MG2: killCursors and endSessions have no span; unknown operations and a disabled package run untraced', async () => {
  const client = fakeClient();
  let calls = 0;
  const execute = patches.wrapExecuteOperation(async () => {
    calls += 1;
    return 'ok';
  });
  await inApp(async () => {
    await execute(client, fakeOperation('killCursors'));
    await execute(client, fakeOperation('endSessions'));
    await execute(client, { notAnOperation: true });
  });
  assert.equal(calls, 3);
  assert.equal(rec.spans.length, 0);
  await helper.shutdown();
  assert.equal(await execute(client, fakeOperation('find')), 'ok');
  assert.equal(rec.spans.length, 0, 'disabled after shutdown: no span');
});

test('MG2: a copied context of an ended call starts its own span; its events touch no ended span', async () => {
  const client = fakeClient();
  let copied;
  const first = patches.wrapExecuteOperation(async () => {
    copied = context.active();
  });
  const second = patches.wrapExecuteOperation(async (c) => {
    c.emit('commandStarted', started('insert', {}, 'db9.example.com:27017'));
  });
  await inApp(async () => {
    await first(client, fakeOperation('find'));
  });
  assert.equal(activeOperation(copied), undefined, 'the operation is marked done when it ends');
  await context.with(copied, () => second(client, fakeOperation('insert')));
  events.onCommandStarted(started('find'));
  assert.equal(rec.spans.length, 2);
  assert.equal(rec.spans[1].name, 'insert items');
  assert.equal(rec.spans[1].attributes['network.peer.address'], 'db9.example.com');
  assert.equal(rec.spans[0].attributes['network.peer.address'], 'db1.example.com', 'from the operation server (no event in its call)');
});

test('MG2: handshake and cleanup command events never name or touch an operation; a collection from the first command', async () => {
  const client = fakeClient();
  const execute = patches.wrapExecuteOperation(async (c) => {
    c.emit('commandStarted', { commandName: 'hello', command: { hello: 1 }, address: 'h.example.com:27017' });
    c.emit('commandStarted', { commandName: 'killCursors', command: { killCursors: 'items' }, address: 'h.example.com:27017' });
    c.emit('commandStarted', { commandName: 'create', command: { create: 'c2' }, address: 'db1.example.com:27017' });
    c.emit('commandStarted', { commandName: undefined });
  });
  await inApp(() => execute(client, { commandName: 'create', ns: { db: 'shop', collection: '$cmd' } }));
  const [span] = rec.spans;
  assert.equal(span.name, 'create c2');
  assert.equal(span.attributes['db.collection.name'], 'c2');
  assert.equal(span.attributes['network.peer.address'], 'db1.example.com');
});

test('MG-D2 / Q20: a collection bulk is one span over its batches (inner calls start none), lowest-index code, insertMany without batch size', async () => {
  const client = fakeClient();
  const inner = patches.wrapExecuteOperation(async (c, op) => {
    c.emit('commandStarted', started(op.commandName, { txnNumber: 1 }));
    c.emit('commandSucceeded', { commandName: op.commandName, reply: { ok: 1 } });
  });
  const bulkOf = (batches, executed = false) => ({
    s: { executed, namespace: { db: 'shop', collection: 'items' } },
    batches,
    collection: { client, dbName: 'shop', collectionName: 'items' },
  });
  const execute = patches.wrapBulkExecute(async function original() {
    await inner(client, fakeOperation('insert'));
    await inner(client, fakeOperation('insert'));
    throw new MongoBulkWriteError({ message: 'dup' }, [writeError(2, 11000, 'dup 2'), writeError(1, 11000, 'dup 1')]);
  });
  const insertMany = patches.wrapInsertMany(function insertMany() {
    return execute.call(bulkOf([{ batchType: 1, operations: [{}, {}, {}] }]));
  });
  const { records } = await captureRecords(async () => {
    await inApp(() => execute.call(bulkOf([{ batchType: 1, operations: [{}, {}] }, { batchType: 2, operations: [{ u: { $set: {} } }] }]))).catch(() => undefined);
    await inApp(() => insertMany()).catch(() => undefined);
  });
  assert.deepEqual(rec.spans.map((s) => s.name), ['bulkWrite items', 'insert items']);
  const [mixed, many] = rec.spans;
  assert.equal(mixed.attributes['db.operation.batch.size'], 3);
  assert.equal(mixed.attributes['db.response.status_code'], '11000');
  assert.equal(many.attributes['db.operation.batch.size'], undefined, 'insertMany carries no batch size (owner Q20)');
  assert.equal(records.length, 2);
  assert.equal(records[0].msg, 'dup 1', 'the lowest index');
  // Executed or empty bulks: refused by the driver before any command, no span.
  const passthrough = patches.wrapBulkExecute(async () => 'refused');
  assert.equal(await passthrough.call(bulkOf([], false)), 'refused');
  assert.equal(await passthrough.call(bulkOf([{ batchType: 1, operations: [{}] }], true)), 'refused');
  assert.equal(await passthrough.call(undefined), 'refused');
  assert.equal(rec.spans.length, 2);
});

test('MG-D5: a network error inside a bulk reads MongoNetworkError (the wrapped driver error), not MongoBulkWriteError', async () => {
  const client = fakeClient();
  const execute = patches.wrapBulkExecute(async () => {
    throw new MongoBulkWriteError(new MongoNetworkError('connection reset'));
  });
  const bulk = { s: { executed: false, namespace: { db: 'shop', collection: 'items' } }, batches: [{ batchType: 1, operations: [{}] }], collection: { client } };
  const { records } = await captureRecords(() => inApp(() => execute.call(bulk)).catch(() => undefined));
  const [span] = rec.spans;
  assert.equal(span.name, 'insert items');
  assert.equal(span.attributes['error.type'], 'MongoNetworkError');
  assert.equal(span.attributes['db.response.status_code'], undefined);
  assert.equal(records[0]['exception.type'], 'MongoNetworkError');
  assert.equal(records[0].msg, 'connection reset');
});

test('MG2 attempt events in a bulk: a retry only with the same txnNumber outside a transaction; the next batch is not one', async () => {
  const client = fakeClient();
  const inner = patches.wrapExecuteOperation(async (c) => {
    c.emit('commandStarted', started('insert', { txnNumber: { toString: () => '5' } }));
    c.emit('commandFailed', { commandName: 'insert', failure: new MongoServerError('retryable', 91), address: 'db1.example.com:27017' });
    c.emit('commandStarted', started('insert', { txnNumber: { toString: () => '5' } }));
    c.emit('commandSucceeded', { commandName: 'insert', reply: { ok: 1 } });
    c.emit('commandFailed', { commandName: 'insert', failure: new MongoServerError('x', 91) });
    c.emit('commandStarted', started('insert', { txnNumber: { toString: () => '6' } }));
    c.emit('commandFailed', { commandName: 'insert', failure: new MongoServerError('x', 91) });
    c.emit('commandStarted', started('insert', { txnNumber: { toString: () => '6' }, autocommit: false }));
  });
  const execute = patches.wrapBulkExecute(async () => inner(client, fakeOperation('insert')));
  const bulk = { s: { executed: false, namespace: { db: 'shop', collection: 'items' } }, batches: [{ batchType: 1, operations: [{}, {}] }], collection: { client } };
  await inApp(() => execute.call(bulk));
  assert.deepEqual(rec.spans[0].events.map((e) => e.name), ['otelhelper.db.attempt_failed']);
});

test('MG-D2: a client bulkWrite is one span `bulkWrite admin` with its size, its getMore inside; the lowest-key code', async () => {
  const client = fakeClient();
  const inner = patches.wrapExecuteOperation(async () => undefined);
  const execute = patches.wrapClientBulkExecute(async function original() {
    await inner(client, { commandName: 'bulkWrite', ns: { db: 'admin', collection: '$cmd' } });
    await inner(client, fakeOperation('getMore', { cursorId: 3 }));
    const error = new MongoClientBulkWriteError('Mongo client bulk write encountered errors during execution.');
    error.writeErrors.set(1, { code: 11000, message: 'dup' });
    error.writeErrors.set(0, { code: 121, message: 'Document failed validation' });
    throw error;
  });
  const { records } = await captureRecords(() => inApp(() => execute.call({ client, operations: [{}, {}] })).catch(() => undefined));
  assert.deepEqual(rec.spans.map((s) => s.name), ['bulkWrite admin']);
  const [span] = rec.spans;
  assert.equal(span.attributes['db.namespace'], 'admin');
  assert.equal(span.attributes['db.collection.name'], undefined);
  assert.equal(span.attributes['db.operation.batch.size'], 2);
  assert.equal(span.attributes['error.type'], '121');
  assert.equal(records[0].msg, 'Document failed validation');
  const empty = patches.wrapClientBulkExecute(async () => 'refused');
  assert.equal(await empty.call({ client, operations: [] }), 'refused');
});

test('MG-D2 transactions: a retried commit is one span with one attempt event, started at its first command; an empty one has none', async () => {
  const client = fakeClient();
  let attempt = 0;
  const inner = patches.wrapExecuteOperation(async (c) => {
    attempt += 1;
    c.emit('commandStarted', started('commitTransaction', { txnNumber: 1 }));
    if (attempt === 1) {
      c.emit('commandFailed', { commandName: 'commitTransaction', failure: new MongoServerError('retry', 91) });
      throw new MongoServerError('retry', 91);
    }
    c.emit('commandSucceeded', { commandName: 'commitTransaction', reply: { ok: 1 } });
  });
  const commitCommand = { commandName: 'runCommand', ns: { db: 'admin', collection: '$cmd' }, command: { commitTransaction: 1 } };
  const commit = patches.wrapSessionCall('commitTransaction', async function original() {
    await inner(client, commitCommand).catch(() => undefined);
    await inner(client, commitCommand);
  });
  const empty = patches.wrapSessionCall('commitTransaction', async () => undefined);
  await inApp(async () => {
    await commit.call({ client });
    await empty.call({ client });
  });
  assert.deepEqual(rec.spans.map((s) => s.name), ['commitTransaction admin']);
  const [span] = rec.spans;
  assert.equal(span.status.code, SpanStatusCode.UNSET);
  assert.deepEqual(span.events.map((e) => e.name), ['otelhelper.db.attempt_failed']);
});

test('MG4 transactions: a commit that fails before any command has one ERROR span; a swallowed abort and an abort inside withTransaction are Unset', async () => {
  const client = fakeClient();
  const inner = patches.wrapExecuteOperation(async () => {
    throw new MongoServerError('abort failed', 112);
  });
  const abortCommand = { commandName: 'runCommand', ns: { db: 'admin', collection: '$cmd' }, command: { abortTransaction: 1 } };
  const failingCommit = patches.wrapSessionCall('commitTransaction', async () => {
    throw new Error('No transaction started');
  });
  const swallowingAbort = patches.wrapSessionCall('abortTransaction', async () => {
    await inner(client, abortCommand).catch(() => undefined);
  });
  const throwingAbort = patches.wrapSessionCall('abortTransaction', async () => {
    await inner(client, abortCommand);
  });
  const withTransaction = patches.wrapWithTransaction(async function original() {
    await throwingAbort.call({ client }).catch(() => undefined);
  });
  const { records } = await captureRecords(() => inApp(async () => {
    await failingCommit.call({ client }).catch(() => undefined);
    await swallowingAbort.call({ client });
    await withTransaction.call({});
    await throwingAbort.call({ client }).catch(() => undefined);
  }));
  assert.deepEqual(rec.spans.map((s) => [s.name, s.status.code]), [
    ['commitTransaction admin', SpanStatusCode.ERROR],
    ['abortTransaction admin', SpanStatusCode.UNSET],
    ['abortTransaction admin', SpanStatusCode.UNSET],
    ['abortTransaction admin', SpanStatusCode.ERROR],
  ]);
  assert.equal(rec.spans[0].attributes['error.type'], 'Error');
  assert.equal(records.length, 2, 'the failing commit and the explicit abort that throws');
});

test('MG6: the metric-target option drops namespace and collection from the metric only', async () => {
  await helper.shutdown();
  testing.reset();
  rec = start(mongoInstrumentation({ metricTarget: false }));
  try {
    const client = fakeClient();
    const execute = patches.wrapExecuteOperation(async () => undefined);
    await inApp(() => execute(client, fakeOperation('find')));
    assert.equal(rec.spans[0].attributes['db.namespace'], 'shop');
    const [point] = await points();
    assert.deepEqual(point.attributes, { 'db.system.name': 'mongodb', 'db.operation.name': 'find', 'server.address': 'db.example.com' });
  } finally {
    mongoInstrumentation();
  }
});

test('MG5 / MG6: unsampled calls still write the record and the point', async () => {
  await helper.shutdown();
  testing.reset();
  rec = start(instrumentation, { OTEL_TRACES_SAMPLER: 'always_off' });
  const client = fakeClient();
  const execute = patches.wrapExecuteOperation(async () => {
    throw new MongoServerError('boom', 2);
  });
  const { records } = await captureRecords(() => inApp(() => execute(client, fakeOperation('find'))).catch(() => undefined));
  assert.equal(rec.spans.length, 0);
  assert.equal(records.length, 1);
  assert.equal((await points())[0].attributes['error.type'], '2');
});

test('fallbacks without command events: the cursor id from the result, the peer from the operation server; a single port is kept', async () => {
  const client = fakeClient({ on: false, hosts: [{ host: 'db.example.com', port: 27999 }] });
  const execute = patches.wrapExecuteOperation(async () => ({ id: { toString: () => '41' } }));
  await inApp(() => execute(client, fakeOperation('aggregate', { collection: '$cmd', target: 'items' })));
  const [span] = rec.spans;
  assert.equal(span.name, 'aggregate items');
  assert.equal(span.attributes['db.mongodb.cursor_id'], 41);
  assert.equal(span.attributes['network.peer.address'], 'db1.example.com');
  assert.equal(span.attributes['server.port'], 27999);
  assert.ok(state.cursorCreator('41') !== undefined);
});

test('span name fallbacks: namespace, then the configured address with its port, then the operation', () => {
  const telemetry = { enabled: () => true, tracer: () => trace.getTracer('t'), histogram: () => undefined };
  const previous = state.bindTelemetry(telemetry);
  try {
    const op = (facts, client) => newOperation('single', facts, client, ROOT_CONTEXT);
    assert.equal(op({ name: 'ping', namespace: 'shop', collection: undefined }, fakeClient()).spanName(), 'ping shop');
    assert.equal(op({ name: 'ping', namespace: undefined, collection: undefined }, fakeClient({ hosts: [{ host: 'db.example.com', port: 27018 }] })).spanName(), 'ping db.example.com:27018');
    assert.equal(op({ name: 'ping', namespace: undefined, collection: undefined }, fakeClient()).spanName(), 'ping db.example.com');
    assert.equal(op({ name: 'ping', namespace: undefined, collection: undefined }, undefined).spanName(), 'ping');
    state.bindTelemetry({ ...telemetry, enabled: () => false });
    assert.equal(op({ name: 'ping', namespace: undefined, collection: undefined }, undefined), undefined);
  } finally {
    state.bindTelemetry(previous);
  }
});

test('command monitoring: turned on for a client before it connects; a client connected earlier keeps its pools (one line)', async () => {
  const fresh = fakeClient();
  const connect = patches.wrapConnect(async function original() {
    return this;
  });
  assert.equal(await connect.call(fresh), fresh);
  assert.equal(fresh.monitorCommands, true);
  assert.equal(fresh.listeners.commandStarted.length, 1);
  await connect.call(fresh);
  assert.equal(fresh.listeners.commandStarted.length, 1, 'once per client');
  const early = fakeClient({ connected: true });
  events.monitorClient(early);
  assert.equal(early.monitorCommands, false);
  assert.equal(early.listeners.commandStarted.length, 0);
  assert.ok(rec.diagnostics.some((l) => l.includes('connected before mongoInstrumentation()')), rec.diagnostics.join('\n'));
  const monitoring = fakeClient({ connected: true, monitor: true });
  events.monitorClient(monitoring);
  assert.equal(monitoring.listeners.commandStarted.length, 1, 'the application turned it on: the listeners are attached');
  const throwing = fakeClient();
  throwing.on = () => {
    throw new Error('no');
  };
  events.monitorClient(throwing);
  assert.ok(rec.diagnostics.some((l) => l.includes('could not be turned on')));
  events.monitorClient(null);
  events.monitorClient(fakeClient({ on: false }));
});

test('helper failures never reach the call: a throwing rule is contained, the call runs', async () => {
  const client = fakeClient();
  const execute = patches.wrapExecuteOperation(async (c) => {
    c.emit('commandStarted', { commandName: 'find', get command() { throw new Error('rule'); } });
    c.emit('commandSucceeded', { commandName: 'find', get reply() { throw new Error('rule'); } });
    c.emit('commandFailed', { commandName: 'find', failure: new MongoServerError('x', 1) });
    return 'ok';
  });
  assert.equal(await inApp(() => execute(client, fakeOperation('find'))).then(() => 'done'), 'done');
  const throwing = { get commandName() { throw new Error('getter'); } };
  const plain = patches.wrapExecuteOperation(async () => 'ran');
  assert.equal(await plain(client, throwing), 'ran');
  const syncThrow = patches.wrapExecuteOperation(() => {
    throw new MongoServerError('sync', 8);
  });
  await assert.rejects(inApp(() => syncThrow(client, fakeOperation('find'))), /sync/);
  assert.equal(rec.spans.at(-1).attributes['error.type'], '8');
});

test('flagged wrappers run untraced when the package is off', async () => {
  await helper.shutdown();
  const insertMany = patches.wrapInsertMany(function original() {
    return context.active();
  });
  assert.equal(insertMany(), context.active());
  const connect = patches.wrapConnect(async () => 'connected');
  const client = fakeClient();
  assert.equal(await connect.call(client), 'connected');
  assert.equal(client.monitorCommands, false);
  const session = patches.wrapSessionCall('commitTransaction', async () => 'committed');
  assert.equal(await session.call({ client }), 'committed');
  const clientBulk = patches.wrapClientBulkExecute(async () => 'bulk');
  assert.equal(await clientBulk.call({ client, operations: [{}] }), 'bulk');
});

test('helper failures are contained: a span or histogram that throws never reaches the call (A70)', async () => {
  const boom = () => {
    throw new Error('rule failure');
  };
  const hostile = {
    spanContext: boom, setAttribute: boom, setAttributes: boom, addEvent: boom, addLink: boom, setStatus: boom, updateName: boom, end: boom, isRecording: () => true, recordException: boom,
  };
  let throwOnStart = false;
  const telemetry = {
    enabled: () => true,
    tracer: () => ({ startSpan: () => (throwOnStart ? boom() : hostile), startActiveSpan: boom }),
    histogram: () => ({ record: boom }),
  };
  const previous = state.bindTelemetry(telemetry);
  try {
    const client = fakeClient({ on: false });
    const execute = patches.wrapExecuteOperation(async (c, op) => {
      events.onCommandStarted(started(op.commandName));
      return { id: 5 };
    });
    // The span's methods throw: events, fallbacks and the end are contained.
    assert.deepEqual(await context.with(ROOT_CONTEXT, () => execute(client, fakeOperation('find'))), { id: 5 });
    await assert.rejects(patches.wrapExecuteOperation(async () => {
      throw new MongoServerError('still the caller\'s error', 2);
    })(client, fakeOperation('find')), /still the caller's error/);
    // An owner whose span throws: the inner call's peer fallback is contained.
    const inner = patches.wrapExecuteOperation(async () => 'inner');
    const bulk = { s: { executed: false, namespace: { db: 'shop', collection: 'items' } }, batches: [{ batchType: 1, operations: [{}] }], collection: { client } };
    assert.equal(await patches.wrapBulkExecute(async () => inner(client, fakeOperation('insert'))).call(bulk), 'inner');
    // startSpan throws: the calls run untraced.
    throwOnStart = true;
    assert.equal(await execute(client, fakeOperation('find')).then((r) => r.id), 5);
    assert.equal(await patches.wrapBulkExecute(async () => 'bulk').call(bulk), 'bulk');
    await assert.rejects(patches.wrapSessionCall('commitTransaction', async () => {
      throw new Error('commit');
    }).call({ client }), /commit/);
    assert.ok(rec.diagnostics.some((l) => l.includes('is not traced because a span rule failed')), rec.diagnostics.join('\n'));
    assert.ok(rec.diagnostics.some((l) => l.includes('command event was not recorded')), rec.diagnostics.join('\n'));
  } finally {
    state.bindTelemetry(previous);
  }
});
