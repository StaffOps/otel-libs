'use strict';
// Against a real MongoDB replica set started with enableTestCommands
// (specs/mongodb-instrumentation MT6; the CI step .github/actions/mongo):
// MONGO_TEST_URL, else PARITY_MONGO_URI. Without one the tests skip;
// MONGO_TEST_REQUIRE or PARITY_REQUIRE_MONGO makes that a failure. The driver
// is loaded before setup(), so the re-require of its cached files is what
// patches it (the order of the parity runner). The shared cases are in
// parity/cases.json (mongo_command); these add what the MT6 row of
// tasks.md asks of the package's own tests.
const test = require('node:test');
const assert = require('node:assert/strict');
const { context, trace, ROOT_CONTEXT, SpanStatusCode } = require('@opentelemetry/api');
const helper = require('@staffops/otel-helper');
const testing = require('@staffops/otel-helper/testing');
const { mongoInstrumentation } = require('@staffops/otel-helper-mongo');
const { captureRecords, points, start } = require('./fixtures/fakes.cjs');

const URI = process.env.MONGO_TEST_URL || process.env.PARITY_MONGO_URI;
const REQUIRE = Boolean(process.env.MONGO_TEST_REQUIRE || process.env.PARITY_REQUIRE_MONGO);
const skip = URI ? false : 'MONGO_TEST_URL / PARITY_MONGO_URI unset (a replica set with enableTestCommands)';
const DB = 'otelhelper_mongo_test';

test('a MongoDB server is configured when it is required', () => {
  if (REQUIRE) assert.ok(URI, 'MONGO_TEST_REQUIRE / PARITY_REQUIRE_MONGO is set but no MongoDB URI is');
});

// The application's driver, loaded before the package is enabled.
const mongodb = URI ? require('mongodb') : undefined;
const instrumentation = mongoInstrumentation();
let rec;

test.afterEach(async () => {
  await helper.shutdown().catch(() => undefined);
  testing.reset();
});

/** A client the helper does not trace (set-up and clean-up): built and closed while the package is disabled. */
async function admin(fn) {
  const client = new mongodb.MongoClient(URI);
  try {
    return await fn(client);
  } finally {
    await client.close();
  }
}

async function failpoint(appName, mode, data) {
  await admin((c) => c.db('admin').command({ configureFailPoint: 'failCommand', mode, data: { ...data, appName } }));
}

async function reset(docs = []) {
  await admin(async (c) => {
    await c.db('admin').command({ configureFailPoint: 'failCommand', mode: 'off' });
    await c.db(DB).dropDatabase();
    if (docs.length > 0) await c.db(DB).collection('items').insertMany(docs);
  });
}

/** Sets the helper up, runs `fn(client)` under an application span, closes the client; returns the spans and records. */
async function traced(name, fn, { env = {}, options = {} } = {}) {
  rec = start(instrumentation, env);
  const client = new mongodb.MongoClient(URI, { appName: name, ...options });
  const parent = trace.getTracer('app').startSpan('parent', {}, ROOT_CONTEXT);
  const { records, error } = await captureRecords(async () => {
    try {
      await context.with(trace.setSpan(ROOT_CONTEXT, parent), () => fn(client));
    } finally {
      parent.end();
    }
  });
  const series = await points();
  await client.close();
  await helper.shutdown();
  testing.reset();
  if (error !== undefined) throw error;
  return { spans: [...rec.spans], records, series, parent };
}

test('a find with a retried attempt is one span with one attempt event, Unset (MG2, MG4)', { skip }, async () => {
  await reset([{ _id: 1 }]);
  await failpoint('mt6-retry', { times: 1 }, { failCommands: ['find'], errorCode: 6, blockConnection: true, blockTimeMS: 50 });
  let members = [];
  const { spans, records, series } = await traced('mt6-retry', async (c) => {
    await c.db(DB).collection('items').findOne({ _id: 1 });
    members = [...c.topology.description.servers.keys()];
  });
  assert.deepEqual(spans.map((s) => s.name), ['find items']);
  const [span] = spans;
  assert.equal(span.status.code, SpanStatusCode.UNSET);
  assert.equal(span.attributes['error.type'], undefined);
  assert.deepEqual(span.events.map((e) => e.name), ['otelhelper.db.attempt_failed']);
  assert.equal(span.events[0].attributes['db.response.status_code'], '6');
  // MG-D2 (corrected 2026-12-11): the topology address of a member (`host:port` of its server description), on the span and the event.
  const peer = (a) => `${String(a['network.peer.address'])}:${String(a['network.peer.port'])}`;
  assert.ok(members.includes(peer(span.attributes)), `${peer(span.attributes)} is a topology member of ${members.join(',')}`);
  assert.ok(members.includes(peer(span.events[0].attributes)), `${peer(span.events[0].attributes)} is a topology member`);
  assert.deepEqual(records, []);
  assert.equal(series.reduce((n, p) => n + p.value.count, 0), 1);
});

test('an ordered bulkWrite [insert, update, insert] with a duplicate key is one span, ERROR 11000, one record (MG-D3 bulk point)', { skip }, async () => {
  await reset([{ _id: 1 }]);
  const { spans, records } = await traced('mt6-bulk', async (c) => {
    await c.db(DB).collection('items').bulkWrite([
      { insertOne: { document: { _id: 2 } } },
      { updateOne: { filter: { _id: 2 }, update: { $set: { n: 1 } } } },
      { insertOne: { document: { _id: 1 } } },
    ]).catch(() => undefined);
  });
  assert.deepEqual(spans.map((s) => s.name), ['bulkWrite items']);
  assert.equal(spans[0].status.code, SpanStatusCode.ERROR);
  assert.equal(spans[0].attributes['db.response.status_code'], '11000');
  assert.equal(spans[0].attributes['db.operation.batch.size'], 3);
  assert.equal(records.length, 1);
  assert.equal(records[0]['error.type'], '11000');
});

test('a large insertMany (two server batches) is one span without a batch size (Q20)', { skip }, async () => {
  await reset();
  const { spans, series } = await traced('mt6-large', (c) => c.db(DB).collection('items').insertMany(Array.from({ length: 100001 }, (_, i) => ({ _id: i }))));
  assert.deepEqual(spans.map((s) => s.name), ['insert items']);
  assert.equal(spans[0].attributes['db.operation.batch.size'], undefined);
  assert.equal(series.reduce((n, p) => n + p.value.count, 0), 1);
});

test('a client bulkWrite is one span `bulkWrite admin`, no getMore span (MG-D2)', { skip }, async () => {
  await reset();
  const { spans } = await traced('mt6-client-bulk', (c) => c.bulkWrite([
    { name: 'insertOne', namespace: `${DB}.items`, document: { _id: 1 } },
    { name: 'insertOne', namespace: `${DB}.items2`, document: { _id: 1 } },
  ], { verboseResults: true }));
  assert.deepEqual(spans.map((s) => s.name), ['bulkWrite admin']);
  assert.equal(spans[0].attributes['db.operation.batch.size'], 2);
});

test('a retried commit is one span with one attempt event (MG-D3 point 4)', { skip }, async () => {
  await reset([{ _id: 1 }]);
  await failpoint('mt6-commit', { times: 1 }, { failCommands: ['commitTransaction'], errorCode: 91, errorLabels: ['RetryableWriteError'] });
  const { spans } = await traced('mt6-commit', async (c) => {
    const session = c.startSession();
    try {
      session.startTransaction();
      await c.db(DB).collection('items').insertOne({ _id: 2 }, { session });
      await session.commitTransaction();
    } finally {
      await session.endSession();
    }
  });
  assert.deepEqual(spans.map((s) => s.name), ['insert items', 'commitTransaction admin']);
  const commit = spans[1];
  assert.equal(commit.status.code, SpanStatusCode.UNSET);
  assert.deepEqual(commit.events.map((e) => e.name), ['otelhelper.db.attempt_failed']);
  assert.equal(commit.attributes['db.namespace'], 'admin');
});

test('a network error inside a bulk reads MongoNetworkError, without a code (MG-D5)', { skip }, async () => {
  await reset();
  await failpoint('mt6-bulk-network', { times: 1 }, { failCommands: ['insert'], closeConnection: true });
  const { spans, records } = await traced('mt6-bulk-network', (c) => c.db(DB).collection('items').insertMany([{ _id: 1 }, { _id: 2 }]).catch(() => undefined), { options: { retryWrites: false } });
  assert.deepEqual(spans.map((s) => s.name), ['insert items']);
  assert.equal(spans[0].attributes['error.type'], 'MongoNetworkError');
  assert.equal(spans[0].attributes['db.response.status_code'], undefined);
  assert.equal(records.length, 1);
});

test('getMore batches are sibling spans with the cursor id and a link (MG2)', { skip }, async () => {
  await reset([1, 2, 3, 4, 5].map((i) => ({ _id: i })));
  const { spans, parent } = await traced('mt6-getmore', (c) => c.db(DB).collection('items').find({}).sort({ _id: 1 }).batchSize(2).toArray());
  assert.deepEqual(spans.map((s) => s.name), ['find items', 'getMore items', 'getMore items']);
  const id = spans[0].attributes['db.mongodb.cursor_id'];
  assert.ok(typeof id === 'number' && id !== 0);
  for (const s of spans) assert.equal(s.parentSpanContext.spanId, parent.spanContext().spanId);
  for (const s of spans.slice(1)) {
    assert.equal(s.attributes['db.mongodb.cursor_id'], id);
    assert.equal(s.links[0]?.context.spanId, spans[0].spanContext().spanId);
  }
});

test('always_off with the traces exporter none: no spans, the record and the point are still written (MG5, MG-D6)', { skip }, async () => {
  await reset([{ _id: 1 }]);
  await failpoint('mt6-unsampled', { times: 1 }, { failCommands: ['find'], errorCode: 2 });
  const { spans, records, series } = await traced('mt6-unsampled', (c) => c.db(DB).collection('items').findOne({ _id: 1 }).catch(() => undefined), {
    env: { OTEL_TRACES_SAMPLER: 'always_off', OTEL_TRACES_EXPORTER: 'none' },
  });
  assert.deepEqual(spans, []);
  assert.equal(records.length, 1);
  assert.equal(records[0].logger, 'StaffOps.OtelHelper.Mongo');
  assert.equal(series.find((p) => p.attributes['error.type'] === '2')?.value.count, 1);
});

test('killCursors and endSessions have no span; a cancelled find is Unset without a record (MG2, MG4)', { skip }, async () => {
  await reset([1, 2, 3].map((i) => ({ _id: i })));
  await failpoint('mt6-cancel', { times: 1 }, { failCommands: ['find'], blockConnection: true, blockTimeMS: 1500 });
  const { spans, records } = await traced('mt6-cancel', async (c) => {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 200);
    await c.db(DB).collection('items').findOne({ _id: 1 }, { signal: controller.signal }).catch(() => undefined);
    clearTimeout(timer);
    const deadline = Date.now() + 5000;
    while (rec.spans.some((s) => !s.ended) && Date.now() < deadline) await new Promise((r) => setTimeout(r, 50));
    const cursor = c.db(DB).collection('items').find({}).batchSize(1);
    await cursor.next();
    await cursor.close();
  });
  assert.deepEqual(spans.map((s) => s.name), ['find items', 'find items']);
  assert.equal(spans[0].status.code, SpanStatusCode.UNSET);
  assert.equal(spans[0].attributes['error.type'], undefined);
  assert.deepEqual(records, []);
});

test('a client-side deadline is a failure, not a cancellation: socketTimeoutMS (every 7.x; timeoutMS is ignored from 7.8) (MG4)', { skip }, async () => {
  await reset([{ _id: 1 }]);
  await failpoint('mt6-deadline', { times: 1 }, { failCommands: ['find'], blockConnection: true, blockTimeMS: 1000 });
  const { spans, records } = await traced('mt6-deadline', (c) => c.db(DB).collection('items').findOne({ _id: 1 }).catch(() => undefined), {
    options: { retryReads: false, socketTimeoutMS: 300 },
  });
  assert.deepEqual(spans.map((s) => s.name), ['find items']);
  assert.equal(spans[0].status.code, SpanStatusCode.ERROR);
  assert.match(String(spans[0].attributes['error.type']), /^(50|\D.*)$/);
  assert.equal(records.length, 1);
});

test('a change stream resume after a failed getMore: aggregate, getMore (ERROR 43), aggregate, getMore, linked (MG2, MG4)', { skip }, async () => {
  await reset();
  const opTime = await admin(async (c) => {
    const { operationTime } = await c.db(DB).command({ ping: 1 });
    await c.db(DB).collection('items').insertOne({ _id: 1 });
    return operationTime;
  });
  await failpoint('mt6-resume', { times: 1 }, { failCommands: ['getMore'], errorCode: 43 });
  const { spans, records } = await traced('mt6-resume', async (c) => {
    // batch size 0 through the aggregate's cursor option: the driver drops a batchSize of 0.
    const stream = c.db(DB).collection('items').watch([], { cursor: { batchSize: 0 }, startAtOperationTime: opTime });
    try {
      let change = null;
      const deadline = Date.now() + 30_000;
      while (change === null && Date.now() < deadline) change = await stream.tryNext();
      assert.notEqual(change, null);
    } finally {
      await stream.close();
    }
  });
  assert.deepEqual(spans.map((s) => s.name), ['aggregate items', 'getMore items', 'aggregate items', 'getMore items']);
  assert.equal(spans[1].attributes['error.type'], '43');
  assert.equal(spans[1].links[0]?.context.spanId, spans[0].spanContext().spanId);
  assert.equal(spans[3].links[0]?.context.spanId, spans[2].spanContext().spanId);
  assert.equal(records.length, 1);
});
