'use strict';
// The send span (specs/messaging-instrumentation MQ2-MQ4, MQ6, MQ8-MQ11, MQ15,
// MQ18; design MQ-D5, MQ-D7, MQ-D9, MQ-D10, MQ-D11, MQ-D14, MQ-D24) through a
// kafkajs-shaped fake: the patched constructor's address and client id, the
// injection into copied headers, the outbox and send-links scopes and their
// diagnostics, failures, the two send metrics, sampled or not.
const test = require('node:test');
const assert = require('node:assert/strict');
const { context, propagation, ROOT_CONTEXT, SpanKind, SpanStatusCode, trace, TraceFlags, ValueType } = require('@opentelemetry/api');
const helper = require('@staffops/otel-helper');
const testing = require('@staffops/otel-helper/testing');
const { kafkaInstrumentation, storeContext, withOutbox, withProcessSpan, withSendLinks } = require('@staffops/otel-helper-kafka');
const ki = require('../dist/internal/kafka-instrumentation.js');
const prop = require('../dist/internal/propagation.js');
const { SCOPE, KafkaJSNonRetriableError, KafkaJSProtocolError, captureRecords, fakeKafkajs, metrics, start } = require('./fixtures/fakes.cjs');

const STORED = '00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01';
const DECOY = '00-11111111111111111111111111111111-2222222222222222-01';

test.afterEach(async () => {
  await helper.shutdown().catch(() => undefined);
  testing.reset();
  prop.resetOutboxDiagnostics();
});

/** The package set up with `options`, a fake kafkajs patched, a client of it. */
function harness(options = {}, { env = {}, behavior, config = { brokers: ['kafka.example.com:9093', 'b.example.com:1'], clientId: 'app-client' } } = {}) {
  const instrumentation = kafkaInstrumentation(options);
  const rec = start(instrumentation, env);
  const mod = fakeKafkajs(behavior);
  ki.registry.children(instrumentation)[0].patchEntry(mod, '2.2.4');
  const client = new mod.Kafka(config);
  return { rec, mod, client, producer: client.producer() };
}

/** Runs `fn` under an application span `app` with the baggage `parity=1`. */
async function underApp(fn) {
  const app = trace.getTracer('app').startSpan('app', {}, ROOT_CONTEXT);
  const ctx = propagation.setBaggage(trace.setSpan(ROOT_CONTEXT, app), propagation.createBaggage({ parity: { value: '1' } }));
  try {
    return { app, result: await context.with(ctx, fn) };
  } finally {
    app.end();
  }
}

const headerNames = (message) => Object.keys(message.headers ?? {}).sort();

test('send: one PRODUCER span, v1.45 keys, configured address and client id, partition and offset after the ack (MQ2-MQ4)', async () => {
  const { rec, mod, producer } = harness();
  const message = { key: 'k', value: 'v', headers: { 'x-app': '1', traceparent: DECOY } };
  const { app } = await underApp(() => producer.send({ topic: 'orders', messages: [message] }));
  assert.deepEqual(rec.spans.map((s) => s.name), ['send orders']);
  const [span] = rec.spans;
  assert.equal(span.kind, SpanKind.PRODUCER);
  assert.equal(span.instrumentationScope.name, SCOPE);
  assert.equal(span.instrumentationScope.schemaUrl, 'https://opentelemetry.io/schemas/1.45.0');
  assert.equal(span.parentSpanContext.spanId, app.spanContext().spanId);
  assert.deepEqual(span.links, []);
  assert.deepEqual(span.attributes, {
    'messaging.system.name': 'kafka',
    'messaging.operation.name': 'send',
    'messaging.operation.type': 'send',
    'messaging.destination.name': 'orders',
    'server.address': 'kafka.example.com',
    'server.port': 9093,
    'messaging.client.id': 'app-client',
    'messaging.destination.partition.id': '0',
    'kafka.offset': 7,
  });
  assert.equal(span.status.code, SpanStatusCode.UNSET);
  // MQ6: a copy of the message, its headers replaced (no stale traceparent), other headers kept.
  const sent = mod.calls[0].request.messages[0];
  assert.notEqual(sent, message);
  assert.deepEqual(message.headers, { 'x-app': '1', traceparent: DECOY }, 'the caller\'s headers are not mutated');
  assert.deepEqual(headerNames(sent), ['baggage', 'traceparent', 'x-app']);
  assert.equal(sent.headers.traceparent, `00-${span.spanContext().traceId}-${span.spanContext().spanId}-01`);
  assert.equal(sent.headers.baggage, 'parity=1');
  const m = await metrics();
  assert.equal(m['messaging.client.operation.duration'].descriptor.unit, 's');
  assert.equal(m['messaging.client.operation.duration'].scope.schemaUrl, 'https://opentelemetry.io/schemas/1.45.0');
  assert.deepEqual(m['messaging.client.operation.duration'].points[0].attributes, {
    'messaging.system.name': 'kafka', 'messaging.operation.name': 'send', 'messaging.operation.type': 'send',
    'messaging.destination.name': 'orders', 'server.address': 'kafka.example.com', 'server.port': 9093,
  });
  assert.equal(m['messaging.client.sent.messages'].descriptor.unit, '{message}');
  assert.equal(m['messaging.client.sent.messages'].points[0].value, 1);
  assert.deepEqual(m['messaging.client.sent.messages'].points[0].attributes, {
    'messaging.system.name': 'kafka', 'messaging.operation.name': 'send', 'messaging.destination.name': 'orders',
    'server.address': 'kafka.example.com', 'server.port': 9093,
  });
});

test('sendBatch: one span per call; several topics give `send` without a destination and the batch count (MQ-D5)', async () => {
  const { rec, mod, producer } = harness();
  await producer.sendBatch({ topicMessages: [{ topic: 'a', messages: [{ value: 'x' }, { value: null }] }, { topic: 'b', messages: [{ value: 'y' }] }] });
  await producer.sendBatch({ topicMessages: [{ topic: 'a', messages: [{ value: 'one', headers: { h: Buffer.from('1') } }] }] });
  await producer.send({ topic: 'a', messages: [{ value: '1' }, { value: '2' }] });
  assert.deepEqual(rec.spans.map((s) => s.name), ['send', 'send a', 'send a']);
  const [batch, single, two] = rec.spans;
  assert.equal(batch.attributes['messaging.batch.message_count'], 3);
  assert.equal(batch.attributes['messaging.destination.name'], undefined);
  assert.equal(batch.attributes['kafka.message.tombstone'], undefined, 'no tombstone of one message of a batch');
  assert.equal(batch.attributes['messaging.destination.partition.id'], undefined);
  assert.equal(single.attributes['messaging.batch.message_count'], undefined);
  assert.equal(single.attributes['messaging.destination.partition.id'], '0');
  assert.equal(two.attributes['messaging.batch.message_count'], 2);
  assert.equal(two.attributes['kafka.offset'], undefined);
  // Every message of a call carries the same injected context.
  const tp = (call, i, j = 0) => (call.kind === 'send' ? call.request.messages[i] : call.request.topicMessages[j].messages[i]).headers.traceparent;
  assert.equal(tp(mod.calls[0], 0), tp(mod.calls[0], 0, 1));
  assert.equal(tp(mod.calls[0], 1), tp(mod.calls[0], 0));
  assert.ok(Buffer.isBuffer(mod.calls[1].request.topicMessages[0].messages[0].headers.h), 'other header values are kept as they are');
  const sent = (await metrics())['messaging.client.sent.messages'].points;
  const total = sent.reduce((n, p) => n + p.value, 0);
  assert.equal(total, 6);
  assert.ok(sent.some((p) => p.attributes['messaging.destination.name'] === undefined && p.value === 3));
});

test('a transaction\'s send and sendBatch get send spans', async () => {
  const { rec, producer } = harness();
  const tx = await producer.transaction();
  await tx.send({ topic: 't', messages: [{ value: 'x' }] });
  await tx.sendBatch({ topicMessages: [{ topic: 't', messages: [{ value: 'y' }] }] });
  assert.deepEqual(rec.spans.map((s) => s.name), ['send t', 'send t']);
});

test('a message without a value is a tombstone, as kafkajs writes it (MX14 L1); the four instruments are the semconv briefs, counters int', async () => {
  const { rec, producer } = harness();
  await producer.send({ topic: 't', messages: [{ key: 'k' }] });
  await producer.send({ topic: 't', messages: [{ key: 'k', value: undefined }] });
  await producer.send({ topic: 't', messages: [{ key: 'k', value: '' }] });
  assert.deepEqual(rec.spans.map((s) => s.attributes['kafka.message.tombstone']), [true, true, undefined], 'an empty value is not a tombstone');
  await withProcessSpan({ topic: 't', partition: 0, message: { key: null, value: null, offset: '1', headers: {} } }, () => undefined);
  const m = await metrics();
  const briefs = Object.fromEntries(Object.entries(m).map(([name, x]) => [name, [x.descriptor.description, x.descriptor.valueType]]));
  assert.deepEqual(briefs, {
    'messaging.client.operation.duration': ['Duration of messaging operation initiated by a producer or consumer client.', ValueType.DOUBLE],
    'messaging.client.sent.messages': ['Number of messages producer attempted to send to the broker.', ValueType.INT],
    'messaging.client.consumed.messages': ['Number of messages that were delivered to the application.', ValueType.INT],
    'messaging.process.duration': ['Duration of processing operation.', ValueType.DOUBLE],
  });
});

test('key option, tombstone and template on the span; never the key on metrics', async () => {
  const { rec, producer } = harness({ recordMessageKey: true, destinationTemplate: () => 'orders.{tenant}' });
  await producer.send({ topic: 'orders.t1', messages: [{ key: Buffer.from('é'.repeat(300)), value: null }] });
  await producer.send({ topic: 'orders.t2', messages: [{ key: Buffer.from([0xff]), value: 'v' }] });
  const [one, two] = rec.spans;
  assert.equal(one.name, 'send orders.{tenant}');
  assert.equal(one.attributes['messaging.destination.name'], 'orders.t1');
  assert.equal(one.attributes['messaging.destination.template'], 'orders.{tenant}');
  assert.equal(one.attributes['kafka.message.key'], 'é'.repeat(256));
  assert.equal(one.attributes['kafka.message.tombstone'], true);
  assert.equal(two.attributes['kafka.message.key'], undefined, 'not valid UTF-8');
  assert.equal(two.attributes['kafka.message.tombstone'], undefined);
  const m = await metrics();
  for (const p of [...m['messaging.client.sent.messages'].points, ...m['messaging.client.operation.duration'].points]) {
    assert.equal(p.attributes['messaging.destination.template'], 'orders.{tenant}');
    assert.equal(p.attributes['messaging.destination.name'], undefined);
    assert.equal(p.attributes['kafka.message.key'], undefined);
  }
});

test('a template function that throws or returns no string: the topic is used, one diagnostics line (type only)', async () => {
  const { rec, producer } = harness({ destinationTemplate: (topic) => { if (topic === 'boom') throw new Error('parity-secret'); return ''; } });
  await producer.send({ topic: 'boom', messages: [{ value: 'x' }] });
  await producer.send({ topic: 'empty', messages: [{ value: 'x' }] });
  assert.deepEqual(rec.spans.map((s) => s.name), ['send boom', 'send empty']);
  assert.equal(rec.diagnostics.filter((l) => l.includes('destination template')).length, 1);
  assert.ok(!rec.diagnostics.join('\n').includes('parity-secret'));
});

test('a broker failure: ERROR without a description, error.type = the protocol name through .cause, no record (MQ11, MQ12)', async () => {
  const behavior = { send: () => Promise.reject(new KafkaJSNonRetriableError(new KafkaJSProtocolError('MESSAGE_TOO_LARGE', 10))) };
  const { rec, producer } = harness({}, { behavior });
  const { records, error } = await captureRecords(() => producer.send({ topic: 'small', messages: [{ value: 'x' }] }));
  assert.equal(error.name, 'KafkaJSNonRetriableError', 'the caller gets the client\'s error');
  const [span] = rec.spans;
  assert.equal(span.status.code, SpanStatusCode.ERROR);
  assert.equal(span.status.message, undefined);
  assert.equal(span.attributes['error.type'], 'MESSAGE_TOO_LARGE');
  assert.deepEqual(span.events, []);
  assert.deepEqual(records, []);
  const m = await metrics();
  assert.equal(m['messaging.client.sent.messages'].points[0].attributes['error.type'], 'MESSAGE_TOO_LARGE');
  assert.equal(m['messaging.client.operation.duration'].points[0].attributes['error.type'], 'MESSAGE_TOO_LARGE');
});

test('a synchronous throw is a failure with its D15 type; an AbortError is not; a non-promise result ends the span', async () => {
  let mode = 'throw';
  const behavior = {
    send: () => {
      if (mode === 'throw') throw new TypeError('bad request');
      if (mode === 'abort') return Promise.reject(Object.assign(new Error('aborted'), { name: 'AbortError' }));
      return [{ topicName: 't', partition: 2, baseOffset: 'x' }];
    },
  };
  const { rec, producer } = harness({}, { behavior });
  assert.throws(() => producer.send({ topic: 't', messages: [{ value: 'x' }] }), TypeError);
  mode = 'abort';
  await assert.rejects(producer.send({ topic: 't', messages: [{ value: 'x' }] }), /aborted/);
  mode = 'value';
  const value = producer.send({ topic: 't', messages: [{ value: 'x' }] });
  assert.deepEqual(value, [{ topicName: 't', partition: 2, baseOffset: 'x' }]);
  const [thrown, aborted, plain] = rec.spans;
  assert.equal(thrown.attributes['error.type'], 'TypeError');
  assert.equal(thrown.status.code, SpanStatusCode.ERROR);
  assert.equal(aborted.status.code, SpanStatusCode.UNSET);
  assert.equal(aborted.attributes['error.type'], undefined);
  assert.equal(plain.attributes['messaging.destination.partition.id'], '2');
  assert.equal(plain.attributes['kafka.offset'], undefined, 'a non-numeric offset is not recorded');
  assert.equal(rec.ended.length, 3);
});

test('a request of another shape, a suppressed context and a disabled package run the call untraced', async () => {
  const { rec, mod, producer } = harness();
  await producer.send({ messages: [{ value: 'x' }] });
  await producer.sendBatch({ topicMessages: 'nope' });
  await producer.sendBatch({});
  const suppressed = ROOT_CONTEXT.setValue(Symbol.for('OpenTelemetry SDK Context Key SUPPRESS_TRACING'), true);
  await context.with(suppressed, () => producer.send({ topic: 't', messages: [{ value: 'x', headers: { a: '1' } }] }));
  assert.deepEqual(mod.calls[3].request.messages[0].headers, { a: '1' }, 'nothing injected');
  await helper.shutdown();
  await producer.send({ topic: 't', messages: [{ value: 'x' }] });
  assert.deepEqual(rec.spans, []);
});

test('headers that cannot carry keys go to kafkajs unchanged; OTEL_PROPAGATORS=none injects nothing (MQ6)', async () => {
  const { rec, mod, producer } = harness();
  await producer.send({ topic: 't', messages: [{ value: 'x', headers: ['not', 'an', 'object'] }, 'raw'] });
  assert.deepEqual(mod.calls[0].request.messages[0].headers, ['not', 'an', 'object']);
  assert.equal(mod.calls[0].request.messages[1], 'raw');
  assert.equal(rec.spans.length, 1);
  await helper.shutdown();
  testing.reset();
  const none = harness({}, { env: { OTEL_PROPAGATORS: 'none' } });
  await none.producer.send({ topic: 't', messages: [{ value: 'x', headers: { a: '1' } }] });
  assert.deepEqual(none.mod.calls[0].request.messages[0].headers, { a: '1' });
});

test('outbox: the send span is a child of the stored context, links to the relay span, injects its own context and the stored baggage (MQ8)', async () => {
  const { rec, mod, producer } = harness();
  const stored = { traceparent: STORED, baggage: 'parity=stored' };
  const { app } = await underApp(() => withOutbox(stored, () => producer.send({ topic: 't', messages: [{ value: 'x' }] })));
  const [span] = rec.spans;
  assert.equal(span.spanContext().traceId, '0af7651916cd43dd8448eb211c80319c');
  assert.equal(span.parentSpanContext.spanId, 'b7ad6b7169203331');
  assert.deepEqual(span.links.map((l) => l.context.spanId), [app.spanContext().spanId]);
  const headers = mod.calls[0].request.messages[0].headers;
  assert.equal(headers.baggage, 'parity=stored');
  assert.equal(headers.traceparent, `00-0af7651916cd43dd8448eb211c80319c-${span.spanContext().spanId}-01`);
  assert.deepEqual(rec.diagnostics.filter((l) => l.includes('outbox')), []);
});

test('outbox without baggage: the stored context only; outside any span no relay link', async () => {
  const { rec, mod, producer } = harness();
  await withOutbox({ traceparent: STORED }, () => producer.send({ topic: 't', messages: [{ value: 'x' }] }));
  assert.deepEqual(rec.spans[0].links, []);
  assert.equal(mod.calls[0].request.messages[0].headers.baggage, undefined);
});

test('an invalid stored map: child of the current context, relay link kept, one line per reason then one per 5 minutes with a count (MQ8 owner ruling)', async () => {
  const { rec, producer } = harness();
  let now = 1_000_000;
  const previous = prop.setDiagnosticClock(() => now);
  try {
    const send = (stored) => withOutbox(stored, () => producer.send({ topic: 't', messages: [{ value: 'x' }] }));
    const { app } = await underApp(() => send({ traceparent: '00-parity-not-a-traceparent-01', other: 7 }));
    const [span] = rec.spans;
    assert.equal(span.parentSpanContext.spanId, app.spanContext().spanId);
    assert.deepEqual(span.links.map((l) => l.context.spanId), [app.spanContext().spanId]);
    await send({ traceparent: '00-parity-not-a-traceparent-01' });
    await send({ baggage: 'parity=stored' });
    await send({ traceparent: '  ' });
    const lines = () => rec.diagnostics.filter((l) => l.includes('outbox'));
    assert.equal(lines().length, 2, lines().join('\n'));
    assert.ok(lines()[0].includes('malformed traceparent') && lines()[0].includes('first occurrence'));
    assert.ok(lines()[1].includes('missing traceparent'));
    assert.ok(!rec.diagnostics.join('\n').includes('parity-not-a-traceparent'), 'the map\'s values are never printed');
    now += 5 * 60 * 1000;
    await send({ traceparent: 'x' });
    assert.equal(lines().length, 3);
    assert.match(lines()[2], /malformed traceparent/);
    assert.match(lines()[2], /count=2/);
  } finally {
    prop.setDiagnosticClock(previous);
  }
});

test('OTEL_PROPAGATORS=none: an invalid stored map writes no line', async () => {
  const { rec, producer } = harness({}, { env: { OTEL_PROPAGATORS: 'none' } });
  await withOutbox({}, () => producer.send({ topic: 't', messages: [{ value: 'x' }] }));
  assert.deepEqual(rec.diagnostics.filter((l) => l.includes('outbox')), []);
});

test('send links: valid links and span contexts added at start after the relay link; invalid dropped; nested scopes add up (MQ9)', async () => {
  const { rec, producer } = harness();
  const ctx = (n) => ({ traceId: '0af7651916cd43dd8448eb211c8031a0', spanId: `e00000000000000${n}`, traceFlags: TraceFlags.SAMPLED, isRemote: true });
  const invalid = { traceId: '0'.repeat(32), spanId: '0'.repeat(16), traceFlags: 0 };
  await underApp(() => withOutbox({ traceparent: STORED }, () => withSendLinks([{ context: ctx(1), attributes: { k: 'v' } }, invalid, 'junk'], () =>
    withSendLinks([ctx(2)], () => producer.send({ topic: 't', messages: [{ value: 'x' }] })))));
  const ids = rec.spans[0].links.map((l) => l.context.spanId);
  assert.equal(ids.length, 3);
  assert.deepEqual(ids.slice(1), ['e000000000000001', 'e000000000000002']);
  assert.deepEqual(rec.spans[0].links[1].attributes, { k: 'v' });
});

test('storeContext: traceparent and baggage of the current context', () => {
  harness();
  assert.deepEqual(storeContext(), {});
  const span = trace.getTracer('app').startSpan('x', {}, ROOT_CONTEXT);
  const ctx = propagation.setBaggage(trace.setSpan(ROOT_CONTEXT, span), propagation.createBaggage({ a: { value: 'b' } }));
  const map = context.with(ctx, storeContext);
  span.end();
  assert.deepEqual(Object.keys(map).sort(), ['baggage', 'traceparent']);
  assert.equal(map.baggage, 'a=b');
});

test('unsampled (always_off): no span, the two send points still recorded (MQ10)', async () => {
  const { rec, producer } = harness({}, { env: { OTEL_TRACES_SAMPLER: 'always_off' } });
  await producer.send({ topic: 't', messages: [{ value: 'x' }] });
  assert.deepEqual(rec.spans, []);
  const m = await metrics();
  assert.equal(m['messaging.client.sent.messages'].points[0].value, 1);
  assert.equal(m['messaging.client.operation.duration'].points[0].value.count, 1);
});

test('a client without brokers or client id (a brokers function): no server.* and no messaging.client.id', async () => {
  const { rec, producer } = harness({}, { config: { brokers: () => ['h:1'] } });
  await producer.send({ topic: 't', messages: [{ value: 'x' }] });
  assert.equal(rec.spans[0].attributes['server.address'], undefined);
  assert.equal(rec.spans[0].attributes['messaging.client.id'], undefined);
});

test('MQ18: SASL settings, broker userinfo, header values and the payload never reach spans, metrics or diagnostics', async () => {
  const config = {
    brokers: ['user:parity-secret-userinfo@kafka.example.com:9093'],
    clientId: 'app-client',
    ssl: { key: 'parity-secret-tls' },
    sasl: { mechanism: 'plain', username: 'user', password: 'parity-secret-sasl' },
  };
  const { rec, producer } = harness({}, { config });
  await producer.send({ topic: 't', messages: [{ key: 'k', value: 'parity-secret-payload', headers: { 'x-secret': 'parity-secret-header' } }] });
  const dump = JSON.stringify({ spans: rec.spans.map((s) => ({ a: s.attributes, e: s.events })), m: Object.values(await metrics()).map((x) => x.points.map((p) => p.attributes)), d: rec.diagnostics });
  assert.ok(!dump.includes('parity-secret'), dump);
  assert.equal(rec.spans[0].attributes['server.address'], 'kafka.example.com');
});
