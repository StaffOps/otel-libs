'use strict';
// specs/semconv-v1.45 SM15 (design SV-D12): CLIENT spans and failure records
// per API call of node-redis and ioredis against the real Redis of
// testing/docker-compose.yml (REDIS_TEST_URL; skipped, or failed with
// REDIS_TEST_REQUIRE=1, when unset). Measured 2026-12-09.
const test = require('node:test');
const assert = require('node:assert/strict');
const net = require('node:net');
const { trace, SpanKind } = require('@opentelemetry/api');
const { InMemorySpanExporter, SimpleSpanProcessor } = require('@opentelemetry/sdk-trace');
const helper = require('@staffops/otel-helper');
const testing = require('@staffops/otel-helper/testing');
const { redisInstrumentation } = require('@staffops/otel-helper-redis');

const URL_ = process.env.REDIS_TEST_URL;
const REQUIRE = process.env.REDIS_TEST_REQUIRE === '1';
const opts = { skip: URL_ === undefined && !REQUIRE ? 'REDIS_TEST_URL unset' : false };

const instrumentation = redisInstrumentation();
const { createClient } = require('redis');
const IORedis = require('ioredis');

let exporter;
let saved;
test.beforeEach(() => {
  saved = { ...process.env };
  for (const k of Object.keys(process.env)) if (k.startsWith('OTEL_')) delete process.env[k];
  process.env.OTEL_SERVICE_NAME = 'svc';
  process.env.OTEL_HELPER_METRICS_PORT = '0';
  testing.reset();
  testing.setDiagnosticSink(() => undefined);
  exporter = new InMemorySpanExporter();
  helper.setup({ instrumentations: [instrumentation], spanProcessors: [new SimpleSpanProcessor({ exporter })] });
});
test.afterEach(async () => {
  await helper.shutdown().catch(() => undefined);
  testing.reset();
  for (const k of Object.keys(process.env)) if (!(k in saved)) delete process.env[k];
  Object.assign(process.env, saved);
});

async function refusedPort() {
  const server = net.createServer();
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  const { port } = server.address();
  await new Promise((resolve) => server.close(resolve));
  return port;
}

const settle = () => new Promise((resolve) => setTimeout(resolve, 50));

/** One call inside a parent span, stdout captured: its CLIENT spans (all, a parent or not) and records. */
async function measure(label, call) {
  const chunks = [];
  const original = process.stdout.write;
  await settle();
  exporter.reset();
  let error;
  // Only the helper's records: the test runner's own output (its events) still goes through.
  process.stdout.write = (chunk, ...rest) => {
    if (typeof chunk === 'string' && chunk.startsWith('{"time":')) {
      chunks.push(chunk);
      return true;
    }
    return original.call(process.stdout, chunk, ...rest);
  };
  try {
    await trace.getTracer('app').startActiveSpan('parent', async (span) => {
      try {
        await call();
      } catch (err) {
        error = err;
      } finally {
        span.end();
      }
    });
    await settle();
  } finally {
    process.stdout.write = original;
  }
  const records = chunks.flatMap((c) => c.split('\n')).filter((l) => l.startsWith('{"time":')).map((l) => JSON.parse(l)).filter((l) => l.logger === 'otel-helper');
  const spans = exporter.getFinishedSpans().filter((s) => s.kind === SpanKind.CLIENT);
  const result = { names: spans.map((s) => s.name), failed: spans.filter((s) => s.status.code === 2).length, records: records.length, error };
  process.stderr.write(`SV12TABLE|${label}|spans=${spans.length} ${JSON.stringify(result.names)}|failed=${result.failed}|records=${result.records}\n`);
  return result;
}

test('SV12 node-redis: spans per call for connect, success, failure, a killed connection and a refused connect', opts, async () => {
  const admin = createClient({ url: URL_ });
  await admin.connect();
  const client = createClient({ url: URL_ });
  client.on('error', () => undefined);
  try {
    let r = await measure('node redis|client.connect()', () => client.connect());
    assert.deepEqual([r.names, r.failed, r.records], [['connect'], 0, 0]);
    await client.set('sm15-node-str', 'v');
    await client.del('sm15-node-list');
    await client.lPush('sm15-node-list', 'x');
    r = await measure('node redis|GET success', () => client.get('sm15-node-str'));
    assert.deepEqual([r.names, r.failed, r.records], [['GET'], 0, 0]);
    r = await measure('node redis|GET failed (WRONGTYPE)', () => client.get('sm15-node-list'));
    assert.deepEqual([r.names, r.failed, r.records], [['GET'], 1, 1]);
    const id = await client.clientId();
    r = await measure('node redis|server closes the connection, then GET', async () => {
      // Wait for the client to notice the close and reconnect before the GET: sent at once, the GET could
      // race the close on the dying socket (SocketClosedUnexpectedlyError, flaky on CI). The case is "after a
      // killed connection", not "during it".
      const ready = new Promise((resolve) => {
        const timer = setTimeout(resolve, 5000);
        client.once('ready', () => { clearTimeout(timer); resolve(); });
      });
      await admin.sendCommand(['CLIENT', 'KILL', 'ID', String(id)]);
      await ready;
      await client.get('sm15-node-str');
    });
    // Spans of this client only (the admin's CLIENT KILL is another client's call).
    const own = r.names.filter((n) => n !== 'CLIENT');
    process.stderr.write(`SV12NOTE|node-redis reconnect|${JSON.stringify(own)}\n`);
    assert.ok(own.includes('GET') && own.filter((n) => n === 'GET').length === 1, JSON.stringify(own));
    assert.deepEqual([r.failed, r.records, r.error], [0, 0, undefined]);
  } finally {
    await client.quit().catch(() => undefined);
    await admin.quit();
  }
  const refused = createClient({ url: `redis://127.0.0.1:${await refusedPort()}`, socket: { reconnectStrategy: false } });
  refused.on('error', () => undefined);
  const r = await measure('node redis|client.connect() refused', () => refused.connect());
  assert.ok(r.error);
  assert.deepEqual([r.names, r.failed, r.records], [['connect'], 1, 1]);
});

test('SV12 ioredis (Q16): connection spans only when a command fails; success, failure, a killed connection and a refused connection with retries', opts, async () => {
  const admin = new IORedis(URL_);
  await admin.ping();
  let client;
  try {
    let r = await measure('node ioredis|new client + first GET (connects)', async () => {
      client = new IORedis(URL_);
      await client.get('sm15-io-str');
    });
    // Before (SM15 round 1): connect HELLO CLIENT CLIENT INFO GET. The command succeeded: its connection spans are dropped.
    assert.deepEqual([r.names, r.failed, r.records], [['GET'], 0, 0]);
    await client.set('sm15-io-str', 'v');
    await client.del('sm15-io-list');
    await client.lpush('sm15-io-list', 'x');
    r = await measure('node ioredis|GET success', () => client.get('sm15-io-str'));
    assert.deepEqual([r.names, r.failed, r.records], [['GET'], 0, 0]);
    r = await measure('node ioredis|GET failed (WRONGTYPE)', () => client.get('sm15-io-list'));
    assert.deepEqual([r.names, r.failed, r.records], [['GET'], 1, 1]);
    const id = await client.client('ID');
    r = await measure('node ioredis|server closes the connection, then GET', async () => {
      await admin.client('KILL', 'ID', String(id));
      await client.get('sm15-io-str');
    });
    // The admin's CLIENT KILL (the application's call), then the command; the reconnect's spans are dropped.
    assert.deepEqual([r.names, r.failed, r.records], [['CLIENT', 'GET'], 0, 0]);
    r = await measure('node ioredis|new client, first command fails (WRONGTYPE)', async () => {
      const fresh = new IORedis(URL_);
      try {
        await fresh.get('sm15-io-list');
      } finally {
        fresh.disconnect();
      }
    });
    // The command failed: its connection spans are exported with it, and only the command has a record.
    assert.deepEqual([r.names, r.failed, r.records], [['connect', 'HELLO', 'CLIENT', 'CLIENT', 'INFO', 'GET'], 1, 1]);
    r = await measure('node ioredis|explicit client.connect() (lazyConnect), then GET', async () => {
      const lazy = new IORedis(URL_, { lazyConnect: true });
      try {
        await lazy.connect();
        await lazy.get('sm15-io-str');
      } finally {
        lazy.disconnect();
      }
    });
    // The application's own connect() keeps its span; the handshake is ioredis's own and is dropped.
    assert.deepEqual([r.names, r.failed, r.records], [['connect', 'GET'], 0, 0]);
    r = await measure('node ioredis|wrong password, no command', async () => {
      const wrong = new IORedis(URL_.replace(/:[^:@/]*@/, ':sm15-wrong@'), { maxRetriesPerRequest: 0, retryStrategy: () => null });
      wrong.on('error', () => undefined);
      await new Promise((resolve) => setTimeout(resolve, 300));
      wrong.disconnect();
    });
    // A failure ioredis does not go on after is exported at once, with its record, even with no command after it.
    process.stderr.write(`SV12NOTE|ioredis wrong password|${JSON.stringify(r.names)}|failed=${r.failed}|records=${r.records}\n`);
    assert.ok(r.failed >= 1 && r.records >= 1, JSON.stringify(r));
  } finally {
    client?.disconnect();
    admin.disconnect();
  }
  const port = await refusedPort();
  let refused;
  const r = await measure('node ioredis|GET, refused, maxRetriesPerRequest 2', async () => {
    refused = new IORedis({ host: '127.0.0.1', port, maxRetriesPerRequest: 2, retryStrategy: () => 10 });
    refused.on('error', () => undefined);
    await refused.get('k');
  });
  refused.disconnect();
  assert.ok(r.error);
  // One span for the command, whatever the retries; the reconnect attempts' connect spans with it, at most 16 (BUFFER_MAX).
  const connects = r.names.filter((n) => n === 'connect').length;
  assert.equal(r.names.filter((n) => n === 'GET').length, 1, JSON.stringify(r.names));
  assert.ok(connects >= 1 && connects <= 16, JSON.stringify(r.names));
  assert.deepEqual([r.names.length - connects, r.failed, r.records], [1, 1, 1]);
});

test('SV12 ioredis (Q16): the buffer of a client keeps at most BUFFER_MAX spans and a deferred span replays what was done to it', () => {
  const { deferringFor, deferringTracerProvider, settleConnectionSpans, BUFFER_MAX } = require('../dist/internal/connection-spans.js');
  const { SpanStatusCode, context: apiContext } = require('@opentelemetry/api');
  const started = [];
  const tracer = {
    startSpan(name, options) {
      const calls = [];
      const span = { name, options, calls, spanContext: () => ({ traceId: '1'.repeat(32), spanId: '2'.repeat(16), traceFlags: 1 }), isRecording: () => true };
      for (const m of ['setAttribute', 'setAttributes', 'addEvent', 'addLink', 'addLinks', 'setStatus', 'updateName', 'recordException', 'end']) span[m] = (...a) => (calls.push([m, ...a]), span);
      started.push(span);
      return span;
    },
  };
  const provider = deferringTracerProvider({ getTracer: () => tracer });
  const t = provider.getTracer('ioredis');
  const client = {};
  for (let i = 0; i < BUFFER_MAX + 4; i++) deferringFor(client, () => t.startSpan(`connect-${i}`, {}, apiContext.active())).end();
  assert.equal(t.startSpan('GET').name, 'GET', 'not marked: started at once');
  started.length = 0;
  settleConnectionSpans(client, true);
  assert.equal(started.length, BUFFER_MAX, 'the oldest left the buffer');
  assert.equal(started[0].name, 'connect-4');
  assert.equal(typeof started[0].options.startTime, 'number');

  // A span that has not ended never leaves the buffer: past the cap it still fails with a record (review round 2).
  started.length = 0;
  const unended = deferringFor(client, () => t.startSpan('AUTH-unended', {}));
  for (let i = 0; i < BUFFER_MAX + 4; i++) deferringFor(client, () => t.startSpan(`connect-late-${i}`, {})).end();
  unended.recordException(new Error('WRONGPASS'));
  unended.setStatus({ code: SpanStatusCode.ERROR });
  assert.equal(started[0]?.name, 'AUTH-unended', 'the unended span was kept and is exported with its failure');
  assert.equal(started.length, BUFFER_MAX, 'the buffer kept the unended span and the latest ended ones, BUFFER_MAX in all');
  unended.end();
  started.length = 0;
  const s = deferringFor(client, () => t.startSpan('HELLO', {}));
  s.setAttribute('a', 1).setAttributes({ b: 2 }).addEvent('e', { k: 1 }).addEvent('e2', 5).addLink({}).addLinks([]).updateName('HELLO2');
  s.recordException(new Error('x'));
  assert.equal(s.isRecording(), true);
  s.end();
  settleConnectionSpans(client, false);
  assert.equal(started.length, 0, 'a succeeded command drops the buffer');
  assert.equal(s.isRecording(), false);
  s.setAttribute('late', 1);

  const f = deferringFor(client, () => t.startSpan('AUTH', {}));
  f.recordException(new Error('WRONGPASS'));
  f.setStatus({ code: SpanStatusCode.ERROR });
  assert.equal(started.length, 1, 'a failure with a record is exported at once');
  f.end(7);
  assert.deepEqual(started[0].calls.map((c) => c[0]), ['recordException', 'setStatus', 'end']);
  assert.deepEqual(started[0].calls.at(-1), ['end', 7]);
  assert.equal(f.isRecording(), true);
  assert.equal(f.spanContext().spanId, '2'.repeat(16));
});
