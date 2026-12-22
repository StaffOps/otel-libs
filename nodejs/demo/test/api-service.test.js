'use strict';

const assert = require('node:assert/strict');
const { after, test } = require('node:test');
const { SpanKind, SpanStatusCode } = require('@opentelemetry/api');

const { createApi } = require('../api/service');

const servers = [];
after(() => { for (const s of servers) s.close(); });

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

/** The api on an ephemeral port with fakes; `call(method, path, body)` answers `{status, body}`. */
async function harness(overrides = {}) {
  const spans = [];
  const logs = [];
  const redisCalls = [];
  const level = (lvl) => (fields, msg) => logs.push({ lvl, fields, msg });
  const redis = {
    isReady: true,
    cache: {},
    async get(key) { redisCalls.push(['get', key]); if (this.getError) throw this.getError; return this.cache[key] ?? null; },
    async set(key, value, options) { redisCalls.push(['set', key, value, options]); this.cache[key] = value; },
    async xAdd(...args) { redisCalls.push(['xAdd', ...args]); if (this.xAddError) throw this.xAddError; return '1-0'; },
  };
  /** The helper's withSpan as the unit tests need it: rethrows after recording. */
  const withSpan = async (name, fn, options) => {
    const span = fakeSpan(name, options);
    spans.push(span);
    try {
      return await fn(span);
    } catch (err) {
      span.thrown = err;
      throw err;
    } finally {
      span.ended = true;
    }
  };
  const deps = {
    withSpan,
    tracer: {
      startActiveSpan(name, options, fn) {
        const span = fakeSpan(name, options);
        spans.push(span);
        return fn(span);
      },
    },
    log: { info: level('info'), warn: level('warn') },
    redis,
    lang: 'node',
    stream: 'demo:node:orders',
    redisAddr: { host: 'demo-redis', port: 6379 },
    run: 'r1',
    placeOrder: async (order) => ({ reply: { order_id: order.order_id, status: 'processed' } }),
    isBackendServing: async () => true,
    ...overrides,
  };
  const { app, setListening } = createApi(deps);
  const server = await new Promise((resolve) => { const s = app.listen(0, '127.0.0.1', () => resolve(s)); });
  servers.push(server);
  const base = `http://127.0.0.1:${server.address().port}`;
  async function call(method, path, body, raw) {
    const res = await fetch(base + path, {
      method,
      headers: body === undefined && raw === undefined ? {} : { 'content-type': 'application/json' },
      body: raw ?? (body === undefined ? undefined : JSON.stringify(body)),
    });
    return { status: res.status, body: await res.json() };
  }
  return { spans, logs, redis, redisCalls, setListening, call };
}

const ORDER = { order_id: 'ok-1', customer: 'c1', amount: 12, scenario: 'ok' };

test('GET /health: 503 until listening, Redis ready and the backend SERVING', async () => {
  let serving = false;
  const h = await harness({ isBackendServing: async () => serving });
  assert.deepEqual(await h.call('GET', '/health'), { status: 503, body: { status: 'starting' } });
  h.setListening(true);
  assert.equal((await h.call('GET', '/health')).status, 503);
  serving = true;
  assert.deepEqual(await h.call('GET', '/health'), { status: 200, body: { status: 'ok' } });
  h.redis.isReady = false;
  assert.equal((await h.call('GET', '/health')).status, 503);
});

test('POST /orders ok: 201, quote cached on a miss, PRODUCER span with the message id', async () => {
  const h = await harness();
  assert.deepEqual(await h.call('POST', '/orders', ORDER), { status: 201, body: { order_id: 'ok-1', status: 'processed' } });
  const accept = h.spans.find((s) => s.name === 'demo.order.accept');
  assert.deepEqual(accept.options.attributes, { 'demo.scenario': 'ok', 'order.id': 'ok-1' });
  const producer = h.spans.find((s) => s.name === 'send demo:node:orders');
  assert.equal(producer.options.kind, SpanKind.PRODUCER);
  assert.equal(producer.attrs['messaging.message.id'], '1-0');
  assert.ok(producer.ended);
  const xadd = h.redisCalls.find((c) => c[0] === 'xAdd');
  assert.equal(xadd[3].order_id, 'ok-1');
  assert.equal(xadd[3].scenario, 'ok');
  assert.deepEqual(xadd[4], { TRIM: { strategy: 'MAXLEN', strategyModifier: '~', threshold: 1000 } });
  const set = h.redisCalls.find((c) => c[0] === 'set');
  assert.equal(set[1], 'demo:node:quote:c1');
  assert.deepEqual(set[3], { expiration: { type: 'EX', value: 30 } });

  await h.call('POST', '/orders', ORDER); // cache hit: no second set
  assert.equal(h.redisCalls.filter((c) => c[0] === 'set').length, 1);
});

test('POST /orders: a cache or publish failure is one WARN and the answer stays 201', async () => {
  const h = await harness();
  h.redis.getError = new TypeError('cache down');
  h.redis.xAddError = new RangeError('stream down');
  assert.equal((await h.call('POST', '/orders', ORDER)).status, 201);
  assert.deepEqual(h.logs.map((l) => [l.msg, l.fields['error.type']]), [
    ['quote cache unavailable', 'TypeError'],
    ['order event not published', 'RangeError'],
  ]);
  const producer = h.spans.find((s) => s.name === 'send demo:node:orders');
  assert.equal(producer.status.code, SpanStatusCode.ERROR);
});

test('POST /orders: a backend failure answers its HTTP status and marks the accept span', async () => {
  const h = await harness({ placeOrder: async () => ({ code: 9 }) }); // FAILED_PRECONDITION
  const out = await h.call('POST', '/orders', { ...ORDER, scenario: 'business_error', order_id: 'ord-3' });
  const accept = h.spans.find((s) => s.name === 'demo.order.accept');
  assert.equal(accept.attrs['error.type'], String(out.status));
  assert.equal(accept.status.code, SpanStatusCode.ERROR);
  assert.ok([409, 422, 502].includes(out.status));
  assert.equal(typeof out.body.detail, 'string');
  assert.equal(h.redisCalls.filter((c) => c[0] === 'xAdd').length, 0);
});

test('POST /orders unhandled: the accept span sees the error, the answer is a fixed 500', async () => {
  const h = await harness();
  const out = await h.call('POST', '/orders', { ...ORDER, scenario: 'unhandled', order_id: 'ord-9' });
  assert.deepEqual(out, { status: 500, body: { detail: 'Internal Server Error' } });
  const accept = h.spans.find((s) => s.name === 'demo.order.accept');
  assert.equal(accept.thrown.name, 'DemoUnhandledError');
  assert.match(accept.thrown.message, /unh-r1/);
  assert.equal(h.logs.length, 0, 'the api logs nothing itself (the owning span wrote the record)');
});

test('bad requests: 400 for an invalid body, the parser status for malformed JSON, 404 elsewhere', async () => {
  const h = await harness();
  const bad = await h.call('POST', '/orders', { ...ORDER, amount: -1 });
  assert.equal(bad.status, 400);
  assert.match(bad.body.detail, /amount/);
  assert.deepEqual(await h.call('POST', '/orders', undefined, '{not json'), { status: 400, body: { detail: 'Bad Request' } });
  assert.deepEqual(await h.call('GET', '/nope'), { status: 404, body: { detail: 'Not Found' } });
});

test('POST /orders ok: the Kafka and RabbitMQ hops run once, after the Redis publish, with the order', async () => {
  const published = [];
  let h;
  h = await harness({
    publishOrderEvents: async (order) => {
      published.push({ order, afterXAdd: h.redisCalls.some((c) => c[0] === 'xAdd') });
      return [{ system: 'kafka', ok: true }, { system: 'rabbitmq', ok: true }];
    },
  });
  assert.equal((await h.call('POST', '/orders', ORDER)).status, 201);
  assert.deepEqual(published, [{ order: ORDER, afterXAdd: true }]);
});

test('POST /orders ok: hops that report failures still answer 201', async () => {
  const h = await harness({ publishOrderEvents: async () => [{ system: 'kafka', ok: false }, { system: 'rabbitmq', ok: false }] });
  assert.deepEqual(await h.call('POST', '/orders', ORDER), { status: 201, body: { order_id: 'ok-1', status: 'processed' } });
});

test('POST /orders: no Kafka or RabbitMQ hop for a scenario other than ok, nor for a backend failure', async () => {
  let calls = 0;
  const h = await harness({ publishOrderEvents: async () => { calls += 1; } });
  assert.equal((await h.call('POST', '/orders', { ...ORDER, scenario: 'business_error', order_id: 'ord-3' })).status, 201);
  const failing = await harness({ publishOrderEvents: async () => { calls += 1; }, placeOrder: async () => ({ code: 6 }) });
  assert.notEqual((await failing.call('POST', '/orders', ORDER)).status, 201);
  assert.equal(calls, 0);
});

test('GET /health: 503 until the messaging topology was declared once', async () => {
  let messaging = false;
  const h = await harness({ isMessagingReady: () => messaging });
  h.setListening(true);
  assert.deepEqual(await h.call('GET', '/health'), { status: 503, body: { status: 'starting' } });
  messaging = true;
  assert.deepEqual(await h.call('GET', '/health'), { status: 200, body: { status: 'ok' } });
});
