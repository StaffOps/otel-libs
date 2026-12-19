'use strict';
// The package's pure rules (no broker): the configured address (MQ-D6), the destination names and the metric
// template (MQ5, MQ-D14), the header copy (MQ6, MQ-D7), the version gate, the AMQP names and failure kinds
// (MQ-D11, MQ-D13), the outbox line limiter (MQ8), links (MQ9) and the settlement registry (MQ13, MQ-D12).
const test = require('node:test');
const assert = require('node:assert/strict');
const { context, propagation, ROOT_CONTEXT, trace, TraceFlags } = require('@opentelemetry/api');
const helper = require('@staffops/otel-helper');
const testing = require('@staffops/otel-helper/testing');
const { addressOf } = require('../dist/internal/address.js');
const keys = require('../dist/internal/keys.js');
const { supportedVersion, SUPPORTED_TEXT } = require('../dist/internal/version.js');
const spans = require('../dist/internal/spans.js');
const scopes = require('../dist/internal/scopes.js');
const state = require('../dist/internal/state.js');
const { failureKind } = require('../dist/internal/gauge.js');
const { confirmFailure, sendErrorType } = require('../dist/internal/patches.js');
const { isThenable, read, readString, readText } = require('../dist/internal/read.js');

// No Prometheus listener for the setup() calls of this file.
process.env.OTEL_HELPER_METRICS_PORT = '0';

test.afterEach(async () => {
  await helper.shutdown().catch(() => undefined);
  testing.reset();
});

const VALID = { traceId: '0af7651916cd43dd8448eb211c80319c', spanId: 'b7ad6b7169203331', traceFlags: TraceFlags.SAMPLED };

test('addressOf: the host and port amqplib connects to, never userinfo, vhost or query (MQ-D6, MQ18)', () => {
  assert.deepEqual(addressOf('amqp://user:secret@broker.example.com/vhost?heartbeat=5'), { host: 'broker.example.com', port: 5672 });
  assert.deepEqual(addressOf('amqps://broker.example.com'), { host: 'broker.example.com', port: 5671 });
  assert.deepEqual(addressOf('amqp://broker.example.com:5673'), { host: 'broker.example.com', port: 5673 });
  assert.deepEqual(addressOf('amqp://[::1]:5672'), { host: '::1', port: 5672 });
  assert.deepEqual(addressOf(undefined), { host: 'localhost', port: 5672 }, 'amqplib defaults to amqp://localhost');
  assert.deepEqual(addressOf(false), { host: 'localhost', port: 5672 });
  assert.equal(addressOf('http://broker.example.com'), undefined, 'amqplib refuses another protocol');
  assert.equal(addressOf('not a url'), undefined);
  assert.equal(addressOf(42), undefined);
  assert.deepEqual(addressOf({ hostname: 'broker.example.com', port: 5674, username: 'u', password: 'p', vhost: 'v' }), { host: 'broker.example.com', port: 5674 });
  assert.deepEqual(addressOf({ hostname: 'broker.example.com', protocol: 'amqps' }), { host: 'broker.example.com', port: 5671 });
  assert.deepEqual(addressOf({ hostname: 'broker.example.com', port: '5675' }), { host: 'broker.example.com', port: 5675 });
  assert.deepEqual(addressOf({ hostname: 'broker.example.com', port: 'x' }), { host: 'broker.example.com', port: 5672 });
  assert.equal(addressOf({ port: 5672 }), undefined, 'no hostname');
});

test('destination names, the metric template and server attributes (MQ5, MQ-D14)', () => {
  assert.equal(spans.sendDestination('orders', 'created'), 'orders:created');
  assert.equal(spans.sendDestination('orders', ''), 'orders');
  assert.equal(spans.sendDestination('', 'jobs'), 'jobs');
  assert.equal(spans.sendDestination('', ''), 'amq.default');
  assert.equal(spans.processDestination('orders', 'created', 'billing'), 'orders:created:billing');
  assert.equal(spans.processDestination('', 'billing', 'billing'), 'billing', 'the routing key equal to the queue is left out');
  assert.equal(spans.processDestination('orders', 'created', ''), 'orders:created', 'an anonymous queue is left out');
  // MX14 H1: the RPC-reply pattern (default exchange, routing key = an anonymous or temporary queue) keeps the key.
  assert.equal(spans.processDestination('', 'amq.gen-JzTY20BRgKO', ''), 'amq.gen-JzTY20BRgKO');
  assert.equal(spans.processDestination('ex', 'amq.gen-x', ''), 'ex:amq.gen-x');
  assert.equal(spans.processDestination('', '', ''), '');
  // Owner ruling 2026-12-14: the default exchange's routing key is the send template, except unbounded names.
  assert.equal(spans.defaultSendTemplate('orders', 'orders.created'), 'orders');
  assert.equal(spans.defaultSendTemplate('', 'jobs'), 'jobs');
  assert.equal(spans.defaultSendTemplate('', ''), 'amq.default');
  assert.equal(spans.defaultSendTemplate('', 'amq.gen-JzTY20BRgKO'), 'amq.default');
  assert.equal(spans.defaultSendTemplate('', 'amq.rabbitmq.reply-to'), 'amq.default');
  assert.equal(spans.defaultSendTemplate('', 'amq.rabbitmq.reply-to.g1h2AA.v1'), 'amq.default');
  assert.equal(spans.defaultSendTemplate('', 'amq.genuine'), 'amq.genuine');
  assert.equal(spans.metricDestination('tmpl', 'orders'), 'tmpl');
  assert.equal(spans.metricDestination(undefined, 'orders'), 'orders');
  assert.equal(spans.metricDestination('', ''), 'amq.default');
  assert.deepEqual(spans.serverAttributes(undefined), {});
  assert.deepEqual(spans.serverAttributes({ host: 'h', port: undefined }), { 'server.address': 'h' });
  assert.deepEqual(spans.serverAttributes({ host: 'h', port: 1 }), { 'server.address': 'h', 'server.port': 1 });
  assert.equal(spans.channelAddress({}), undefined);
  const conn = {};
  state.addresses.set(conn, { host: 'h', port: 2 });
  assert.deepEqual(spans.channelAddress({ connection: conn }), { host: 'h', port: 2 });
});

test('the header copy replaces the propagator fields, keeps the rest and never mutates the caller\'s object (MQ6, MQ-D7)', () => {
  helper.setup({});
  const span = trace.wrapSpanContext(VALID);
  const ctx = trace.setSpan(ROOT_CONTEXT, span);
  const base = { 'x-app': '1', traceparent: 'stale', tracestate: 'stale' };
  const inherited = Object.create(base);
  inherited.own = 'yes';
  const out = spans.injectHeaders(ctx, inherited);
  assert.equal(out.traceparent, `00-${VALID.traceId}-${VALID.spanId}-01`);
  assert.equal(out['x-app'], '1', 'inherited keys are kept, as amqplib encodes them');
  assert.equal(out.own, 'yes');
  assert.equal(out.tracestate, undefined, 'a stale tracestate is not left');
  assert.equal(base.traceparent, 'stale');
  assert.equal(spans.injectHeaders(ROOT_CONTEXT, undefined), undefined, 'nothing injected, no headers: none');
  assert.deepEqual(spans.injectHeaders(ROOT_CONTEXT, {}), {});
  const options = { persistent: true, headers: { a: 1 } };
  const next = spans.withHeaders(options, { b: 2 });
  assert.deepEqual(next.headers, { b: 2 });
  assert.equal(next.persistent, true, 'the other options are inherited');
  assert.deepEqual(options.headers, { a: 1 });
  assert.deepEqual(spans.withHeaders(undefined, { b: 2 }).headers, { b: 2 });
  assert.equal(spans.withHeaders(options, undefined), options);
  const getterOnly = Object.create({ get headers() { return { x: 1 }; } });
  assert.deepEqual(spans.withHeaders(getterOnly, { y: 1 }).headers, { y: 1 }, 'a getter-only headers is shadowed, never assigned');
});

test('the version gate: 2.2.1 to 2.4 releases only (before 2.2.1 waitForConfirms() resolved after a close: review H2)', () => {
  assert.equal(SUPPORTED_TEXT, '2.2.1 to 2.4');
  assert.equal(supportedVersion('2.2.0'), false);
  assert.equal(supportedVersion('2.2.1'), true);
  for (const v of ['2.2.1', '2.2.9', '2.3.0', '2.4.4', '2.4.99']) assert.equal(supportedVersion(v), true, v);
  for (const v of ['2.0.0', '2.0.1', '2.1.0', '2.2.0', '1.9.9', '1.2.0', '0.10.9', '2.5.0', '3.0.0', '2.4.4-beta.1', 'x', undefined, 2]) assert.equal(supportedVersion(v), false, String(v));
});

test('AMQP reply names, send and confirm failure types (MQ-D11)', () => {
  assert.equal(keys.amqpName(404), 'not-found');
  assert.equal(keys.amqpName(312), 'no-route');
  assert.equal(keys.amqpName(999), undefined);
  assert.equal(keys.amqpName('404'), undefined);
  assert.equal(sendErrorType(Object.assign(new Error('x'), { code: 406 })), 'precondition-failed');
  // MX14 M1: amqplib's IllegalOperationError (a closed channel) is the recorded close reason, else channel-error.
  class IllegalOperationError extends Error {}
  assert.equal(sendErrorType(new IllegalOperationError('Channel closed')), 'channel-error');
  const named = Object.assign(new Error('Channel closed'), { name: 'IllegalOperationError' });
  assert.equal(sendErrorType(named, {}), 'channel-error');
  const closed = {};
  state.closeReasons.set(closed, 'not-found');
  assert.equal(sendErrorType(named, closed), 'not-found');
  assert.equal(sendErrorType(Object.assign(named, { code: 406 }), closed), 'precondition-failed', 'a reply code wins');
  assert.equal(sendErrorType(new RangeError('too big'), closed), 'RangeError');
  const ch = {};
  assert.equal(confirmFailure(ch), 'broker-nack');
  state.closeReasons.set(ch, 'connection-forced');
  assert.equal(confirmFailure(ch), 'connection-forced');
  assert.equal(confirmFailure(undefined), 'broker-nack');
});

test('gauge failure kinds (MQ-D13)', () => {
  assert.equal(failureKind({ code: 404 }), 'missing queue');
  assert.equal(failureKind({ code: 403 }), 'access refused');
  assert.equal(failureKind(Object.assign(new Error('Channel closed'), { name: 'IllegalOperationError' })), 'connection lost');
  assert.equal(failureKind(new Error('Channel ended, no reply will be forthcoming')), 'connection lost');
  assert.equal(failureKind({ code: 320 }), 'connection lost');
  assert.equal(failureKind({ code: 541 }), 'connection lost');
  assert.equal(failureKind({ code: 406 }), 'read failed');
  assert.equal(failureKind(new Error('other')), 'read failed');
  assert.equal(failureKind(undefined), 'read failed');
});

test('the outbox line limiter: the first at once, then one per interval with the count since the last (MQ8)', () => {
  let now = 1000;
  const limiter = new scopes.RateLimited(300_000, () => now);
  assert.deepEqual(limiter.occur(), { count: 1, due: true, first: true });
  assert.deepEqual(limiter.occur(), { count: 0, due: false, first: false });
  now += 299_999;
  assert.deepEqual(limiter.occur(), { count: 0, due: false, first: false });
  now += 1;
  assert.deepEqual(limiter.occur(), { count: 3, due: true, first: false });
  assert.equal(new scopes.RateLimited(1).clock() > 0, true, 'the default clock is performance.now (monotonic)');
});

test('links: Link and SpanContext items, invalid ones dropped (MQ9)', () => {
  const link = { context: VALID, attributes: { a: 1 } };
  assert.deepEqual(scopes.validLinks([VALID, link, { context: { ...VALID, spanId: '0000000000000000' } }, null, 'x', { traceId: 1 }]), [
    { context: VALID },
    { context: VALID, attributes: { a: 1 } },
  ]);
  assert.deepEqual(scopes.validLink({ context: VALID }), { context: VALID });
});

test('the context scopes: validation (R8) and values', () => {
  helper.setup({});
  assert.throws(() => scopes.withOutbox(null, () => 1), /stored must be the object storeContext\(\) returned, got null/);
  assert.throws(() => scopes.withOutbox([], () => 1), /got array/);
  assert.throws(() => scopes.withOutbox({}, 1), /fn must be a function, got number/);
  assert.throws(() => scopes.withSendLinks('x', () => 1), /links must be an array, got string/);
  assert.throws(() => scopes.withSendLinks([], undefined), /fn must be a function/);
  assert.throws(() => scopes.withSendTemplate('', () => 1), /template must be a non-empty string/);
  assert.throws(() => scopes.withSendTemplate(3, () => 1), /got number/);
  assert.equal(scopes.withSendTemplate('t', () => scopes.templateOf(context.active())), 't');
  assert.equal(scopes.templateOf(ROOT_CONTEXT), undefined);
  assert.deepEqual(scopes.sendLinksOf(ROOT_CONTEXT), []);
  assert.equal(scopes.outboxOf(ROOT_CONTEXT), undefined);
  const nested = scopes.withSendLinks([VALID], () => scopes.withSendLinks([{ ...VALID, spanId: 'b7ad6b7169203332' }], () => scopes.sendLinksOf(context.active())));
  assert.equal(nested.length, 2, 'an inner scope adds to the outer one');
  const stored = context.with(trace.setSpan(ROOT_CONTEXT, trace.wrapSpanContext(VALID)), () => scopes.storeContext());
  assert.deepEqual(Object.keys(stored), ['traceparent']);
  assert.equal(propagation.fields().includes('traceparent'), true);
});

test('read helpers never throw', () => {
  const hostile = Object.defineProperty({}, 'x', { get() { throw new Error('boom'); } });
  assert.equal(read(hostile, 'x'), undefined);
  assert.equal(read(1, 'x'), undefined);
  assert.equal(readText({ x: '' }, 'x'), undefined);
  assert.equal(readText({ x: 'v' }, 'x'), 'v');
  assert.equal(readString({ x: 1 }, 'x'), '');
  assert.equal(isThenable(Promise.resolve()), true);
  assert.equal(isThenable({ then: 1 }), false);
});

test('settlement registry: single, multiple up to a tag, tag 0 = all outstanding, ended spans unchanged (MQ13, MQ-D12)', () => {
  const made = [];
  const fakeSpan = () => {
    const s = { attributes: {}, setAttributes(a) { Object.assign(this.attributes, a); } };
    made.push(s);
    return s;
  };
  const ch = {};
  const msgs = [1, 2, 3].map((tag) => ({ fields: { deliveryTag: tag } }));
  const states = msgs.map((m, i) => new state.ProcessState(fakeSpan(), m, ch, i + 1));
  states.forEach(state.registerActive);
  state.settleOn(ch, msgs[0], false, 'reject', false);
  assert.deepEqual(made[0].attributes, { 'otelhelper.messaging.settlement': 'reject', 'otelhelper.messaging.requeue': false });
  assert.deepEqual(made[1].attributes, {});
  state.settleOn(ch, { fields: { deliveryTag: 2 } }, true, 'nack', true);
  assert.equal(made[1].attributes['otelhelper.messaging.settlement'], 'nack');
  assert.equal(made[0].attributes['otelhelper.messaging.settlement'], 'nack', 'multiple: every tag <= 2');
  assert.deepEqual(made[2].attributes, {});
  state.unregisterActive(states[2]);
  state.settleOn(ch, undefined, true, 'nack', false);
  assert.deepEqual(made[2].attributes, {}, 'an ended span is not changed');
  assert.equal(state.activeFor(msgs[2]), undefined);
  assert.equal(state.activeFor(msgs[0]), states[0]);
  assert.equal(state.activeFor('x'), undefined);
  state.settleOn(undefined, { fields: {} }, false, 'nack', false);
  state.settleOn({}, msgs[0], false, 'nack', false);
  // A delivery whose channel is unknown is still settled through the message.
  const lone = { fields: { deliveryTag: 9 } };
  const loneState = new state.ProcessState(fakeSpan(), lone, undefined, undefined);
  state.registerActive(loneState);
  state.settleOn({}, lone, false, 'reject', true);
  assert.equal(made[3].attributes['otelhelper.messaging.settlement'], 'reject');
  state.unregisterActive(loneState);
  states.forEach(state.unregisterActive);
});

test('declared queues: per connection, bounded, oldest first out', () => {
  const conn = {};
  assert.equal(state.declaredFlags(conn, 'q'), undefined);
  assert.equal(state.declaredFlags(undefined, 'q'), undefined);
  state.rememberQueue(undefined, 'q', { anonymous: false, temporary: true });
  state.rememberQueue(conn, 'q', { anonymous: false, temporary: true });
  assert.deepEqual(state.declaredFlags(conn, 'q'), { anonymous: false, temporary: true });
  for (let i = 0; i < keys.REGISTRY_MAX + 5; i += 1) state.rememberQueue(conn, `q${String(i)}`, { anonymous: true, temporary: false });
  assert.equal(state.declaredFlags(conn, 'q'), undefined, 'the oldest left');
  assert.deepEqual(state.declaredFlags(conn, `q${String(keys.REGISTRY_MAX + 4)}`), { anonymous: true, temporary: false });
});

test('suppressTracing is read through the shared key', () => {
  const key = Symbol.for('OpenTelemetry SDK Context Key SUPPRESS_TRACING');
  assert.equal(state.tracingSuppressed(ROOT_CONTEXT.setValue(key, true)), true);
  assert.equal(state.tracingSuppressed(ROOT_CONTEXT), false);
});
