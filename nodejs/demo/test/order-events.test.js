'use strict';

const assert = require('node:assert/strict');
const { test } = require('node:test');
const { SpanKind } = require('@opentelemetry/api');

const { PUBLISH_BOUND_MS, createOrderEvents, orderEventBody } = require('../lib/order-events');
const { MessageReturnedError } = require('../lib/rabbitmq');

const ORDER = { order_id: 'ok-7', customer: 'c1', amount: 12, scenario: 'ok' };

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

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

/**
 * createOrderEvents over fakes. `kafkaSend` and `rabbitPublish` are the hop bodies; the
 * publish records whether it ran inside withOutbox and inside the open relay span.
 */
function harness({ kafkaSend = async () => {}, rabbitPublish = async () => {}, ...overrides } = {}) {
  const spans = [];
  const logs = [];
  const calls = { store: 0, withOutbox: [], kafka: [], rabbit: [] };
  const level = (lvl) => (fields, msg) => logs.push({ lvl, fields, msg });
  let outboxDepth = 0;
  const stored = { carrier: { traceparent: '00-aaaa-bbbb-01' } };
  const tracer = {
    startActiveSpan(name, options, fn) {
      const span = fakeSpan(name, options);
      spans.push(span);
      return fn(span);
    },
  };
  const deps = {
    tracer,
    log: { info: level('info'), warn: level('warn') },
    storeContext: () => { calls.store += 1; return stored; },
    withOutbox: async (s, fn) => {
      calls.withOutbox.push(s);
      outboxDepth += 1;
      try {
        return await fn();
      } finally {
        outboxDepth -= 1;
      }
    },
    kafka: { send: (body) => { calls.kafka.push(body); return kafkaSend(body); } },
    rabbit: {
      publish: (body) => {
        const relay = spans.find((s) => s.name === 'demo.outbox.relay');
        calls.rabbit.push({ body, inOutbox: outboxDepth > 0, inRelay: relay !== undefined && !relay.ended });
        return rabbitPublish(body);
      },
    },
    ...overrides,
  };
  return { events: createOrderEvents(deps), spans, logs, calls, stored };
}

test('the bound is 2 s; the body is the order id and the scenario', () => {
  assert.equal(PUBLISH_BOUND_MS, 2000);
  assert.deepEqual(JSON.parse(orderEventBody(ORDER).toString('utf8')), { order_id: 'ok-7', scenario: 'ok' });
});

test('success: context stored once, Kafka send, RabbitMQ publish inside withOutbox inside the INTERNAL relay span, no WARN', async () => {
  const h = harness();
  const out = await h.events.publishOrderEvents(ORDER);
  assert.deepEqual(out, [{ system: 'kafka', ok: true }, { system: 'rabbitmq', ok: true }]);
  assert.equal(h.calls.store, 1);
  assert.deepEqual(h.calls.withOutbox, [h.stored], 'withOutbox gets the stored context');
  assert.equal(h.calls.kafka.length, 1);
  assert.deepEqual(JSON.parse(h.calls.kafka[0].toString()), { order_id: 'ok-7', scenario: 'ok' });
  assert.equal(h.calls.rabbit.length, 1);
  assert.equal(h.calls.rabbit[0].inOutbox, true);
  assert.equal(h.calls.rabbit[0].inRelay, true);
  assert.deepEqual(h.calls.rabbit[0].body, h.calls.kafka[0]);
  assert.equal(h.spans.length, 1);
  const relay = h.spans[0];
  assert.equal(relay.name, 'demo.outbox.relay');
  assert.equal(relay.options.kind, SpanKind.INTERNAL);
  assert.equal(relay.ended, true);
  assert.equal(relay.status, undefined);
  assert.deepEqual(h.logs, []);
});

test('the context is stored before the relay span starts (taken in the accept span)', async () => {
  const order = [];
  const events = createOrderEvents({
    tracer: { startActiveSpan(name, options, fn) { order.push(`start ${name}`); return fn({ end() {}, setStatus() {}, setAttribute() {} }); } },
    log: { warn() {} },
    storeContext: () => { order.push('store'); return {}; },
    withOutbox: (s, fn) => fn(),
    kafka: { send: async () => {} },
    rabbit: { publish: async () => {} },
  });
  await events.publishOrderEvents(ORDER);
  assert.deepEqual(order, ['store', 'start demo.outbox.relay']);
});

test('both hops start at the same time (concurrent, not one after the other)', async () => {
  const k = deferred();
  const r = deferred();
  const h = harness({ kafkaSend: () => k.promise, rabbitPublish: () => r.promise });
  const pending = h.events.publishOrderEvents(ORDER);
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(h.calls.kafka.length, 1);
  assert.equal(h.calls.rabbit.length, 1, 'RabbitMQ started while Kafka is still pending');
  r.resolve();
  k.resolve();
  assert.deepEqual(await pending, [{ system: 'kafka', ok: true }, { system: 'rabbitmq', ok: true }]);
});

test('one bound for both hops: one timer, cleared at the end', async () => {
  const timers = {
    set: [],
    cleared: [],
    setTimeout(fn, ms) { this.set.push(ms); return 99; },
    clearTimeout(handle) { this.cleared.push(handle); },
  };
  const h = harness({ timers, boundMs: 1234 });
  await h.events.publishOrderEvents(ORDER);
  assert.deepEqual(timers.set, [1234], 'one deadline shared by both hops');
  assert.deepEqual(timers.cleared, [99]);
});

test('both hops hang: the call resolves at the one bound with a WARN per hop (error.type TimeoutError)', async () => {
  const never = () => new Promise(() => {});
  const h = harness({ kafkaSend: never, rabbitPublish: never, boundMs: 30 });
  const started = Date.now();
  const out = await h.events.publishOrderEvents(ORDER);
  const elapsed = Date.now() - started;
  assert.ok(elapsed < 1000, `bounded (${elapsed} ms); the one-timer test proves one shared bound`);
  assert.deepEqual(out, [{ system: 'kafka', ok: false }, { system: 'rabbitmq', ok: false }]);
  assert.deepEqual(h.logs, [
    { lvl: 'warn', fields: { 'messaging.system.name': 'kafka', 'error.type': 'TimeoutError' }, msg: 'order event not published' },
    { lvl: 'warn', fields: { 'messaging.system.name': 'rabbitmq', 'error.type': 'TimeoutError' }, msg: 'order event not published' },
  ]);
});

test('failures: one WARN per failed hop with its error.type only; a returned message is a failure; the relay span is ended and stays Unset', async () => {
  const h = harness({
    kafkaSend: async () => {
      throw Object.assign(new Error('x'), { name: 'KafkaJSNumberOfRetriesExceeded', cause: Object.assign(new Error('nr'), { code: 19, type: 'NOT_ENOUGH_REPLICAS' }) });
    },
    rabbitPublish: async () => { throw new MessageReturnedError(312); },
  });
  const out = await h.events.publishOrderEvents(ORDER);
  assert.deepEqual(out, [{ system: 'kafka', ok: false }, { system: 'rabbitmq', ok: false }]);
  assert.deepEqual(h.logs.map((l) => [l.lvl, l.fields['messaging.system.name'], l.fields['error.type']]), [
    ['warn', 'kafka', 'NOT_ENOUGH_REPLICAS'], // the protocol name, as the helper's send span
    ['warn', 'rabbitmq', 'no-route'], // the AMQP reply name, as the helper's send span
  ]);
  assert.deepEqual(Object.keys(h.logs[0].fields).sort(), ['error.type', 'messaging.system.name']);
  const relay = h.spans[0];
  assert.equal(relay.ended, true);
  assert.equal(relay.status, undefined);
  assert.deepEqual(relay.attrs, {});
});

test('one hop failing does not affect the other; a synchronous throw is a failure too', async () => {
  const h = harness({ kafkaSend: () => { throw new TypeError('sync'); } });
  const out = await h.events.publishOrderEvents(ORDER);
  assert.deepEqual(out, [{ system: 'kafka', ok: false }, { system: 'rabbitmq', ok: true }]);
  assert.equal(h.logs.length, 1);
  assert.equal(h.logs[0].fields['error.type'], 'TypeError');
  assert.equal(h.spans[0].status, undefined);
});

test('relay() rejects with the publish failure; its span is ended and Unset', async () => {
  const returned = new MessageReturnedError(312);
  const h = harness({ rabbitPublish: async () => { throw returned; } });
  await assert.rejects(h.events.relay({}, Buffer.from('x')), returned);
  assert.equal(h.spans[0].ended, true);
  assert.equal(h.spans[0].status, undefined);
  const h2 = harness({ withOutbox: async () => { throw new RangeError('no carrier'); } });
  const out = await h2.events.publishOrderEvents(ORDER);
  assert.equal(out[1].ok, false);
  assert.equal(h2.logs[0].fields['error.type'], 'RangeError');
  assert.equal(h2.spans[0].ended, true);
});
