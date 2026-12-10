'use strict';
// A52 (ADR-014): a failed Redis command has a type-only exception event and
// one correlated ERROR record, sampled or not, with node-redis and ioredis,
// against the RESP fake and, with REDIS_TEST_URL, a real Redis. The calls and
// text vectors of Go (ext/otelredis/a52_test.go) and Python (test_a52_redis.py).
const test = require('node:test');
const assert = require('node:assert/strict');
const { createRequire } = require('node:module');
const net = require('node:net');
const { context, trace } = require('@opentelemetry/api');
const { InMemorySpanExporter, SimpleSpanProcessor } = require('@opentelemetry/sdk-trace');
const helper = require('@staffops/otel-helper');
const testing = require('@staffops/otel-helper/testing');
const { redisInstrumentation } = require('@staffops/otel-helper-redis');
const { CUT_MARKER, MAX_SCAN, MAX_TEXT } = require('@staffops/otel-helper/internal/db');
const { extendDefinition, wrapMethod } = require('../dist/internal/definitions.js');
const { pipelineErrors } = require('../dist/internal/ioredis.js');
const { isAtLeast, nodeRedisAborted, settleClusterCalls, watchBatches } = require('../dist/internal/node-redis.js');
const { safeRedisText } = require('../dist/internal/record-text.js');
const { childrenForTests } = require('../dist/internal/redis-instrumentation.js');
const { startClusterFake, startRespFake, startShards } = require('./fixtures/resp-fake.cjs');
const { captureRecords } = require('./fixtures/records.cjs');

const SECRET = 'secret-a52';
const WRONGTYPE = 'WRONGTYPE Operation against a key holding the wrong kind of value';
const instrumentation = redisInstrumentation();

let exporter;
function start(env = {}, before = () => undefined) {
  for (const k of Object.keys(process.env)) if (k.startsWith('OTEL_')) delete process.env[k];
  Object.assign(process.env, { OTEL_SERVICE_NAME: 'svc', OTEL_HELPER_METRICS_PORT: '0' }, env);
  testing.reset();
  testing.setDiagnosticSink(() => undefined);
  before();
  exporter = new InMemorySpanExporter();
  helper.setup({ instrumentations: [instrumentation], spanProcessors: [new SimpleSpanProcessor({ exporter })] });
}
test.afterEach(async () => {
  await helper.shutdown().catch(() => undefined);
  testing.reset();
});

/** A proxy to the Redis at `port` that can stop answering. */
async function muteableProxy(port) {
  const sockets = new Set();
  const proxy = { muted: false, close: () => (sockets.forEach((s) => s.destroy()), new Promise((resolve) => server.close(resolve))) };
  const server = net.createServer((client) => {
    const redis = net.connect(port, '127.0.0.1');
    for (const [from, to] of [[client, redis], [redis, client]]) {
      sockets.add(from);
      from.on('error', () => undefined);
      from.on('data', (data) => proxy.muted || to.write(data));
      from.on('close', () => to.destroy());
    }
  });
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  proxy.port = server.address().port;
  return proxy;
}

/** Runs `fn` and checks its spans against `want`: one entry per failed span, [text, code or undefined, has a record]. */
async function check(label, sampled, want, fn) {
  exporter.reset();
  const { records, error } = await captureRecords(fn);
  const recorded = want.filter(([, , has = true]) => has);
  assert.deepEqual(records.map((r) => [r.msg, r['db.response.status_code']]).sort(), recorded.map(([text, code]) => [text, code]).sort(), label);
  assert.equal(error !== undefined, want.length > 0, `${label}: ${error}`);
  for (const r of records) {
    assert.deepEqual([r.level, r.logger, r['db.system.name'], r['exception.message']], ['ERROR', 'otel-helper', 'redis', r.msg], label);
    assert.equal(r['error.type'], r['db.response.status_code'] ?? '_OTHER', label);
    assert.ok(r['exception.type'] && r['exception.stacktrace'].startsWith(`${r['exception.type']}: ${r.msg}`), label);
    assert.match(r.trace_id, /^[0-9a-f]{32}$/);
    assert.ok(!JSON.stringify(r).includes(SECRET), `${label}: ${JSON.stringify(r)}`);
  }
  const failed = exporter.getFinishedSpans().filter((s) => s.status.code === 2);
  if (!sampled) {
    assert.equal(exporter.getFinishedSpans().length, 0);
    return records;
  }
  assert.equal(failed.length, want.length, label);
  for (const s of failed) {
    assert.deepEqual([s.status, s.events.map((e) => Object.keys(e.attributes))], [{ code: 2 }, [['exception.type']]], label);
    const { traceId, spanId } = s.spanContext();
    const own = records.filter((r) => r.trace_id === traceId && r.span_id === spanId);
    if (recorded.length === want.length) assert.deepEqual(own.map((r) => [r['exception.type'], r['error.type']]), [[s.events[0].attributes['exception.type'], s.attributes['error.type']]], label);
  }
  return records;
}

const server = process.env.REDIS_TEST_URL;
for (const target of ['fake', 'server']) {
  for (const sampled of [true, false]) {
    test(`A52 ${target}, ${sampled ? 'sampled' : 'unsampled'}: one record per failed command, none for a success, a missing key or an abort`, { skip: target === 'server' && server === undefined ? 'REDIS_TEST_URL unset' : false }, async () => {
      const fake = target === 'fake' ? await startRespFake() : undefined;
      const url = fake?.url ?? server;
      start(sampled ? {} : { OTEL_TRACES_SAMPLER: 'always_off' });
      const { createClient } = require('redis');
      const IORedis = require('ioredis');
      const c = createClient({ url });
      c.on('error', () => undefined);
      const io = new IORedis(url, { lazyConnect: true });
      io.on('error', () => undefined);
      try {
        await c.connect();
        await io.connect();
        await c.del(['a52-str', 'a52-missing']);
        const run = (label, want, fn) => check(`${label}`, sampled, want, fn);
        const unknown = "ERR unknown command 'NOSUCHCMD', with args beginning with: ?";
        await run('success', [], () => c.set('a52-str', 'v'));
        await run('not found', [], () => c.get('a52-missing'));
        await run('ioredis not found', [], () => io.get('a52-missing'));
        await run('wrong type', [[WRONGTYPE, 'WRONGTYPE']], () => c.lPush('a52-str', SECRET));
        await run('ioredis wrong type', [[WRONGTYPE, 'WRONGTYPE']], () => io.lpush('a52-str', SECRET));
        await run('unknown command', [[unknown, 'ERR']], () => c.sendCommand(['NOSUCHCMD', SECRET, `it's ${SECRET}`]));
        await run('ioredis unknown command', [[unknown, 'ERR']], () => io.call('NOSUCHCMD', SECRET));
        // One span per queued command: one record for the failed one.
        await run('MULTI', [[WRONGTYPE, 'WRONGTYPE']], () => c.multi().set('a52-tx', SECRET).lPush('a52-str', SECRET).exec());
        // execAsPipeline() rejects with the first error and the contrib ends every span with it: one record.
        await run('pipeline', [[WRONGTYPE, 'WRONGTYPE'], [WRONGTYPE, 'WRONGTYPE', false]], () => c.multi().set('a52-tx', SECRET).lPush('a52-str', SECRET).execAsPipeline());
        await run('ioredis pipeline', [[WRONGTYPE, 'WRONGTYPE']], async () => {
          const replies = await io.pipeline().set('a52-tx', SECRET).lpush('a52-str', SECRET).exec();
          throw replies[1][0]; // ioredis resolves with the errors
        });
        if (target === 'server') {
          await run('acl', [["ERR Error in ACL SETUSER modifier '?': Syntax error", 'ERR']], () => c.sendCommand(['ACL', 'SETUSER', 'a52', `x>${SECRET}' ${SECRET}`]));
          await run('auth', [['WRONGPASS invalid username-password pair or user is disabled.', 'WRONGPASS']], () => io.auth('nobody', SECRET));
          await run('group', [["NOGROUP No such key '?' in XREADGROUP with GROUP option", 'NOGROUP']], () => io.xreadgroup('GROUP', SECRET, 'c', 'STREAMS', SECRET, '>'));
        }
      } finally {
        c.destroy();
        io.disconnect();
        await fake?.close();
      }
    });
  }
}

for (const sampled of [true, false]) {
  test(`A52 ${sampled ? 'sampled' : 'unsampled'}: refused, timed out, aborted and closed connections`, async () => {
    start(sampled ? {} : { OTEL_TRACES_SAMPLER: 'always_off' });
    const { createClient } = require('redis');
    const IORedis = require('ioredis');
    const fake = await startRespFake();
    const proxy = await muteableProxy(fake.port);
    const opened = [];
    const ioredis = (port, options) => {
      const io = new IORedis({ port, host: '127.0.0.1', lazyConnect: true, enableReadyCheck: false, retryStrategy: () => null, ...options });
      io.on('error', () => undefined);
      opened.push(() => io.disconnect());
      return io;
    };
    try {
      const refused = createClient({ url: 'redis://127.0.0.1:1', socket: { reconnectStrategy: false } });
      refused.on('error', () => undefined);
      await check('node-redis refused', sampled, [['connect ECONNREFUSED 127.0.0.1:1', undefined]], () => refused.connect());

      const slow = ioredis(proxy.port, { commandTimeout: 100 });
      const closing = ioredis(proxy.port, { maxRetriesPerRequest: 0 });
      await slow.connect();
      await closing.connect();
      proxy.muted = true;
      await check('ioredis timeout', sampled, [['Command timed out', undefined]], () => slow.get('k'));
      // ioredis names a closed connection AbortError or MaxRetriesPerRequestError (one of its subclasses): a failure, not a cancellation.
      const [closed] = await check('ioredis closed while waiting', sampled, [['Connection is closed.', undefined]], async () => {
        setTimeout(() => closing.stream.destroy(), 50);
        await closing.get('k');
      });
      assert.ok(closed);
      // Rejected before sendCommand() returns: the contrib alone never ends that span.
      await check('ioredis already closed', sampled, [['Connection is closed.', undefined]], () => closing.get('k'));
      const offline = ioredis(1, { enableOfflineQueue: false });
      await check('ioredis without an offline queue', sampled, [["Stream isn't writeable and enableOfflineQueue options is false", undefined]], () => offline.get('k'));

      const c = createClient({ url: fake.url });
      c.on('error', () => undefined);
      opened.push(() => c.destroy());
      await c.connect();
      // The span stays ERROR with the type; the application cancelled the call, so there is no record.
      const controller = new AbortController();
      controller.abort();
      await check('node-redis abort', sampled, [['The command was aborted', undefined, false]], () => c.withCommandOptions({ abortSignal: controller.signal }).get('k'));
    } finally {
      for (const close of opened) close();
      await proxy.close();
      await fake.close();
    }
  });
}

/**
 * An application's no-op TracerProvider that returns one object for every
 * call, registered before setup(): the helper keeps it. The class is not the
 * API's (as with a second copy of `@opentelemetry/api`).
 */
function registerSharedSpan(t) {
  const api = require('@opentelemetry/api');
  const span = new (class AppSpan {
    isRecording() { return false; }
    spanContext() { return { traceId: '0af7651916cd43dd8448eb211c80319c', spanId: 'b7ad6b7169203331', traceFlags: 0 }; }
    setAttribute() { return this; }
    setAttributes() { return this; }
    setStatus() { return this; }
    addEvent() { return this; }
    updateName() { return this; }
    recordException() {}
    end() {}
  })();
  assert.ok(api.trace.setGlobalTracerProvider({ getTracer: () => ({ startSpan: () => span, startActiveSpan: (...args) => args.at(-1)(span) }) }));
  t.after(() => {
    api.trace.disable();
    assert.deepEqual(Reflect.ownKeys(span), [], 'nothing was assigned to the shared object');
  });
}

test('A52: thousands of calls without a recording span work, and a failed one still writes its record', async (t) => {
  const fake = await startRespFake();
  try {
    for (const [env, before] of [[{ OTEL_TRACES_EXPORTER: 'none' }], [{ OTEL_TRACES_SAMPLER: 'always_off' }], [{}, () => registerSharedSpan(t)]]) {
      start(env, before);
      const { createClient } = require('redis');
      const c = createClient({ url: fake.url });
      c.on('error', () => undefined);
      await c.connect();
      await c.set('a52-many', 'v');
      let failed = 0;
      const { records, error } = await captureRecords(async () => {
        for (let i = 0; i < 12_000; i++) {
          await c.get('a52-many');
          if (i % 100 === 0) await c.lPush('a52-many', 'x').catch(() => failed++);
        }
      });
      c.destroy();
      assert.equal(error, undefined);
      assert.deepEqual([failed, records.length], [120, 120], JSON.stringify(env));
      await helper.shutdown();
    }
  } finally {
    await fake.close();
  }
});

test('A52: a connection to an older server writes no record for the commands whose failure ioredis ignores; a refused login does', async () => {
  const IORedis = require('ioredis');
  const refuse = (...names) => (args) => (names.includes(String(args[0]).toUpperCase()) ? "-NOPERM User app has no permissions to run the 'x' command\r\n" : undefined);
  const named = { connectionName: 'app', readOnly: true };
  for (const [options, want, client = {}] of [[{ old: true }, []], [{ password: 'p' }, ['NOAUTH']], [{ script: refuse('INFO', 'CLIENT', 'READONLY') }, [], named]]) {
    const fake = await startRespFake(options);
    start();
    const io = new IORedis(fake.url.replace(/\/\/.*@/, '//'), { lazyConnect: true, protocol: 3, retryStrategy: () => null, ...client });
    io.on('error', () => undefined);
    try {
      const { records } = await captureRecords(() => io.connect());
      const failed = exporter.getFinishedSpans().filter((s) => s.status.code === 2);
      // SV12 (Q16): a handshake failure ioredis goes on after is held until a command fails (none here):
      // only a refused login, which has a record, is exported at once.
      assert.equal(failed.length > 0, want.length > 0, 'the test still covers a refused handshake command');
      assert.deepEqual([...new Set(records.map((r) => r['error.type']))], want, JSON.stringify(records.map((r) => r.msg)));
      if (client !== named) continue;
      // The same commands sent by the application are its calls, also from a function with a name like ioredis's.
      const own = await captureRecords(async () => {
        const readyCheck = () => io.info();
        for (const call of [readyCheck, () => io.client('SETINFO', 'LIB-NAME', 'x'), () => io.client('SETNAME', 'x'), () => io.readonly()]) await assert.rejects(call());
      });
      assert.deepEqual(own.records.map((r) => r['error.type']), Array(4).fill('NOPERM'));
    } finally {
      io.disconnect();
      await fake.close();
      await helper.shutdown();
    }
  }
});

// ── clusters: one record if and only if the application's call fails ──────

const MOVED = (port) => `MOVED 12182 127.0.0.1:${port}`;
const ASK = (port) => `ASK 12182 127.0.0.1:${port}`;
const TRYAGAIN = () => 'TRYAGAIN Multiple keys request during rehashing of slot';

async function clusters(port) {
  const { createCluster } = require('redis');
  const IORedis = require('ioredis');
  const node = createCluster({ rootNodes: [{ url: `redis://127.0.0.1:${port}` }], maxCommandRedirections: 2 });
  node.on('error', () => undefined);
  await node.connect();
  const io = new IORedis.Cluster([{ host: '127.0.0.1', port }], { maxRedirections: 3, retryDelayOnTryAgain: 1, retryDelayOnClusterDown: 1, retryDelayOnFailover: 1, });
  io.on('error', () => undefined);
  await new Promise((resolve) => io.once('ready', resolve));
  return { node, io, close: () => (node.destroy(), io.disconnect()) };
}

for (const client of ['node-redis', 'ioredis']) {
  for (const sampled of [true, false]) {
    test(`A52 ${client} cluster, ${sampled ? 'sampled' : 'unsampled'}: a redirect the client follows is no failure; the record has the error the application gets`, async () => {
      const io = client === 'ioredis';
      const get = (c) => c.get('k');
      const push = (c) => (io ? c.lpush('str', SECRET) : c.lPush('str', SECRET));
      const exhausted = io ? (text) => text.startsWith('Too many Cluster redirections') : (text) => text === 'Too many Cluster redirections';
      for (const [label, replies, options, call, want, attempts] of [
        ['success', [], {}, get, undefined, 0],
        ['error reply', [], {}, push, WRONGTYPE, 1],
        ['MOVED, then a reply', [MOVED], {}, get, undefined, 1],
        ['ASK, then a reply', [ASK], {}, get, undefined, 1],
        ['MOVED, then an error', [MOVED], {}, push, WRONGTYPE, 2],
        ['redirects run out', [MOVED], { repeat: true }, get, exhausted, 3],
        ...(io ? [['TRYAGAIN, then a reply', [TRYAGAIN], {}, get, undefined, 1], ['pipeline, MOVED, then a reply', [MOVED], {}, (c) => c.pipeline().get('k').get('k').exec(), undefined, 0, 2]] : [['TRYAGAIN, which it does not follow', [TRYAGAIN], {}, get, TRYAGAIN(), 1]]),
      ]) {
        const fake = await startClusterFake({ replies: label.startsWith('pipeline') ? [MOVED, MOVED] : replies, ...options });
        for (const f of [fake.first, fake.second]) await seed(f.port);
        start(sampled ? {} : { OTEL_TRACES_SAMPLER: 'always_off' });
        const c = await clusters(fake.port);
        exporter.reset();
        try {
          const { records, error } = await captureRecords(() => call(io ? c.io : c.node));
          assert.equal(error !== undefined, want !== undefined, `${label}: ${error}`);
          assert.equal(records.length, want === undefined ? 0 : 1, `${label}: ${JSON.stringify(records.map((r) => r.msg))}`);
          const spans = exporter.getFinishedSpans().filter((s) => s.name === 'GET' || s.name === 'LPUSH');
          const failed = spans.filter((s) => s.status.code === 2);
          if (want !== undefined) {
            const [r] = records;
            assert.ok(typeof want === 'function' ? want(r.msg) : r.msg === want, `${label}: ${r.msg}`);
            assert.ok(!JSON.stringify(r).includes(SECRET));
            assert.equal(r['error.type'], want === WRONGTYPE ? 'WRONGTYPE' : want === TRYAGAIN() ? 'TRYAGAIN' : '_OTHER', label);
            assert.equal(r['exception.message'].startsWith(error.message.slice(0, 20)), true, label);
            if (sampled) assert.ok(failed.some((s) => s.spanContext().spanId === r.span_id), `${label}: in a failed span`);
          }
          if (!sampled) assert.equal(spans.length, 0);
          else if (io) assert.equal(failed.length, want === undefined ? 0 : 1, `${label}: one span, the final result`);
          else assert.equal(failed.length, attempts, `${label}: a span per attempt`);
        } finally {
          c.close();
          await fake.close();
          await helper.shutdown();
        }
      }
    });
  }
}

/** `SET str v` and `SET k v` on a fake, without a client. */
async function seed(port) {
  const socket = net.connect(port, '127.0.0.1');
  socket.write('*3\r\n$3\r\nSET\r\n$3\r\nstr\r\n$1\r\nv\r\n*3\r\n$3\r\nSET\r\n$1\r\nk\r\n$1\r\nv\r\n');
  await new Promise((resolve) => socket.once('data', resolve));
  socket.destroy();
}

test('A52 ioredis cluster pipelines: the redirects run out, and a pipeline that is never sent', async () => {
  const fake = await startClusterFake({ replies: [MOVED], repeat: true });
  start();
  const c = await clusters(fake.port);
  try {
    exporter.reset();
    let results;
    const { records } = await captureRecords(async () => (results = await c.io.pipeline().get('k').get('k').exec()));
    assert.ok(results.every(([err]) => err.message.startsWith('MOVED')), 'the application gets the replies');
    assert.deepEqual(records.map((r) => r['error.type']), ['MOVED', 'MOVED'], 'one per failed command, after the last attempt');
    assert.deepEqual(exporter.getFinishedSpans().filter((s) => s.name === 'GET').map((s) => s.status.code), [2, 2], 'one span each');
    const slots = await captureRecords(() => c.io.pipeline().mget('a', 'b').exec());
    assert.match(slots.error.message, /same slot/);
    assert.deepEqual(slots.records.map((r) => [r.msg, r['db.system.name'], r['error.type']]), [[slots.error.message, 'redis', '_OTHER']], 'no span, one record');
  } finally {
    c.close();
    await fake.close();
  }
});

test('A52 node-redis cluster MULTI and pipeline: one record for a failed call, in one of its spans', async () => {
  const failedCommands = '1 commands failed, see .replies and .errorIndexes for more information';
  for (const [label, replies, call, message, recorded, statuses] of [
    ['MULTI', [], (c) => c.multi().get('k').exec(), undefined, undefined, { GET: [0] }],
    ['MULTI, error reply', [], (c) => c.multi().get('k').lPush('str', SECRET).exec(), failedCommands, WRONGTYPE, { GET: [0], LPUSH: [2] }],
    ['pipeline', [], (c) => c.multi().get('k').execAsPipeline(), undefined, undefined, { GET: [0] }],
    ['pipeline, error reply', [], (c) => c.multi().lPush('str', SECRET).lPush('str', SECRET).execAsPipeline(), WRONGTYPE, WRONGTYPE, { LPUSH: [2, 2] }],
    // node-redis follows no redirect in a pipeline: the application gets it.
    ['pipeline, TRYAGAIN', [TRYAGAIN], (c) => c.multi().get('k').execAsPipeline(), TRYAGAIN(), TRYAGAIN(), { GET: [2] }],
  ]) {
    const fake = await startClusterFake({ replies });
    for (const f of [fake.first, fake.second]) await seed(f.port);
    start();
    const c = await clusters(fake.port);
    exporter.reset();
    try {
      const { records, error } = await captureRecords(() => call(c.node));
      assert.equal(error?.message, message, label);
      assert.deepEqual(records.map((r) => r.msg), recorded === undefined ? [] : [recorded], label);
      const spans = exporter.getFinishedSpans();
      for (const [name, want] of Object.entries(statuses)) assert.deepEqual(spans.filter((s) => s.name === name).map((s) => s.status.code), want, `${label}: ${name}`);
      if (recorded !== undefined) assert.ok(spans.some((s) => s.status.code === 2 && s.spanContext().spanId === records[0].span_id), label);
    } finally {
      c.close();
      await fake.close();
      await helper.shutdown();
    }
  }
});

test('A52: a cluster call that reaches no node has no span and one record; the questions about the topology write none', async () => {
  start();
  const IORedis = require('ioredis');
  const { createCluster } = require('redis');
  const fake = await startClusterFake({ slots: () => '-ERR no topology\r\n' });
  const io = new IORedis.Cluster([{ host: '127.0.0.1', port: fake.port }], { lazyConnect: true, enableOfflineQueue: false, clusterRetryStrategy: () => null });
  io.on('error', () => undefined);
  try {
    const topology = await captureRecords(() => io.connect());
    assert.ok(topology.error);
    assert.ok(exporter.getFinishedSpans().some((s) => s.name === 'CLUSTER' && s.status.code === 2), 'CLUSTER SLOTS failed');
    assert.deepEqual(topology.records, []);
    const closed = await captureRecords(() => io.get('k'));
    assert.deepEqual(closed.records.map((r) => r.msg), [closed.error.message]);
    assert.ok(!exporter.getFinishedSpans().some((s) => s.name === 'GET'));
    const node = createCluster({ rootNodes: [{ url: `redis://127.0.0.1:${fake.port}` }] });
    node.on('error', () => undefined);
    const never = await captureRecords(() => node.get('k')); // not connected: no node
    assert.equal(never.records.length, 1, String(never.error));
  } finally {
    io.disconnect();
    await fake.close();
  }
});

test('A52: an unhandled rejection of the application stays one', async () => {
  const fake = await startRespFake();
  start();
  const IORedis = require('ioredis');
  const { createClient } = require('redis');
  const io = new IORedis(fake.port, '127.0.0.1');
  const c = createClient({ url: fake.url });
  const unhandled = [];
  const listeners = process.listeners('unhandledRejection');
  process.removeAllListeners('unhandledRejection');
  process.on('unhandledRejection', (err) => unhandled.push(err.message));
  try {
    await c.connect();
    await io.set('s', 'v');
    await captureRecords(async () => {
      void io.lpush('s', 'x');
      void c.lPush('s', 'x');
      await new Promise((resolve) => setTimeout(resolve, 100));
    });
    assert.deepEqual(unhandled, [WRONGTYPE, WRONGTYPE]);
  } finally {
    process.removeAllListeners('unhandledRejection');
    for (const l of listeners) process.on('unhandledRejection', l);
    io.disconnect();
    c.destroy();
    await fake.close();
  }
});

test('A52: the cluster seams are there; disable() puts every method back', async () => {
  const IORedis = require('ioredis');
  const cluster = require('@redis/client/dist/lib/cluster/index.js').default.prototype;
  const clusterMulti = require('@redis/client/dist/lib/cluster/multi-command.js').default.prototype;
  const methods = () => [IORedis.Cluster.prototype.sendCommand, IORedis.Pipeline.prototype.exec, IORedis.Pipeline.prototype.sendCommand, cluster._execute, cluster._executeWithPolicies, clusterMulti.execAsPipeline];
  start();
  const patched = methods();
  assert.ok(patched.every((f) => typeof f === 'function'));
  await helper.shutdown();
  const plain = methods();
  patched.forEach((f, i) => assert.notEqual(f, plain[i], `method ${i} is patched while enabled`));
  start();
  await helper.shutdown();
  assert.deepEqual(methods(), plain, 'no wrapper is left');
  assert.equal(wrapMethod({}, 'x', (f) => f), undefined);
  assert.equal(extendDefinition([], () => true, () => []), false);
});

test('A52: a lost cluster seam is reported once: the contrib\'s definitions, and the methods of a node-redis release that should have them', () => {
  const reports = [];
  testing.reset();
  testing.setDiagnosticSink((line) => reports.push(line));
  const file = (name) => ({ name: `@redis/client/dist/lib/cluster/${name}` });
  const contrib = () => ({ _modules: [{ name: '@redis/client', files: [file('index.js'), file('multi-command.js')] }], _getPatchMultiCommandsExec: () => (f) => f });
  for (let i = 0; i < 2; i++) assert.equal(settleClusterCalls({ instrumentationV4_V5: { _modules: [{ name: 'other' }] } }, () => undefined), false);
  assert.equal(reports.length, 1);
  const load = (version, index, multi) => {
    const instance = contrib();
    assert.equal(settleClusterCalls({ instrumentationV4_V5: instance }, () => undefined), true);
    const [a, b] = instance._modules[0].files;
    a.patch({ default: index }, version);
    b.patch({ default: multi }, version);
  };
  const withMethods = (...names) => {
    class Cluster {}
    for (const name of names) Cluster.prototype[name] = () => undefined;
    return Cluster;
  };
  // The versions D16 lists as residuals, and complete ones.
  for (const version of ['1.6.1', '5.0.0', '5.1.0']) load(version, withMethods(), withMethods('execAsPipeline'));
  for (const version of ['5.1.1', '5.10.0', '6.1.0']) load(version, withMethods('_execute'), withMethods('execAsPipeline'));
  load('6.2.0', withMethods('_execute', '_executeWithPolicies'), withMethods('execAsPipeline'));
  assert.equal(reports.length, 1, reports.join('\n'));
  // Each loss is seen, also after the contrib's report; once per process.
  load('6.5.0', withMethods('_execute'), withMethods('execAsPipeline'));
  assert.equal(reports.length, 2);
  assert.match(reports[1], /@redis\/client 6\.5\.0 have no _executeWithPolicies/);
  load('7.0.0', withMethods(), withMethods());
  load('7.0.0', withMethods(), withMethods());
  assert.deepEqual(reports.slice(2).map((r) => /have no (\w+);/.exec(r)?.[1]), ['_execute', 'execAsPipeline'], 'one report does not hide another');
  for (const [index, multi] of [[withMethods('_executeWithPolicies'), withMethods('execAsPipeline')], [withMethods('_execute', '_executeWithPolicies'), withMethods()]]) {
    reports.length = 0;
    testing.reset();
    testing.setDiagnosticSink((line) => reports.push(line));
    load('7.0.0', index, multi);
    assert.equal(reports.length, 1);
  }
  assert.ok(isAtLeast(undefined, '5.0.0') && isAtLeast('5.10.0', '5.9.0') && !isAtLeast('5.1.0', '5.1.1'));
});

test('A52 redis 4 cluster: multi() works and has no spans; a single command is traced', async () => {
  const fake = await startShards(1, (_i, args) => ({ SET: '+OK\r\n', MULTI: '+OK\r\n', EXEC: '*1\r\n+OK\r\n', LPUSH: `-${WRONGTYPE}\r\n` })[String(args[0]).toUpperCase()]);
  const lines = [];
  start({}, () => testing.setDiagnosticSink((line) => lines.push(line)));
  const { createCluster } = require('redis-4');
  assert.match(require('redis-4/package.json').dependencies['@redis/client'], /^1\./);
  const c = createCluster({ rootNodes: [{ url: `redis://127.0.0.1:${fake.port}` }] });
  c.on('error', () => undefined);
  try {
    await c.connect();
    exporter.reset();
    const { records, error } = await captureRecords(async () => {
      assert.deepEqual(await c.multi().set('k', 'v').execAsPipeline(), ['OK']); // a TypeError with the contrib's patch
      await assert.rejects(c.multi().lPush('k', 'v').exec(true), /WRONGTYPE/);
    });
    assert.equal(error, undefined);
    assert.deepEqual([records.length, exporter.getFinishedSpans().length], [0, 0], 'not traced: D16');
    const single = await captureRecords(() => c.lPush('k', 'v'));
    assert.equal(single.records.length, 1);
    assert.deepEqual(exporter.getFinishedSpans().map((s) => s.name), ['LPUSH']);
    assert.ok(!lines.some((l) => l.includes('cluster classes')), 'a listed residual is not reported');
  } finally {
    await c.disconnect();
    await fake.close();
  }
});

test('A52 node-redis cluster: a command sent to every shard has one record, however late the others fail', async () => {
  const fake = await startShards(3, (index, args, socket) => {
    const name = String(args[0]).toUpperCase();
    if (!['FLUSHALL', 'DBSIZE', 'SCRIPT'].includes(name)) return undefined;
    if (name === 'SCRIPT' && index === 0) return '+OK\r\n'; // one_succeeded
    setTimeout(() => socket.write(`-NOPERM shard ${index}\r\n`), 20 * (index + 1));
    return '';
  });
  start();
  const { createCluster } = require('redis');
  const c = createCluster({ RESP: 2, rootNodes: [{ url: `redis://127.0.0.1:${fake.port}` }] });
  c.on('error', () => undefined);
  try {
    await c.connect();
    const settled = (call) => async () => {
      try {
        await call();
      } finally {
        await new Promise((resolve) => setTimeout(resolve, 120));
      }
    };
    for (const [name, call, want] of [['FLUSHALL', () => c.flushAll(), ['NOPERM shard 0']], ['DBSIZE', () => c.dbSize(), ['NOPERM shard 0']], ['SCRIPT', () => c.scriptKill(), []]]) {
      exporter.reset();
      const { records, error } = await captureRecords(settled(call));
      assert.deepEqual(records.map((r) => r.msg), want, name);
      assert.equal(error?.message, want[0], name);
      assert.equal(exporter.getFinishedSpans().filter((s) => s.name === name && s.status.code === 2).length, name === 'SCRIPT' ? 2 : 3, name);
    }
  } finally {
    c.destroy();
    await fake.close();
  }
});

test('A52 node-redis cluster: another client used in an event of the call writes its own record', async () => {
  const fake = await startShards(2, () => undefined);
  const other = await startRespFake();
  start();
  const { createClient, createCluster } = require('redis');
  const single = createClient({ url: other.url });
  const c = createCluster({ RESP: 2, rootNodes: [{ url: `redis://127.0.0.1:${fake.port}` }], minimizeConnections: true });
  const shard = await startShards(1, () => undefined);
  const cluster = createCluster({ RESP: 2, rootNodes: [{ url: `redis://127.0.0.1:${shard.port}` }] });
  for (const client of [single, cluster, c]) client.on('error', () => undefined);
  try {
    await single.connect();
    await single.set('s', 'v');
    await cluster.connect();
    await cluster.set('s', 'v');
    await c.connect();
    const inEvent = [];
    c.on('node-ready', () => inEvent.push(...[single, cluster].map((o) => o.lPush('s', 'x').catch((err) => err)))); // a node connects for the call below
    const { records, error } = await captureRecords(async () => {
      await c.set('k', 'v');
      await c.set('str', 'v');
      await Promise.all(inEvent);
      // Also after the call settled, in the context it left behind.
      await new Promise((resolve) => setTimeout(resolve, 20));
    });
    assert.equal(error, undefined);
    assert.ok(inEvent.length > 0, 'a node connected during a call');
    assert.deepEqual(records.map((r) => r.msg), inEvent.map(() => WRONGTYPE));
  } finally {
    c.destroy();
    single.destroy();
    cluster.destroy();
    await Promise.all([fake, other, shard].map((f) => f.close()));
  }
});

test('A52 node-redis multi().exec(true): every span ends once, on a client and on a cluster', async () => {
  const fake = await startShards(1, () => undefined);
  const lines = [];
  start({}, () => testing.setDiagnosticSink((line) => lines.push(line)));
  const { createClient, createCluster } = require('redis');
  const clients = [createClient({ RESP: 2, url: `redis://127.0.0.1:${fake.port}` }), createCluster({ RESP: 2, rootNodes: [{ url: `redis://127.0.0.1:${fake.port}` }] })];
  try {
    for (const c of clients) {
      c.on('error', () => undefined);
      await c.connect();
      await c.set('str', 'v');
      lines.length = 0;
      exporter.reset();
      await c.multi().set('k', 'v').get('k').exec(true);
      const failed = await captureRecords(() => c.multi().set('k', 'v').lPush('str', SECRET).exec(true));
      assert.equal(failed.records.length, 1);
      assert.deepEqual(exporter.getFinishedSpans().map((s) => [s.name, s.status.code]), [['SET', 0], ['GET', 0], ['SET', 2], ['LPUSH', 2]]);
      assert.deepEqual(await c.multi().execAsPipeline(), []);
      assert.deepEqual(await c.multi().exec(true), []);
      assert.deepEqual(lines, [], 'the SDK and the contrib have nothing to say, also about an empty one');
    }
    // A MULTI that is used again: the spans of its new commands end.
    const multi = clients[0].multi().set('k', 'v');
    await multi.execAsPipeline();
    exporter.reset();
    await multi.get('k').execAsPipeline();
    assert.deepEqual(exporter.getFinishedSpans().map((s) => s.name), ['GET']);
    assert.deepEqual(lines, []);
  } finally {
    for (const c of clients) c.destroy();
    await fake.close();
  }
});

test('A52: the record of a cluster call without a span is in the trace of the caller', async () => {
  start();
  const IORedis = require('ioredis');
  const { createCluster } = require('redis');
  const io = () => {
    const c = new IORedis.Cluster([{ host: '127.0.0.1', port: 1 }], { clusterRetryStrategy: () => null });
    c.on('error', () => undefined);
    return c;
  };
  const node = createCluster({ rootNodes: [{ url: 'redis://127.0.0.1:1' }] });
  node.on('error', () => undefined);
  for (const [label, client, call] of [['ioredis', io, (c) => c.get('k')], ['ioredis pipeline', io, (c) => c.pipeline().get('k').exec()], ['node-redis', () => node, (c) => c.get('k')]]) {
    const c = client(); // it connects in this context, not in the caller's
    const parent = trace.getTracer('t').startSpan('request');
    const { records, error } = await captureRecords(() => context.with(trace.setSpan(context.active(), parent), () => call(c)));
    assert.ok(error, label);
    assert.deepEqual(records.map((r) => [r.trace_id, r.span_id]), [[parent.spanContext().traceId, parent.spanContext().spanId]], label);
  }
});

test('A52 ioredis: a command that is sent after its call, and one ioredis recovers, end with their result', async () => {
  let fieldset = 'ok';
  let moved = 0;
  const fake = await startShards(1, (_i, args) => {
    const name = String(args[0]).toUpperCase();
    if (name !== 'HIMPORT') return undefined;
    if (String(args[1]).toUpperCase() === 'PREPARE') return '+OK\r\n';
    if (moved > 0) return moved--, `-MOVED 12182 127.0.0.1:${fake.port}\r\n`;
    if (fieldset === 'missing') return (fieldset = 'ok'), '-ERR no such fieldset\r\n';
    return fieldset === 'broken' ? `-${WRONGTYPE}\r\n` : ':1\r\n';
  });
  start();
  const IORedis = require('ioredis');
  const options = { himportFieldsets: [{ name: 'f', fields: ['a'] }] };
  const clients = [];
  try {
    for (const cluster of [false, true]) {
      const c = cluster ? new IORedis.Cluster([{ host: '127.0.0.1', port: fake.port }], options) : new IORedis(fake.port, '127.0.0.1', options);
      clients.push(c);
      c.on('error', () => undefined);
      await new Promise((resolve) => c.once('ready', resolve));
      const one = () => c.call('HIMPORT', 'SET', 'k', 'f', 'v');
      const piped = async () => {
        for (const [err] of await c.pipeline().call('HIMPORT', 'SET', 'k', 'f', 'v').exec()) if (err) throw err;
      };
      for (const [label, call, before, want] of [
        ['recovered', one, () => (fieldset = 'missing'), undefined],
        ['failed', one, () => (fieldset = 'broken'), WRONGTYPE],
        ['pipeline', piped, () => (fieldset = 'ok'), undefined],
        ...(cluster ? [['pipeline, MOVED', piped, () => (moved = 1), undefined], ['pipeline, MOVED and failed', piped, () => ((moved = 1), (fieldset = 'broken')), WRONGTYPE]] : []),
      ]) {
        fieldset = 'ok';
        before();
        exporter.reset();
        const { records, error } = await captureRecords(call);
        assert.equal(error?.message, want, `${label}, cluster ${cluster}`);
        assert.deepEqual(records.map((r) => r.msg), want === undefined ? [] : [want], `${label}, cluster ${cluster}`);
        const spans = exporter.getFinishedSpans().filter((s) => /SET/i.test(s.attributes['db.query.text'] ?? '') || s.status.code === 2);
        assert.equal(spans.filter((s) => s.status.code === 2).length, want === undefined ? 0 : 1, `${label}, cluster ${cluster}`);
      }
    }
  } finally {
    for (const c of clients) c.disconnect();
    await fake.close();
  }
});

test('A52 ioredis: a command that waited for its fieldset and is then recovered is one successful span', async () => {
  // The first SET makes ioredis prepare the fieldset again; the second, sent meanwhile, waits, is resumed and recovered too.
  const replies = ['-ERR no such fieldset\r\n', ':1\r\n', '-ERR no such fieldset\r\n', ':1\r\n'];
  let prepared = 0;
  let second;
  const fake = await startRespFake({
    script: (args, socket) => {
      if (String(args[0]).toUpperCase() !== 'HIMPORT') return undefined;
      if (String(args[1]).toUpperCase() !== 'PREPARE') return replies.shift();
      if (++prepared !== 2) return '+OK\r\n';
      second = io.call('HIMPORT', 'SET', 'k', 'f', 'v');
      setTimeout(() => socket.write('+OK\r\n'), 20);
      return '';
    },
  });
  start();
  const IORedis = require('ioredis');
  const io = new IORedis(fake.port, '127.0.0.1', { himportFieldsets: [{ name: 'f', fields: ['a'] }] });
  try {
    await new Promise((resolve) => io.once('ready', resolve));
    exporter.reset();
    const { records, error } = await captureRecords(async () => {
      await io.call('HIMPORT', 'SET', 'k', 'f', 'v');
      await second;
    });
    assert.equal(error, undefined);
    assert.deepEqual(replies, []);
    assert.deepEqual(records, []);
    assert.ok(exporter.getFinishedSpans().every((s) => s.status.code === 0));
  } finally {
    io.disconnect();
    await fake.close();
  }
});

test('A52 ioredis cluster pipelines: the records have the errors the application gets, each once', async () => {
  const closed = /^(?:Connection is closed\.|None of startup nodes is available)$/;
  const tryagain = `-${TRYAGAIN()}\r\n`;
  const single = (c) => c.pipeline().get('k').get('k').exec();
  const multi = (c) => c.multi().get('k').lpush('str', SECRET).exec();
  /** [label, the first replies to GET, before the call, the call, whether to disconnect while it waits, the failed spans, the records] */
  const cases = [
    ['right after disconnect()', [], (c) => c.disconnect(), single, false, 0, 1],
    ['later after disconnect()', [], (c) => (c.disconnect(), new Promise((resolve) => c.once('end', resolve))), single, false, 0, 1],
    ['MULTI after disconnect()', [], (c) => c.disconnect(), multi, false, 0, 1],
    ['TRYAGAIN, then disconnect()', [tryagain, tryagain], () => undefined, single, true, 2, 2],
    ['mixed, TRYAGAIN, then disconnect()', [undefined, tryagain], () => undefined, single, true, 1, 1],
    ['mixed', [], () => undefined, (c) => c.pipeline().get('k').lpush('str', SECRET).get('k').lpush('str', SECRET).exec(), false, 2, 2],
    ['success', [], () => undefined, single, false, 0, 0],
    ['empty', [], () => undefined, (c) => c.pipeline().exec(), false, 0, 0],
  ];
  const IORedis = require('ioredis');
  for (const sampled of [true, false]) {
    for (const [label, replies, before, call, disconnect, failed, count] of cases) {
      const queue = [...replies];
      // One node: ioredis stays in its "close" state, where calls wait, when another one never connected.
      const fake = await startShards(1, (_i, args) => (String(args[0]).toUpperCase() === 'GET' ? queue.shift() : undefined));
      await seed(fake.port);
      start(sampled ? {} : { OTEL_TRACES_SAMPLER: 'always_off' });
      const c = new IORedis.Cluster([{ host: '127.0.0.1', port: fake.port }], { retryDelayOnTryAgain: 200, clusterRetryStrategy: () => null });
      c.on('error', () => undefined);
      try {
        await new Promise((resolve) => c.once('ready', resolve));
        await before(c);
        exporter.reset();
        const parent = trace.getTracer('t').startSpan('request');
        let results;
        const { records, error } = await captureRecords(async () => {
          if (disconnect) setTimeout(() => c.disconnect(), 20);
          results = await context.with(trace.setSpan(context.active(), parent), () => call(c));
        });
        // A MULTI rejects with the error of its EXEC.
        assert.equal(error !== undefined, label.startsWith('MULTI'), label);
        const errors = error === undefined ? results.flatMap(([err]) => (err ? [err.message] : [])) : [error.message];
        assert.equal(errors.length > 0, count > 0, `${label}: ${errors}`);
        assert.equal(records.length, count, `${label}: ${records.map((r) => r.msg)}`);
        for (const r of records) {
          assert.ok(errors.includes(r.msg), `${label}: ${r.msg} is not what the application got: ${errors}`);
          assert.equal(r.trace_id, parent.spanContext().traceId, `${label}: in the caller's trace`);
          if (/disconnect/.test(label)) assert.match(r.msg, closed, label);
        }
        const spans = exporter.getFinishedSpans().filter((s) => s.status.code === 2 && s.name !== 'CLUSTER');
        assert.equal(spans.length, sampled ? failed : 0, label);
        if (sampled && failed > 0) assert.deepEqual(records.map((r) => r.span_id).sort(), spans.map((s) => s.spanContext().spanId).sort(), `${label}: one record per failed span`);
      } finally {
        c.disconnect();
        await fake.close();
        await helper.shutdown();
      }
    }
  }
  // The ASKING ioredis adds to a redirected pipeline fails: its span ends, and the results still match the commands.
  const asks = [1, 1];
  const ask = await startShards(1, (_i, args) => {
    const name = String(args[0]).toUpperCase();
    if (name === 'ASKING') return '-ERR no asking\r\n';
    return name === 'GET' && asks.pop() ? `-ASK 12182 127.0.0.1:${ask.port}\r\n` : undefined;
  });
  await seed(ask.port);
  start();
  const asking = new IORedis.Cluster([{ host: '127.0.0.1', port: ask.port }]);
  asking.on('error', () => undefined);
  try {
    await new Promise((resolve) => asking.once('ready', resolve));
    exporter.reset();
    let results;
    const { records } = await captureRecords(async () => (results = await asking.pipeline().get('k').get('k').exec()));
    assert.deepEqual(results, [[null, 'v'], [null, 'v']]);
    assert.deepEqual(records, []);
    const spans = exporter.getFinishedSpans().filter((s) => /^(?:GET|ASKING)$/i.test(s.name)).map((s) => [s.name, s.status.code]).sort();
    assert.deepEqual(spans, [['ASKING', 2], ['ASKING', 2], ['GET', 0], ['GET', 0]]);
  } finally {
    asking.disconnect();
    await ask.close();
    await helper.shutdown();
  }
  // enableAutoPipelining: the calls of one tick are one pipeline.
  const fake = await startShards(1, () => undefined);
  start();
  const auto = new IORedis.Cluster([{ host: '127.0.0.1', port: fake.port }], { enableAutoPipelining: true, clusterRetryStrategy: () => null });
  auto.on('error', () => undefined);
  try {
    await new Promise((resolve) => auto.once('ready', resolve));
    auto.disconnect();
    await new Promise((resolve) => auto.once('end', resolve));
    const { records, error } = await captureRecords(() => auto.get('k'));
    assert.match(error?.message, closed);
    assert.deepEqual(records.map((r) => r.msg), [error.message]);
  } finally {
    auto.disconnect();
    await fake.close();
    await helper.shutdown();
  }
  // A result the helper cannot read: the call goes on, with one report.
  const lines = [];
  testing.reset();
  testing.setDiagnosticSink((line) => lines.push(line));
  assert.deepEqual(pipelineErrors([[null, 1], ['e']]), [null, 'e']);
  for (let i = 0; i < 2; i++) assert.deepEqual(pipelineErrors(undefined), []);
  assert.equal(lines.length, 1);
  assert.match(lines[0], /could not be read.*TypeError/);
});

test('A52 ioredis cluster: a pipeline that rejects after a redirect has one record, with its own error', async () => {
  const slot = createRequire(require.resolve('ioredis'))('cluster-key-slot')('k');
  const reply = (port) => `MOVED ${slot} 127.0.0.1:${port}`;
  const fake = await startClusterFake({ replies: [reply, reply] });
  start();
  const c = await clusters(fake.port);
  exporter.reset();
  try {
    // The keys are in two slots; the redirect moves one of them.
    const { records, error } = await captureRecords(() => c.io.pipeline().get('k').get('str').exec());
    assert.match(error?.message, /same slots allocation group/);
    assert.deepEqual(records.map((r) => r.msg), [error.message]);
    const spans = exporter.getFinishedSpans().filter((s) => s.name === 'GET');
    assert.deepEqual(spans.map((s) => s.status.code), [2, 2]);
    assert.ok(spans.some((s) => s.spanContext().spanId === records[0].span_id));
  } finally {
    c.close();
    await fake.close();
  }
});

test('A52 ioredis: the look at the stack never reaches the call, and leaves Error as it was', async () => {
  const fake = await startRespFake({ script: (args) => (String(args[0]).toUpperCase() === 'INFO' ? "-NOPERM no permissions to run the 'info' command\r\n" : undefined) });
  start();
  const IORedis = require('ioredis');
  const io = new IORedis(fake.port, '127.0.0.1', { enableReadyCheck: false });
  io.on('error', () => undefined);
  const { prepareStackTrace, stackTraceLimit } = Error;
  try {
    await io.ping();
    for (const prepare of [() => { throw new Error('formatter'); }, (_err, frames) => frames, () => ({ toString() { throw new Error('text'); } }), undefined]) {
      for (const limit of [10, 0]) {
        let call;
        const { records } = await captureRecords(async () => {
          Object.assign(Error, { prepareStackTrace: prepare, stackTraceLimit: limit });
          try {
            call = io.info();
            assert.equal(Error.stackTraceLimit, limit);
          } finally {
            Object.assign(Error, { prepareStackTrace, stackTraceLimit });
          }
          await assert.rejects(call, /NOPERM/);
        });
        assert.equal(records.length, 1, 'the application\'s INFO');
      }
    }
    // ioredis's own INFO is known with a limit of 0 too.
    Error.stackTraceLimit = 0;
    const checked = new IORedis(fake.port, '127.0.0.1', { lazyConnect: true });
    checked.on('error', () => undefined);
    const { records } = await captureRecords(() => checked.connect());
    checked.disconnect();
    assert.deepEqual(records, []);
  } finally {
    Object.assign(Error, { prepareStackTrace, stackTraceLimit });
    io.disconnect();
    await fake.close();
  }
});

test('A52: the seam of a MULTI or pipeline: one record per error and batch; a contrib without it is reported once', () => {
  testing.reset();
  const reports = [];
  testing.setDiagnosticSink((line) => reports.push(line));
  assert.equal(watchBatches(childrenForTests(instrumentation).find((c) => c.instrumentationName === '@opentelemetry/instrumentation-redis')), true, 'instrumentation-redis still has _endSpansWithRedisReplies');
  assert.deepEqual([watchBatches({}), watchBatches({ instrumentationV4_V5: {} })], [false, false]);
  assert.equal(reports.length, 1);
});

test('an AbortError of node-redis is a cancellation, one of ioredis is not asked about', () => {
  class AbortError extends Error {}
  assert.equal(nodeRedisAborted(new AbortError('x')), true);
  assert.equal(nodeRedisAborted(new Error('x')), false);
  assert.equal(nodeRedisAborted('x'), false);
});

const VECTORS = [
  [WRONGTYPE, WRONGTYPE],
  ["READONLY You can't write against a read only replica.", "READONLY You can't write against a read only replica."],
  ["ERR unknown command 'FOO', with args beginning with: 's3' 'it's' ", "ERR unknown command 'FOO', with args beginning with: ?"],
  ['ERR unknown command `FOO`, with args beginning with: `s3`, `x`, ', 'ERR unknown command `FOO`, with args beginning with: ?'],
  ["ERR unknown command 'AUTH s3', with args beginning with: ", "ERR unknown command '?', with args beginning with: ?"],
  ["ERR unknown subcommand 's3'. Try CONFIG HELP.", "ERR unknown subcommand '?'. Try CONFIG HELP."],
  ["ERR wrong number of arguments for 'config|set' command", "ERR wrong number of arguments for 'config|set' command"],
  ["NOPERM User bob has no permissions to run the 'get' command", "NOPERM User bob has no permissions to run the 'get' command"],
  ["ERR option 'x' command y's3'", "ERR option '?'"],
  ["ERR Error in ACL SETUSER modifier '>s3's3': Syntax error", "ERR Error in ACL SETUSER modifier '?': Syntax error"],
  ["NOGROUP No such key 's3' or consumer group 's3' in XREADGROUP with GROUP option", "NOGROUP No such key '?' in XREADGROUP with GROUP option"],
  ['redis: can\'t parse int reply: "s3"', 'redis: can\'t parse int reply: "?"'],
  ["ERR modifier 's3 without an end", "ERR modifier '?'"],
  ["Protocol Error: b's3 s3'", "Protocol Error: b'?'"],
  ['ERR Unknown option given: s3', 'ERR Unknown option given: ?'],
  ['ERR Syntax error at offset 4 near s3 s3', 'ERR Syntax error at offset 4 near ?'],
  ['ERR Unknown node s3', 'ERR Unknown node ?'],
  ['', ''],
];

test('A52: the text of a record has nothing the server quotes, and is bounded', () => {
  for (const [text, want] of VECTORS) assert.equal(safeRedisText(text), want);
  const long = safeRedisText(`ERR ${'é'.repeat(100_000)}`);
  assert.ok(long.length === MAX_TEXT + CUT_MARKER.length && long.endsWith(`é${CUT_MARKER}`));
  assert.equal(safeRedisText(`ERR modifier '${'s3'.repeat(100_000)}'`), `ERR modifier '?'${CUT_MARKER}`);
  for (const limit of [MAX_TEXT, MAX_SCAN]) assert.ok(!safeRedisText(`${'a'.repeat(limit - 25)} https://user:s3cr3tpassword@example.com/`).includes('s3cr3t'));
});
