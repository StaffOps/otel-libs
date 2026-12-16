'use strict';

const assert = require('node:assert/strict');
const { test } = require('node:test');
const { SpanKind, SpanStatusCode } = require('@opentelemetry/api');

const { CONSUMER_GROUP } = require('../lib/messaging');
const { buildOrder } = require('../lib/scenarios');
const { DRIVE_GRACE_MS, FLUSH_TIMEOUT_MS, MAX_IN_FLIGHT, createWorker, rootCause } = require('../worker/service');

/** A span double recording what the worker sets. */
function fakeSpan(name, options) {
  return {
    name,
    options,
    attrs: {},
    status: undefined,
    ended: false,
    setAttribute(key, value) { this.attrs[key] = value; },
    setStatus(status) { this.status = status; },
    end() { this.ended = true; },
  };
}

function harness(overrides = {}) {
  const spans = [];
  const logs = [];
  const fetchCalls = [];
  const redisCalls = [];
  const level = (lvl) => (fields, msg) => logs.push({ lvl, fields, msg });
  const redis = {
    streamExists: true,
    groups: [{ name: CONSUMER_GROUP }],
    replies: [],
    async exists(key) { redisCalls.push(['exists', key]); return this.streamExists ? 1 : 0; },
    async xInfoGroups(key) { redisCalls.push(['xInfoGroups', key]); return this.groups; },
    async xGroupCreate(...args) { redisCalls.push(['xGroupCreate', ...args]); if (this.createError) throw this.createError; },
    async xReadGroup(...args) {
      redisCalls.push(['xReadGroup', ...args]);
      const next = this.replies.shift();
      if (next instanceof Error) throw next;
      return next ?? null;
    },
    async xAck(...args) { redisCalls.push(['xAck', ...args]); },
  };
  const deps = {
    tracer: {
      startActiveSpan(name, options, parent, fn) {
        const span = fakeSpan(name, options);
        span.parent = parent;
        spans.push(span);
        return fn(span);
      },
    },
    startRootSpan: async (name, fn, options) => {
      const span = fakeSpan(name, options);
      spans.push(span);
      try {
        return await fn(span);
      } finally {
        span.ended = true;
      }
    },
    log: { info: level('info'), warn: level('warn'), error: level('error') },
    fetch: async (url, init) => {
      fetchCalls.push({ url, init });
      return { status: 201, arrayBuffer: async () => new ArrayBuffer(0) };
    },
    redis,
    stream: 'demo:node:orders',
    consumer: 'c1',
    redisAddr: { host: 'demo-redis', port: 6379 },
    apiBase: 'http://api:8080',
    intervalMs: 20,
    pollMs: 5,
    pause: async () => {},
    ...overrides,
  };
  return { deps, spans, logs, fetchCalls, redis, redisCalls, worker: createWorker(deps) };
}

test('drive: 2xx is ok, the order of the cycle in a root span demo.drive', async () => {
  const h = harness();
  await h.worker.drive(1);
  assert.equal(h.fetchCalls[0].url, 'http://api:8080/orders');
  assert.equal(h.fetchCalls[0].init.method, 'POST');
  assert.equal(JSON.parse(h.fetchCalls[0].init.body).scenario, 'ok');
  assert.equal(h.spans[0].name, 'demo.drive');
  assert.deepEqual(h.spans[0].options.attributes, { 'demo.scenario': 'ok' });
  assert.equal(h.spans[0].attrs['demo.outcome'], 'ok');
  assert.equal(h.logs.length, 0);
});

test('drive: a non-2xx answer marks the span with the status and logs one WARN', async () => {
  const h = harness({ fetch: async () => ({ status: 422, arrayBuffer: async () => new ArrayBuffer(0) }) });
  await h.worker.drive(3);
  assert.equal(h.spans[0].status.code, SpanStatusCode.ERROR);
  assert.equal(h.spans[0].attrs['error.type'], '422');
  assert.equal(h.spans[0].attrs['demo.outcome'], 'error');
  assert.deepEqual(h.logs, [{ lvl: 'warn', fields: { 'http.response.status_code': 422 }, msg: 'order request failed' }]);
});

test('drive: no answer marks the span with the root cause type', async () => {
  class SocketError extends Error {}
  SocketError.prototype.name = 'SocketError';
  const h = harness({ fetch: async () => { throw new TypeError('fetch failed', { cause: new SocketError('closed') }); } });
  await h.worker.drive(1);
  assert.equal(h.spans[0].attrs['error.type'], 'SocketError');
  assert.deepEqual(h.logs[0].fields, { 'error.type': 'SocketError' });
});

test('rootCause follows the cause chain, bounded', () => {
  const inner = new RangeError('x');
  assert.equal(rootCause(new Error('a', { cause: new Error('b', { cause: inner }) })), inner);
  assert.equal(rootCause('text'), 'text');
  const loop = new Error('loop');
  loop.cause = loop;
  assert.equal(rootCause(loop), loop);
});

/** Resolves once `predicate()` is true; fails after `ms` (polls every 5 ms). */
async function until(predicate, ms = 2_000) {
  const end = Date.now() + ms;
  while (!predicate()) {
    if (Date.now() > end) assert.fail('condition not met within the deadline');
    await new Promise((resolve) => setTimeout(resolve, 5));
  }
}

test('startDriving: first drive at once, then one per tick without waiting for a slow drive (DE19 (a))', async () => {
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  const seen = [];
  const h = harness({
    fetch: async (_url, init) => {
      seen.push(JSON.parse(init.body).order_id);
      if (seen.length === 1) await gate; // the first request hangs
      return { status: 201, arrayBuffer: async () => new ArrayBuffer(0) };
    },
  });
  h.worker.startDriving();
  try {
    // Polled with a 2 s deadline, not fixed sleeps: a loaded machine delays timers (MX19 review).
    await until(() => seen.length >= 1);
    assert.equal(seen[0], buildOrder(1).order_id, 'first drive at t0, before any tick');
    await until(() => seen.length >= 3);
    assert.ok(h.worker.inFlight() >= 1, `ticks went on behind a hanging drive: ${seen}`);
  } finally {
    release();
    await h.worker.stop();
  }
  assert.equal(h.worker.inFlight(), 0);
  const after = seen.length;
  await new Promise((resolve) => setTimeout(resolve, 50));
  assert.equal(seen.length, after, 'no drive after stop');
});

test('stop waits for the drives in flight, not cancelled, bounded (DE19 (b))', async () => {
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  const h = harness({
    intervalMs: 60_000,
    fetch: async () => { await gate; return { status: 201, arrayBuffer: async () => new ArrayBuffer(0) }; },
  });
  h.worker.startDriving();
  const stopped = h.worker.stop(5_000);
  let done = false;
  stopped.then(() => { done = true; });
  await new Promise((resolve) => setTimeout(resolve, 20));
  assert.equal(done, false, 'stop returned before the drive ended');
  release();
  await stopped;
  assert.equal(h.spans[0].attrs['demo.outcome'], 'ok', 'the drive in flight ends normally');

  const hang = harness({ intervalMs: 60_000, fetch: () => new Promise(() => {}) });
  hang.worker.startDriving();
  const began = Date.now();
  await hang.worker.stop(30);
  assert.ok(Date.now() - began < 1_000, 'a hanging drive is waited for at most maxMs');
  await harness().worker.stop(); // nothing in flight: returns at once
});

test('a drive that rejects is logged and does not stop the driver', async () => {
  const h = harness({ intervalMs: 60_000, startRootSpan: async () => { throw new RangeError('boom'); } });
  h.worker.startDriving();
  await h.worker.stop();
  assert.deepEqual(h.logs[0], { lvl: 'warn', fields: { 'error.type': 'RangeError' }, msg: 'drive cycle failed' });
});

test('ensureGroup: an existing group costs no create; a missing one is created; BUSYGROUP is fine', async () => {
  const h = harness();
  await h.worker.ensureGroup();
  assert.deepEqual(h.redisCalls.map((c) => c[0]), ['exists', 'xInfoGroups']);

  h.redis.groups = [];
  await h.worker.ensureGroup();
  assert.deepEqual(h.redisCalls.at(-1), ['xGroupCreate', 'demo:node:orders', CONSUMER_GROUP, '$', { MKSTREAM: true }]);

  h.redis.streamExists = false;
  h.redis.createError = new Error('BUSYGROUP Consumer Group name already exists');
  await h.worker.ensureGroup();
  h.redis.createError = new Error('READONLY');
  await assert.rejects(h.worker.ensureGroup(), /READONLY/);
});

test('pollOnce: each message in a CONSUMER span with its record and XACK inside', async () => {
  const h = harness();
  h.redis.replies.push([{ messages: [{ id: '1-0', message: { order_id: 'ok-1', scenario: 'ok' } }, { id: '2-0' }] }]);
  await h.worker.pollOnce();
  assert.equal(h.spans.length, 2);
  assert.equal(h.spans[0].name, 'process demo:node:orders');
  assert.equal(h.spans[0].options.kind, SpanKind.CONSUMER);
  assert.ok(h.spans.every((s) => s.ended));
  assert.deepEqual(h.logs[0].fields, { 'order.id': 'ok-1', 'demo.scenario': 'ok' });
  assert.deepEqual(h.logs[1].fields, { 'order.id': '', 'demo.scenario': '' });
  assert.deepEqual(h.redisCalls.filter((c) => c[0] === 'xAck').map((c) => c[3]), ['1-0', '2-0']);
  const read = h.redisCalls.find((c) => c[0] === 'xReadGroup');
  assert.deepEqual(read.slice(1), [CONSUMER_GROUP, 'c1', { key: 'demo:node:orders', id: '>' }, { COUNT: 10 }]);
});

test('pollOnce: a failed read is one WARN; NOGROUP recreates the group', async () => {
  const h = harness();
  h.redis.replies.push(new Error('NOGROUP No such key'), new Error('ECONNRESET'));
  h.redis.groups = [];
  await h.worker.pollOnce();
  assert.ok(h.redisCalls.some((c) => c[0] === 'xGroupCreate'));
  await h.worker.pollOnce();
  assert.equal(h.logs.filter((l) => l.msg === 'queue poll failed').length, 2);
  await h.worker.pollOnce(); // empty poll: nothing
  assert.equal(h.spans.length, 0);
});

test('consumeLoop polls until stop', async () => {
  let polls = 0;
  const h = harness();
  const read = h.redis.xReadGroup.bind(h.redis);
  h.redis.xReadGroup = async (...args) => {
    polls += 1;
    if (polls === 3) h.worker.stop();
    return read(...args);
  };
  await h.worker.consumeLoop();
  assert.equal(polls, 3);
});

test('waitForApi: probes /health untraced until 200, one INFO line; false once stopping', async () => {
  const statuses = [503, 503, 200];
  const h = harness({
    fetch: async (url) => {
      assert.equal(url, 'http://api:8080/health');
      return { status: statuses.shift(), arrayBuffer: async () => new ArrayBuffer(0) };
    },
  });
  assert.equal(await h.worker.waitForApi(1), true);
  assert.deepEqual(h.logs.map((l) => l.msg), ['waiting for the api to be ready']);

  const s = harness({ fetch: async () => ({ status: 503, arrayBuffer: async () => new ArrayBuffer(0) }) });
  await s.worker.stop();
  assert.equal(await s.worker.waitForApi(1), false);
});

test('startDriving skips ticks at the in-flight cap, one warning per minute at most', async () => {
  let clock = 1_000;
  const h = harness({ maxInFlight: 2, intervalMs: 5, now: () => clock, fetch: () => new Promise(() => {}) });
  h.worker.startDriving();
  await new Promise((resolve) => setTimeout(resolve, 60));
  assert.equal(h.worker.inFlight(), 2);
  assert.equal(h.fetchCalls.length, 0); // the hanging fake records nothing; the count is the in-flight set
  const skips = () => h.logs.filter((l) => l.msg === 'drive skipped: too many drives in flight');
  assert.equal(skips().length, 1);
  assert.equal(skips()[0].fields['demo.drives_in_flight'], 2);
  clock += 60_000;
  await new Promise((resolve) => setTimeout(resolve, 20));
  assert.equal(skips().length, 2);
  assert.ok(skips()[1].fields['demo.ticks_skipped'] >= 1);
  await new Promise((resolve) => setTimeout(resolve, 20)); // more skips after the second warning
  await h.worker.stop(10);
  assert.equal(skips().length, 3, 'one final report at stop');
  assert.ok(skips()[2].fields['demo.ticks_skipped'] >= 1);
});

test('shutdown budget: drive grace + flush stay below the 15 s pod grace (demo.sh)', async () => {
  assert.equal(DRIVE_GRACE_MS, 8_000); // shared by the four demos (test_demo_apps.py ShutdownBudget)
  assert.ok(DRIVE_GRACE_MS + FLUSH_TIMEOUT_MS < 15_000);
  // MQ-D25 item 5: the consumers stop during the drive grace; the messaging flush and close
  // calls get 1.5 s together, then the telemetry flush; all inside the pod grace.
  const plan = require('../lib/shutdown-plan');
  const { stepsBudget } = require('../lib/bounds');
  const steps = (names) => ({ closeSteps: (t) => Object.values(t).map((ms, i) => ({ name: `${names}-${i}`, timeoutMs: ms, run: async () => {} })) });
  const worker = plan.workerCloseSteps({ kafkaConsumer: steps('k'), rabbitConsumer: steps('g'), rabbitSession: steps('r') });
  assert.equal(stepsBudget(worker), plan.MESSAGING_CLOSE_BUDGET_MS);
  assert.equal(plan.MESSAGING_CLOSE_BUDGET_MS, 1_500);
  // + the Redis close step (0.3 s).
  assert.equal(plan.STORE_CLOSE_MS, 300);
  assert.ok(DRIVE_GRACE_MS + plan.MESSAGING_CLOSE_BUDGET_MS + plan.STORE_CLOSE_MS + FLUSH_TIMEOUT_MS < plan.POD_GRACE_MS);
  const redisStep = plan.storeCloseStep('redis-close', async () => {});
  assert.deepEqual([redisStep.name, redisStep.timeoutMs], ['redis-close', plan.STORE_CLOSE_MS]);
  // The api's own term: server close, then the messaging flush and close, then the telemetry flush.
  const api = plan.apiCloseSteps({ rabbitPublisher: { flush: async () => {} }, kafkaProducer: { disconnect: async () => {} }, rabbitSession: steps('r') });
  assert.equal(stepsBudget(api), plan.MESSAGING_CLOSE_BUDGET_MS);
  assert.ok(plan.API_SERVER_CLOSE_MS + plan.STORE_CLOSE_MS + plan.MESSAGING_CLOSE_BUDGET_MS + plan.API_SETTLE_MS
    + plan.API_TELEMETRY_FLUSH_MS < plan.POD_GRACE_MS);
  // The backend: server 4 s, PostgreSQL pool end 0.3 s, MongoDB close 1 s, telemetry 5 s.
  assert.ok(plan.API_SERVER_CLOSE_MS + plan.STORE_CLOSE_MS + plan.MONGO_CLOSE_MS + FLUSH_TIMEOUT_MS < plan.POD_GRACE_MS);
  assert.equal(MAX_IN_FLIGHT, 32);
  // stop() without an argument waits at most the drive grace
  const timers = { setInterval, clearInterval, clearTimeout, setTimeout: (fn, ms) => { timers.ms = ms; return setTimeout(fn, 0); } };
  const h = harness({ intervalMs: 60_000, timers, fetch: () => new Promise(() => {}) });
  h.worker.startDriving();
  await h.worker.stop();
  assert.equal(timers.ms, DRIVE_GRACE_MS);
});
