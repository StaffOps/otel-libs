'use strict';
// Send and process spans through amqplib's own channel classes (promise and callback APIs) on a fake connection
// (no broker): MQ2, MQ3, MQ5–MQ13, MQ17, MQ18; design MQ-D6–MQ-D12, MQ-D14, MQ-D24. The amqplib files are
// required after setup(), so the package's require hook patches them; confirms, deliveries, RPC replies and
// broker closes are fed through the channel's own entry points (`emit('ack')`, `emit('delivery')`,
// `acceptReply`, `accept`).
const test = require('node:test');
const assert = require('node:assert/strict');
const { context, propagation, ROOT_CONTEXT, SpanKind, SpanStatusCode, trace, TraceFlags, ValueType } = require('@opentelemetry/api');
const helper = require('@staffops/otel-helper');
const testing = require('@staffops/otel-helper/testing');
const amqp = require('@staffops/otel-helper-rabbitmq');
const state = require('../dist/internal/state.js');
const patches = require('../dist/internal/patches.js');
const { outboxReasons } = require('../dist/internal/scopes.js');
const { captureRecords, channel, delivery, fakeConnection, lib, metrics, reply, start } = require('./fixtures/fakes.cjs');

const instrumentation = amqp.rabbitmqInstrumentation();
const ADDRESS = { host: 'broker.example.com', port: 5672 };
const VALID = { traceId: '0af7651916cd43dd8448eb211c80319c', spanId: 'b7ad6b7169203331', traceFlags: TraceFlags.SAMPLED };
const SUPPRESS = Symbol.for('OpenTelemetry SDK Context Key SUPPRESS_TRACING');

test.afterEach(async () => {
  await helper.shutdown().catch(() => undefined);
  testing.reset();
});

/** A connection with a configured address and a channel on it. */
function open(options = {}) {
  const conn = fakeConnection();
  state.addresses.set(conn, ADDRESS);
  return { conn, ch: channel(conn, options) };
}

/** The headers of published message `i`, flattened (amqplib builds them over the options' headers). */
function sentHeaders(conn, i = 0) {
  const out = {};
  const headers = conn.published[i].properties.headers;
  for (const key in headers) out[key] = headers[key];
  return out;
}

/** Runs `fn` under an application span `app` with baggage `k=v`; returns the span. */
function underApp(fn) {
  const app = trace.getTracer('app').startSpan('app', {}, ROOT_CONTEXT);
  const ctx = propagation.setBaggage(trace.setSpan(ROOT_CONTEXT, app), propagation.createBaggage({ k: { value: 'v' } }));
  try {
    return context.with(ctx, fn);
  } finally {
    app.end();
  }
}

/** Registers a consumer on `queue` and returns the package's wrapped callback amqplib holds. */
async function consumer(ch, queue, handler, tag = 'ctag-1') {
  const pending = ch.consume(queue, handler);
  if (pending && typeof pending.then === 'function') {
    reply(ch, 'BasicConsumeOk', { consumerTag: tag });
    await pending;
  } else {
    reply(ch, 'BasicConsumeOk', { consumerTag: tag });
  }
  return ch.consumers.get(tag);
}

test('publish: a PRODUCER span with the MQ5 keys, injection into a copy of the headers, the two metrics (MQ2, MQ3, MQ6, MQ10)', async () => {
  const rec = start(instrumentation);
  const { conn, ch } = open();
  const options = { messageId: 'mid', correlationId: 'cid', headers: { 'x-app': '1', traceparent: '00-11111111111111111111111111111111-2222222222222222-01' } };
  const app = underApp(() => {
    assert.equal(ch.publish('orders', 'orders.created', Buffer.from('payload'), options), true);
    return trace.getActiveSpan();
  });
  const [send] = rec.spans;
  assert.equal(send.name, 'publish orders');
  assert.equal(send.kind, SpanKind.PRODUCER);
  assert.equal(send.parentSpanContext.spanId, app.spanContext().spanId);
  assert.deepEqual(send.links, []);
  assert.deepEqual(send.attributes, {
    'messaging.system.name': 'rabbitmq', 'messaging.operation.name': 'publish', 'messaging.operation.type': 'send',
    'messaging.destination.name': 'orders:orders.created', 'messaging.destination.template': 'orders',
    'rabbitmq.destination.routing_key': 'orders.created', 'messaging.message.id': 'mid', 'messaging.message.conversation_id': 'cid',
    'server.address': 'broker.example.com', 'server.port': 5672,
  });
  assert.equal(send.status.code, SpanStatusCode.UNSET);
  assert.ok(send.ended);
  const headers = sentHeaders(conn);
  assert.equal(headers.traceparent, `00-${send.spanContext().traceId}-${send.spanContext().spanId}-01`, 'the stale traceparent is replaced');
  assert.equal(headers.baggage, 'k=v');
  assert.equal(headers['x-app'], '1');
  assert.equal(options.headers.traceparent, '00-11111111111111111111111111111111-2222222222222222-01', 'the caller\'s headers are untouched');
  assert.equal(conn.published[0].properties.messageId, 'mid', 'the other options reach amqplib');
  const m = await metrics();
  assert.deepEqual(m['messaging.client.sent.messages'].points.map((p) => [p.attributes, p.value]), [[{
    'messaging.system.name': 'rabbitmq', 'messaging.operation.name': 'publish', 'messaging.destination.template': 'orders',
    'server.address': 'broker.example.com', 'server.port': 5672,
  }, 1]]);
  const [duration] = m['messaging.client.operation.duration'].points;
  assert.equal(duration.attributes['messaging.operation.type'], 'send');
  assert.equal(duration.attributes['rabbitmq.destination.routing_key'], undefined, 'never the routing key on a metric (MQ-D14)');
  assert.equal(duration.value.count, 1);
});

test('sendToQueue: the default exchange names the span by the queue, amq.default for unbounded names; a send template wins; no server.* (MQ5, MQ-D6)', async () => {
  const rec = start(instrumentation);
  const conn = fakeConnection();
  const ch = channel(conn);
  ch.sendToQueue('jobs', Buffer.from('x'));
  amqp.withSendTemplate('jobs-tmpl', () => ch.sendToQueue('jobs', Buffer.from('x'), { headers: undefined }));
  ch.sendToQueue('amq.gen-JzTY20BRgKO', Buffer.from('x'));
  ch.sendToQueue('amq.rabbitmq.reply-to', Buffer.from('x'));
  // Owner ruling 2026-12-14: the routing key (the target queue) is the default exchange's template.
  assert.deepEqual(rec.spans.map((s) => s.name), ['publish jobs', 'publish jobs-tmpl', 'publish amq.default', 'publish amq.default']);
  assert.equal(rec.spans[0].attributes['messaging.destination.name'], 'jobs');
  assert.equal(rec.spans[0].attributes['messaging.destination.template'], 'jobs');
  assert.equal(rec.spans[1].attributes['messaging.destination.template'], 'jobs-tmpl');
  assert.equal(rec.spans[2].attributes['messaging.destination.template'], 'amq.default');
  assert.equal(rec.spans[2].attributes['messaging.destination.name'], 'amq.gen-JzTY20BRgKO');
  assert.equal(rec.spans[0].attributes['server.address'], undefined);
  assert.equal(rec.spans[0].attributes['messaging.message.id'], undefined);
  const m = await metrics();
  const templates = m['messaging.client.sent.messages'].points.map((p) => p.attributes['messaging.destination.template']).sort();
  assert.deepEqual(templates, ['amq.default', 'jobs', 'jobs-tmpl']);
});

test('a publish that throws ends ERROR with the D15 type or the AMQP name, no record, and rethrows (MQ11, MQ12)', async () => {
  const rec = start(instrumentation);
  const { ch } = open();
  ch.toClosed();
  const { records } = await captureRecords(async () => {
    assert.throws(() => ch.publish('orders', 'k', Buffer.from('x')), /Channel closed/);
  });
  assert.equal(rec.spans[0].status.code, SpanStatusCode.ERROR);
  assert.equal(rec.spans[0].status.message, undefined);
  // MX14 M1: amqplib's IllegalOperationError on a channel the application closed is channel-error.
  assert.equal(rec.spans[0].attributes['error.type'], 'channel-error');
  assert.equal(records.length, 0, 'a send failure writes no record (owner Q2)');
  const coded = patches.wrapPublish(() => {
    throw Object.assign(new Error('refused'), { code: 403 });
  });
  assert.throws(() => coded.call({}, 'e', 'k', Buffer.from('x')), /refused/);
  assert.equal(rec.spans[1].attributes['error.type'], 'access-refused');
});

test('confirm channel: ack Unset, nack broker-nack, the application callback after the span (MQ-D24, MQ-D11)', () => {
  const rec = start(instrumentation);
  const { conn, ch } = open({ confirm: true });
  const outcomes = [];
  ch.publish('orders', 'a', Buffer.from('1'), {}, (err) => outcomes.push([err, rec.spans[0].ended]));
  ch.publish('orders', 'b', Buffer.from('2'), {}, (err) => outcomes.push([err?.message]));
  ch.sendToQueue('jobs', Buffer.from('3'));
  assert.equal(rec.spans.length, 3, 'one span per publish, not two (ConfirmChannel calls Channel.prototype.publish)');
  assert.equal(conn.published.length, 3);
  assert.equal(rec.spans[0].ended, false, 'open until the confirm');
  ch.emit('ack', { deliveryTag: 1, multiple: false });
  ch.emit('nack', { deliveryTag: 2, multiple: false });
  ch.emit('ack', { deliveryTag: 3, multiple: false });
  assert.deepEqual(outcomes, [[null, true], ['message nacked']]);
  assert.equal(rec.spans[0].status.code, SpanStatusCode.UNSET);
  assert.equal(rec.spans[1].status.code, SpanStatusCode.ERROR);
  assert.equal(rec.spans[1].attributes['error.type'], 'broker-nack');
  assert.ok(rec.spans[2].ended);
  assert.equal(rec.spans[2].attributes['error.type'], undefined);
});

test('confirm lost to a close: the broker\'s code, the connection\'s reason, or channel-error, never broker-nack (MQ-D11)', () => {
  const rec = start(instrumentation);
  const defs = lib('defs');
  const server = open({ confirm: true });
  server.ch.publish('orders', 'a', Buffer.from('1'), {});
  server.ch.accept({ id: defs.ChannelClose, channel: 1, fields: { replyCode: 404, replyText: 'NOT_FOUND', classId: 60, methodId: 40 } });
  const viaConnection = open({ confirm: true });
  viaConnection.ch.publish('orders', 'a', Buffer.from('1'), {});
  patches.wrapConnectionToClosed(() => undefined).call(viaConnection.conn, undefined, Object.assign(new Error('Connection closed: 320'), { code: 320 }));
  viaConnection.ch.toClosed();
  const byApplication = open({ confirm: true });
  byApplication.ch.publish('orders', 'a', Buffer.from('1'), {});
  byApplication.ch.toClosed();
  const lost = open({ confirm: true });
  lost.ch.publish('orders', 'a', Buffer.from('1'), {});
  patches.wrapConnectionToClosed(() => undefined).call(lost.conn, undefined, new Error('read ECONNRESET'));
  lost.ch.toClosed();
  const odd = open({ confirm: true });
  odd.ch.publish('orders', 'a', Buffer.from('1'), {});
  odd.ch.accept({ id: defs.ChannelClose, channel: 1, fields: { replyCode: 999, replyText: 'X', classId: 0, methodId: 0 } });
  assert.deepEqual(rec.spans.map((s) => s.attributes['error.type']), ['not-found', 'connection-forced', 'channel-error', 'Error', '_OTHER']);
  for (const s of rec.spans) assert.equal(s.status.code, SpanStatusCode.ERROR);
  // A second close of the same channel or connection keeps the first reason.
  patches.wrapConnectionToClosed(() => undefined).call(lost.conn, undefined, undefined);
  assert.equal(state.connectionReasons.get(lost.conn), 'Error');
  patches.wrapConnectionToClosed(() => undefined).call(fakeConnection(), undefined, undefined);
});

test('consume: an automatic CONSUMER span around the callback, child of the send span and linked to it (MQ2, MQ5, MQ7)', async () => {
  const rec = start(instrumentation);
  const { conn, ch } = open();
  underApp(() => ch.publish('orders', 'orders.created', Buffer.from('x'), { messageId: 'mid', correlationId: 'cid' }));
  const seen = [];
  await consumer(ch, 'billing', (msg) => {
    if (msg === null) return 'cancelled';
    seen.push([trace.getActiveSpan().spanContext().spanId, propagation.getBaggage(context.active())?.getEntry('k')?.value, msg.content.toString()]);
    return 'result';
  });
  ch.emit('delivery', delivery({ headers: sentHeaders(conn), messageId: 'mid', correlationId: 'cid', tag: 7 }));
  const [send, processSpan] = rec.spans;
  assert.equal(processSpan.name, 'process billing');
  assert.equal(processSpan.kind, SpanKind.CONSUMER);
  assert.equal(processSpan.parentSpanContext.spanId, send.spanContext().spanId);
  assert.deepEqual(processSpan.links.map((l) => l.context.spanId), [send.spanContext().spanId]);
  assert.deepEqual(processSpan.attributes, {
    'messaging.system.name': 'rabbitmq', 'messaging.operation.name': 'process', 'messaging.operation.type': 'process',
    'messaging.destination.name': 'orders:orders.created:billing', 'messaging.destination.template': 'billing',
    'rabbitmq.destination.routing_key': 'orders.created', 'rabbitmq.message.delivery_tag': 7,
    'messaging.message.id': 'mid', 'messaging.message.conversation_id': 'cid',
    'server.address': 'broker.example.com', 'server.port': 5672,
  });
  // The delivered message is the fixture's (content `payload`), not the published one.
  assert.deepEqual(seen, [[processSpan.spanContext().spanId, 'v', 'payload']]);
  assert.ok(processSpan.ended);
  const m = await metrics();
  assert.deepEqual(m['messaging.client.consumed.messages'].points.map((p) => p.attributes), [{
    'messaging.system.name': 'rabbitmq', 'messaging.operation.name': 'process', 'messaging.destination.template': 'billing',
    'server.address': 'broker.example.com', 'server.port': 5672,
  }]);
  assert.equal(m['messaging.process.duration'].points[0].attributes['error.type'], undefined);
  // A cancel notification (null) passes through untraced.
  assert.equal(ch.consumers.get('ctag-1')(null), 'cancelled');
  assert.equal(rec.spans.length, 2);
});

test('the process span ends when the handler\'s promise settles; a rejection is ERROR with one record in its context (MQ11, MQ12)', async () => {
  const rec = start(instrumentation);
  const { ch } = open();
  let release;
  const wrapped = await consumer(ch, 'billing', () => new Promise((resolve) => {
    release = resolve;
  }));
  const pending = wrapped(delivery({ exchange: '', routingKey: 'billing' }));
  assert.equal(rec.spans[0].ended, false, 'open while the handler runs');
  release('done');
  assert.equal(await pending, 'done');
  assert.ok(rec.spans[0].ended);
  assert.equal(rec.spans[0].attributes['messaging.destination.name'], 'billing', 'the routing key equal to the queue is left out');
  const failure = Object.assign(new Error('handler failed'), { [Symbol.for('otel.error_type')]: 'app.failure' });
  const { records } = await captureRecords(async () => {
    const failing = await consumer(ch, 'billing', async () => {
      throw failure;
    }, 'ctag-2');
    await assert.rejects(failing(delivery({ consumerTag: 'ctag-2', tag: 2 })), /handler failed/);
  });
  const failed = rec.spans[1];
  assert.equal(failed.status.code, SpanStatusCode.ERROR);
  assert.equal(failed.status.message, undefined);
  assert.equal(failed.attributes['error.type'], 'app.failure');
  assert.deepEqual(failed.events, [], 'no exception event (ADR-016)');
  const own = records.filter((r) => r['messaging.system.name'] === 'rabbitmq');
  assert.equal(own.length, 1);
  assert.equal(own[0].msg, 'handler failed');
  assert.equal(own[0].logger, 'StaffOps.OtelHelper.RabbitMQ');
  assert.equal(own[0].span_id, failed.spanContext().spanId);
  assert.equal(own[0]['exception.type'], 'app.failure');
  assert.equal(own[0]['error.type'], 'app.failure');
  assert.equal(own[0]['messaging.operation.name'], 'process');
  assert.equal(own[0]['messaging.destination.name'], 'orders:orders.created:billing');
  assert.match(own[0]['exception.stacktrace'], /^app\.failure: handler failed\n/);
  const m = await metrics();
  const types = m['messaging.process.duration'].points.map((p) => p.attributes['error.type']);
  assert.equal(types.length, 2);
  assert.deepEqual(types.filter((t) => t !== undefined), ['app.failure']);
});

test('a synchronous throw is ERROR and rethrown; a cancellation (AbortError) stays Unset without a record (MQ11)', async () => {
  const rec = start(instrumentation);
  const { ch } = open();
  const { records } = await captureRecords(async () => {
    const throwing = await consumer(ch, 'billing', () => {
      throw new TypeError('bad');
    });
    assert.throws(() => throwing(delivery()), /bad/);
    const abort = Object.assign(new Error('cancelled'), { name: 'AbortError' });
    const cancelled = await consumer(ch, 'billing', () => {
      throw abort;
    }, 'ctag-2');
    assert.throws(() => cancelled(delivery({ consumerTag: 'ctag-2' })), /cancelled/);
    const primitive = await consumer(ch, 'billing', () => Promise.reject('text'), 'ctag-3');
    await assert.rejects(primitive(delivery({ consumerTag: 'ctag-3' })));
  });
  assert.equal(rec.spans[0].attributes['error.type'], 'TypeError');
  assert.equal(rec.spans[1].status.code, SpanStatusCode.UNSET);
  assert.equal(rec.spans[1].attributes['error.type'], undefined);
  assert.equal(rec.spans[2].attributes['error.type'], 'Error');
  const own = records.filter((r) => r['messaging.system.name'] === 'rabbitmq');
  assert.deepEqual(own.map((r) => r.msg), ['bad', 'text']);
});

test('settlement: nack / reject / nackAll inside the span set the attributes, never the status (MQ13, MQ-D12)', async () => {
  const rec = start(instrumentation);
  const { conn, ch } = open();
  const wrapped = await consumer(ch, 'billing', (msg) => {
    if (msg.fields.deliveryTag === 1) ch.nack(msg, false, false);
    if (msg.fields.deliveryTag === 2) ch.reject(msg);
    if (msg.fields.deliveryTag === 3) ch.nackAll();
    if (msg.fields.deliveryTag === 4) {
      ch.nack(msg);
      throw Object.assign(new Error('after nack'), { [Symbol.for('otel.error_type')]: 'app.failure' });
    }
  });
  await captureRecords(async () => {
    for (const tag of [1, 2, 3]) wrapped(delivery({ tag }));
    assert.throws(() => wrapped(delivery({ tag: 4 })), /after nack/);
  });
  const attrs = rec.spans.map((s) => [s.attributes['otelhelper.messaging.settlement'], s.attributes['otelhelper.messaging.requeue'], s.status.code]);
  assert.deepEqual(attrs, [
    ['nack', false, SpanStatusCode.UNSET],
    ['reject', true, SpanStatusCode.UNSET],
    ['nack', true, SpanStatusCode.UNSET],
    ['nack', true, SpanStatusCode.ERROR],
  ]);
  assert.equal(conn.methods.length >= 4, true, 'the client calls are made');
  // A nack after the span ended changes nothing.
  const late = delivery({ tag: 9 });
  wrapped(late);
  ch.nack(late, false, false);
  assert.equal(rec.spans[4].attributes['otelhelper.messaging.settlement'], undefined);
});

test('multiple settlement: every active span of the channel up to the tag (MQ-D12)', async () => {
  const rec = start(instrumentation);
  const { ch } = open();
  const releases = [];
  const wrapped = await consumer(ch, 'billing', () => new Promise((resolve) => releases.push(resolve)));
  const pending = [1, 2, 3].map((tag) => wrapped(delivery({ tag })));
  ch.nack({ fields: { deliveryTag: 2 } }, true, false);
  for (const release of releases) release();
  await Promise.all(pending);
  assert.deepEqual(rec.spans.map((s) => s.attributes['otelhelper.messaging.settlement']), ['nack', 'nack', undefined]);
});

test('get + withProcessSpan: the queue and channel of the delivery; options; nested reuse (MQ2, MQ9, MQ17)', async () => {
  const rec = start(instrumentation);
  const { conn, ch } = open();
  const defs = lib('defs');
  underApp(() => ch.publish('orders', 'k', Buffer.from('x')));
  const got = ch.get('billing');
  const msg = delivery({ headers: sentHeaders(conn), routingKey: 'k', consumerTag: undefined });
  ch.acceptReply({ id: defs.BasicGetOk, channel: 1, message: msg });
  assert.equal(await got, msg);
  const consumerSpan = trace.getTracer('app').startSpan('consumer', {}, ROOT_CONTEXT);
  const extra = { ...VALID, spanId: 'e000000000000001' };
  const out = context.with(trace.setSpan(ROOT_CONTEXT, consumerSpan), () => amqp.withProcessSpan(msg, () => {
    ch.nack(msg, false, false);
    return amqp.withProcessSpan(msg, () => trace.getActiveSpan().spanContext().spanId);
  }, { links: [extra, { traceId: 'x' }] }));
  consumerSpan.end();
  const [send, processSpan] = rec.spans;
  assert.equal(rec.spans.length, 2, 'the inner call of the same delivery makes no second span');
  assert.equal(out, processSpan.spanContext().spanId);
  assert.equal(processSpan.name, 'process billing');
  assert.equal(processSpan.parentSpanContext.spanId, send.spanContext().spanId);
  assert.deepEqual(processSpan.links.map((l) => l.context.spanId), [send.spanContext().spanId, consumerSpan.spanContext().spanId, 'e000000000000001']);
  assert.equal(processSpan.attributes['otelhelper.messaging.settlement'], 'nack', 'nack(msg) of a get delivery reaches the span');
  // Link-only per call: the ambient context is the parent, the creation context a link.
  amqp.withProcessSpan(msg, () => undefined, { linkOnly: true, queue: 'other', template: 'tmpl' });
  const linkOnly = rec.spans[2];
  assert.equal(linkOnly.parentSpanContext, undefined, 'a root without an ambient span');
  assert.deepEqual(linkOnly.links.map((l) => l.context.spanId), [send.spanContext().spanId]);
  assert.equal(linkOnly.name, 'process tmpl');
  assert.equal(linkOnly.attributes['messaging.destination.name'], 'orders:k:other');
  amqp.withProcessSpan(delivery({ headers: {} }), () => undefined, { anonymous: true, queue: 'q' });
  amqp.withProcessSpan(delivery({ headers: { traceparent: Buffer.from('00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01') } }), () => undefined, { temporary: true, queue: 'q' });
  assert.deepEqual(rec.spans.slice(3).map((s) => [s.name, s.attributes['messaging.destination.anonymous'], s.attributes['messaging.destination.temporary'], s.parentSpanContext?.spanId]), [
    ['process', true, undefined, undefined],
    ['process', undefined, true, 'b7ad6b7169203331'],
  ]);
  const unknownQueue = delivery({ headers: {} });
  amqp.withProcessSpan(unknownQueue, () => undefined);
  assert.equal(rec.spans[5].name, 'process', 'an unknown queue is left out (MQ5)');
  assert.equal(rec.spans[5].attributes['messaging.destination.name'], 'orders:orders.created');
});

test('withProcessSpan: invalid arguments fail fast (R8); untraced without an enabled instrumentation', async () => {
  start(instrumentation);
  const msg = delivery();
  assert.throws(() => amqp.withProcessSpan(null, () => 1), /message must be an amqplib delivery, got null/);
  assert.throws(() => amqp.withProcessSpan({}, () => 1), /got object/);
  assert.throws(() => amqp.withProcessSpan(msg, 1), /fn must be a function, got number/);
  assert.throws(() => amqp.withProcessSpan(msg, () => 1, { queue: 1 }), /queue must be a string, got number/);
  assert.throws(() => amqp.withProcessSpan(msg, () => 1, { template: '' }), /template must be a non-empty string, got string/);
  assert.throws(() => amqp.withProcessSpan(msg, () => 1, { linkOnly: 'no' }), /linkOnly must be a boolean/);
  assert.throws(() => amqp.withProcessSpan(msg, () => 1, { links: 'x' }), /links must be an array, got string/);
  assert.throws(() => amqp.withProcessSpan(msg, () => 1, { other: 1 }), /unknown key\(s\) other/);
  assert.throws(() => amqp.withProcessSpan(msg, () => 1, []), /options must be an object, got array/);
  await helper.shutdown();
  assert.equal(amqp.withProcessSpan(msg, () => 42), 42);
});

test('anonymous and temporary queues from assertQueue: plain `process`, flags set, the exchange as metric template (MQ5, MQ-D14)', async () => {
  const rec = start(instrumentation);
  const { ch } = open();
  const declared = ch.assertQueue('', { exclusive: true });
  reply(ch, 'QueueDeclareOk', { queue: 'amq.gen-abc', messageCount: 0, consumerCount: 0 });
  assert.equal((await declared).queue, 'amq.gen-abc');
  const named = ch.assertQueue('scratch', { autoDelete: true });
  reply(ch, 'QueueDeclareOk', { queue: 'scratch', messageCount: 0, consumerCount: 0 });
  await named;
  const anon = await consumer(ch, 'amq.gen-abc', () => undefined);
  const temp = await consumer(ch, 'scratch', () => undefined, 'ctag-2');
  anon(delivery({ exchange: 'orders', routingKey: 'rk-1' }));
  temp(delivery({ exchange: 'orders', routingKey: 'rk-2', consumerTag: 'ctag-2' }));
  assert.deepEqual(rec.spans.map((s) => [s.name, s.attributes['messaging.destination.anonymous'], s.attributes['messaging.destination.temporary'], s.attributes['messaging.destination.template'], s.attributes['messaging.destination.name']]), [
    ['process', true, true, undefined, 'orders:rk-1'],
    ['process', undefined, true, undefined, 'orders:rk-2'],
  ]);
  const m = await metrics();
  assert.deepEqual(m['messaging.client.consumed.messages'].points.map((p) => [p.attributes['messaging.destination.template'], p.value]), [['orders', 2]], 'one series: the exchange, never the routing key');
});

test('the RPC-reply pattern: default exchange, routing key = an anonymous or temporary queue; the key stays in the name and record (MQ5, MQ12, MX14 H1)', async () => {
  const rec = start(instrumentation);
  const { ch } = open();
  const declared = ch.assertQueue('', { exclusive: true });
  reply(ch, 'QueueDeclareOk', { queue: 'amq.gen-reply', messageCount: 0, consumerCount: 0 });
  await declared;
  const anon = await consumer(ch, 'amq.gen-reply', () => undefined);
  anon(delivery({ exchange: '', routingKey: 'amq.gen-reply' }));
  const { records } = await captureRecords(async () => {
    assert.throws(() => amqp.withProcessSpan(delivery({ exchange: '', routingKey: 'rpc.reply.42' }), () => {
      throw new TypeError('reply failed');
    }, { queue: 'rpc.reply.42', temporary: true }), /reply failed/);
  });
  assert.deepEqual(rec.spans.map((s) => [s.name, s.attributes['messaging.destination.name'], s.attributes['rabbitmq.destination.routing_key'], s.attributes['messaging.destination.template']]), [
    ['process', 'amq.gen-reply', 'amq.gen-reply', undefined],
    ['process', 'rpc.reply.42', 'rpc.reply.42', undefined],
  ]);
  const own = records.filter((r) => r['messaging.system.name'] === 'rabbitmq');
  assert.equal(own.length, 1);
  assert.equal(own[0]['messaging.destination.name'], 'rpc.reply.42');
  const m = await metrics();
  assert.deepEqual([...new Set(m['messaging.client.consumed.messages'].points.map((p) => p.attributes['messaging.destination.template']))], ['amq.default']);
});

test('outbox: the send span under the stored context, linked to the relay; invalid maps write one line per reason (MQ8, MQ-D9)', () => {
  const rec = start(instrumentation);
  const { conn, ch } = open();
  const stored = underApp(() => amqp.storeContext());
  assert.ok(stored.traceparent && stored.baggage === 'k=v');
  const relay = trace.getTracer('app').startSpan('relay', {}, ROOT_CONTEXT);
  context.with(trace.setSpan(ROOT_CONTEXT, relay), () => amqp.withOutbox(stored, () => ch.publish('orders', 'k', Buffer.from('x'))));
  const [send] = rec.spans;
  assert.equal(send.parentSpanContext.spanId, stored.traceparent.split('-')[2]);
  assert.deepEqual(send.links.map((l) => l.context.spanId), [relay.spanContext().spanId]);
  assert.equal(sentHeaders(conn).baggage, 'k=v', 'the stored baggage is injected');
  assert.equal(sentHeaders(conn).traceparent.split('-')[2], send.spanContext().spanId, 'the send span\'s own context is injected');
  for (const limiter of outboxReasons.values()) limiter.clock = () => 0;
  context.with(trace.setSpan(ROOT_CONTEXT, relay), () => {
    amqp.withOutbox({ baggage: 'p=secret-value' }, () => ch.publish('orders', 'k', Buffer.from('x')));
    amqp.withOutbox({ baggage: 'p=secret-value' }, () => ch.publish('orders', 'k', Buffer.from('x')));
    amqp.withOutbox({ traceparent: '00-bad-01' }, () => ch.publish('orders', 'k', Buffer.from('x')));
  });
  relay.end();
  assert.equal(rec.spans[1].parentSpanContext.spanId, relay.spanContext().spanId, 'an invalid map: under the current context');
  assert.deepEqual(rec.spans[1].links.map((l) => l.context.spanId), [relay.spanContext().spanId], 'the relay link is kept');
  assert.equal(rec.diagnostics.filter((l) => l.includes('(missing traceparent)')).length, 1, rec.diagnostics.join('\n'));
  assert.equal(rec.diagnostics.filter((l) => l.includes('(malformed traceparent)')).length, 1, rec.diagnostics.join('\n'));
  assert.ok(rec.diagnostics.some((l) => l.includes('first occurrence')));
  assert.ok(!rec.diagnostics.join('\n').includes('secret-value'), 'the map\'s values are never printed');
  for (const limiter of outboxReasons.values()) limiter.clock = () => 10_000_000;
  amqp.withOutbox({}, () => undefined);
  assert.ok(rec.diagnostics.some((l) => l.includes('(2 since the last line)')), rec.diagnostics.join('\n'));
  for (const limiter of outboxReasons.values()) limiter.clock = () => performance.now();
});

test('OTEL_PROPAGATORS=none: nothing injected, no outbox line, no creation parent (MQ6, MQ8)', async () => {
  const rec = start(instrumentation, { OTEL_PROPAGATORS: 'none' });
  const { conn, ch } = open();
  amqp.withOutbox({}, () => ch.publish('orders', 'k', Buffer.from('x')));
  assert.deepEqual(sentHeaders(conn), {});
  assert.equal(rec.diagnostics.filter((l) => l.includes('outbox')).length, 0);
  const wrapped = await consumer(ch, 'billing', () => undefined);
  wrapped(delivery({ headers: { traceparent: `00-${VALID.traceId}-${VALID.spanId}-01` } }));
  assert.equal(rec.spans[1].parentSpanContext, undefined);
  assert.deepEqual(rec.spans[1].links, []);
});

test('send links: added at span start, invalid ones dropped (MQ9, MQ-D10)', () => {
  const rec = start(instrumentation);
  const { ch } = open();
  amqp.withSendLinks([VALID, { ...VALID, traceId: '00000000000000000000000000000000' }], () => ch.publish('orders', 'k', Buffer.from('x')));
  assert.deepEqual(rec.spans[0].links.map((l) => l.context.spanId), [VALID.spanId]);
});

test('suppressTracing(): no span, no injection, no point; unsampled: no span, the metrics are recorded (MQ10)', async () => {
  let rec = start(instrumentation);
  let opened = open();
  context.with(ROOT_CONTEXT.setValue(SUPPRESS, true), () => opened.ch.publish('orders', 'k', Buffer.from('x'), { headers: { a: '1' } }));
  assert.equal(rec.spans.length, 0);
  assert.deepEqual(sentHeaders(opened.conn), { a: '1' });
  assert.equal((await metrics())['messaging.client.sent.messages']?.points.length ?? 0, 0);
  await helper.shutdown();
  rec = start(instrumentation, { OTEL_TRACES_SAMPLER: 'always_off' });
  opened = open();
  opened.ch.publish('orders', 'k', Buffer.from('x'));
  const wrapped = await consumer(opened.ch, 'billing', () => undefined);
  wrapped(delivery());
  assert.equal(rec.spans.length, 0);
  const m = await metrics();
  for (const name of ['messaging.client.operation.duration', 'messaging.client.sent.messages', 'messaging.client.consumed.messages', 'messaging.process.duration']) {
    assert.ok(m[name], name);
    assert.equal(m[name].scope.schemaUrl, 'https://opentelemetry.io/schemas/1.45.0');
  }
  assert.equal(m['messaging.client.sent.messages'].unit, '{message}');
  // MX14 L1, L2: the semconv v1.45 briefs; the counters are int instruments, the histograms double.
  const briefs = Object.fromEntries(Object.entries(m).map(([name, x]) => [name, [x.descriptor.description, x.descriptor.valueType]]));
  assert.deepEqual(briefs, {
    'messaging.client.operation.duration': ['Duration of messaging operation initiated by a producer or consumer client.', ValueType.DOUBLE],
    'messaging.client.sent.messages': ['Number of messages producer attempted to send to the broker.', ValueType.INT],
    'messaging.client.consumed.messages': ['Number of messages that were delivered to the application.', ValueType.INT],
    'messaging.process.duration': ['Duration of processing operation.', ValueType.DOUBLE],
  });
});

test('linkOnly instrumentation option: the automatic span is a child of the ambient context (MQ7)', async () => {
  const rec = start(amqp.rabbitmqInstrumentation({ linkOnly: true }));
  const { conn, ch } = open();
  ch.publish('orders', 'k', Buffer.from('x'));
  const wrapped = await consumer(ch, 'billing', () => undefined);
  wrapped(delivery({ headers: sentHeaders(conn) }));
  assert.equal(rec.spans[1].parentSpanContext, undefined);
  assert.deepEqual(rec.spans[1].links.map((l) => l.context.spanId), [rec.spans[0].spanContext().spanId]);
  amqp.rabbitmqInstrumentation();
});

test('callback API: publish, confirm, consume, get and assertQueue with callbacks', async () => {
  const rec = start(instrumentation);
  const defs = lib('defs');
  const conn = fakeConnection();
  state.addresses.set(conn, ADDRESS);
  const ch = channel(conn, { model: 'callback_model' });
  ch.publish('orders', 'k', Buffer.from('x'));
  const confirm = channel(conn, { model: 'callback_model', confirm: true });
  let confirmed;
  confirm.publish('orders', 'k', Buffer.from('x'), {}, (err) => {
    confirmed = err;
  });
  confirm.emit('ack', { deliveryTag: 1, multiple: false });
  assert.equal(confirmed, null);
  let consumeOk;
  ch.consume('billing', () => undefined, {}, (err, ok) => {
    consumeOk = [err, ok];
  });
  reply(ch, 'BasicConsumeOk', { consumerTag: 'ctag-1' });
  assert.deepEqual(consumeOk, [null, { consumerTag: 'ctag-1' }]);
  ch.consumers.get('ctag-1')(delivery());
  let gotMessage;
  ch.get('billing', {}, (err, m) => {
    gotMessage = [err, m];
  });
  const msg = delivery({ consumerTag: undefined });
  ch.acceptReply({ id: defs.BasicGetOk, channel: 1, message: msg });
  assert.equal(gotMessage[1], msg);
  assert.equal(state.messageQueues.get(msg), 'billing');
  let declaredOk;
  ch.assertQueue('', { exclusive: true }, (err, ok) => {
    declaredOk = ok;
  });
  reply(ch, 'QueueDeclareOk', { queue: 'amq.gen-cb', messageCount: 0, consumerCount: 0 });
  assert.equal(declaredOk.queue, 'amq.gen-cb');
  assert.deepEqual(state.declaredFlags(conn, 'amq.gen-cb'), { anonymous: true, temporary: true });
  assert.deepEqual(rec.spans.map((s) => s.name), ['publish orders', 'publish orders', 'process billing']);
  assert.ok(rec.spans[1].ended);
});

test('connect wrappers record the configured address of the opened connection; open records the vhost (MQ-D6)', async () => {
  const conn = {};
  const raw = patches.wrapConnect(function connect(_url, _opts, cb) {
    cb(null, conn);
    return 'r';
  });
  let opened;
  assert.equal(raw('amqp://u:p@broker.example.com:5673/v', {}, (err, c) => {
    opened = [err, c];
  }), 'r');
  assert.deepEqual(opened, [null, conn]);
  assert.deepEqual(state.addresses.get(conn), { host: 'broker.example.com', port: 5673 });
  const failed = patches.wrapConnect((_u, _o, cb) => cb(new Error('refused')));
  failed('amqp://x', {}, (err) => assert.match(err.message, /refused/));
  assert.equal(patches.wrapConnect(() => 'no callback')('amqp://x'), 'no callback');
  const modelConn = {};
  const promiseConnect = patches.wrapPromiseConnect(async () => ({ connection: modelConn }));
  await promiseConnect('amqps://other.example.com');
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(state.addresses.get(modelConn), { host: 'other.example.com', port: 5671 });
  await assert.rejects(patches.wrapPromiseConnect(async () => {
    throw new Error('down');
  })('amqp://x'), /down/);
  assert.equal(patches.wrapPromiseConnect(() => 'sync')('amqp://x'), 'sync');
  const cbConn = {};
  const callbackConnect = patches.wrapCallbackConnect((...args) => args.at(-1)(null, { connection: cbConn }));
  callbackConnect(() => undefined);
  assert.deepEqual(state.addresses.get(cbConn), { host: 'localhost', port: 5672 }, 'connect(callback): amqp://localhost');
  const cbConn2 = {};
  patches.wrapCallbackConnect((...args) => args.at(-1)(null, { connection: cbConn2 }))('amqp://cb.example.com', {}, () => undefined);
  assert.deepEqual(state.addresses.get(cbConn2), { host: 'cb.example.com', port: 5672 });
  patches.wrapCallbackConnect((...args) => args.at(-1)(new Error('x')))('amqp://cb.example.com', () => undefined);
  assert.equal(patches.wrapCallbackConnect(() => 'none')('amqp://x'), 'none');
  state.addresses.set(cbConn2, { host: 'first', port: 1 });
  patches.wrapCallbackConnect((...args) => args.at(-1)(null, { connection: cbConn2 }))('amqp://second', () => undefined);
  assert.equal(state.addresses.get(cbConn2).host, 'first', 'a known address is kept');
  const connection = {};
  patches.wrapOpen(() => 'opened').call(connection, { virtualHost: 'vh' });
  assert.equal(state.vhosts.get(connection), 'vh');
  patches.wrapOpen(() => 'opened').call(connection, {});
  patches.wrapAccept(() => undefined).call({}, null);
});

test('a span rule that throws is reported once (type only) and never reaches the call or the handler (A70)', async () => {
  const rec = start(instrumentation);
  const brokenSpan = {
    spanContext: () => VALID,
    setAttribute() {},
    setAttributes() {},
    setStatus() {},
    isRecording: () => true,
    end() {
      throw new TypeError('end failed');
    },
  };
  const previous = state.bindTelemetry({
    enabled: () => true,
    tracer: () => ({ startSpan: () => brokenSpan }),
    instruments: () => undefined,
    meterProvider: () => undefined,
  });
  try {
    const publish = patches.wrapPublish(function publish() {
      return 'sent';
    });
    assert.equal(publish.call({}, 'orders', 'k', Buffer.from('x'), {}), 'sent');
    const consume = patches.wrapConsume(function consume(_queue, callback) {
      return callback(delivery());
    });
    assert.equal(consume.call({}, 'billing', () => 'handled'), 'handled');
    state.bindTelemetry({ enabled: () => true, tracer: () => ({ startSpan: () => { throw new RangeError('start failed'); } }), instruments: () => undefined, meterProvider: () => undefined });
    assert.equal(publish.call({}, 'orders', 'k', Buffer.from('x'), {}), 'sent', 'a send span that cannot start: the call runs untraced');
    assert.equal(consume.call({}, 'billing', () => 'handled'), 'handled', 'a process span that cannot start: the handler runs untraced');
  } finally {
    state.bindTelemetry(previous);
  }
  const lines = rec.diagnostics.filter((l) => l.includes('error_type='));
  assert.ok(lines.some((l) => l.includes('send span or point was not completed')), lines.join('\n'));
  assert.ok(lines.some((l) => l.includes('process span or point was not completed')), lines.join('\n'));
  assert.ok(lines.some((l) => l.includes('not fully traced')), lines.join('\n'));
  assert.ok(lines.some((l) => l.includes('process span was not started')), lines.join('\n'));
  assert.ok(!/end failed|start failed/.test(lines.join('\n')), 'type only, never the error text');
});

test('messaging.client.consumed.messages never carries error.type, even after a failing handler (MQ-D14; review H1)', async () => {
  start(instrumentation);
  const { ch } = open();
  const failing = await consumer(ch, 'billing', () => {
    throw new Error('handler failed');
  });
  await captureRecords(async () => {
    assert.throws(() => failing(delivery()), /handler failed/);
  });
  const ok = await consumer(ch, 'billing', () => undefined, 'ctag-2');
  ok(delivery({ consumerTag: 'ctag-2' }));
  const m = await metrics();
  assert.deepEqual(m['messaging.client.consumed.messages'].points.map((p) => [p.attributes['error.type'], p.value]), [[undefined, 2]]);
  assert.deepEqual(m['messaging.process.duration'].points.map((p) => p.attributes['error.type']).filter((t) => t !== undefined), ['Error']);
});
