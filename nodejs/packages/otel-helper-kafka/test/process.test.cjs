'use strict';
// The process span (specs/messaging-instrumentation MQ2, MQ4, MQ6, MQ7,
// MQ9-MQ12, MQ15, MQ17; design MQ-D8, MQ-D11, MQ-D14) through a kafkajs-shaped
// fake: the automatic span of `eachMessage`, `withProcessSpan`, parent and
// links, baggage, the failure record, cancellation, the two consumer metrics.
const test = require('node:test');
const assert = require('node:assert/strict');
const { context, propagation, ROOT_CONTEXT, SpanKind, SpanStatusCode, trace, TraceFlags } = require('@opentelemetry/api');
const helper = require('@staffops/otel-helper');
const testing = require('@staffops/otel-helper/testing');
const { kafkaInstrumentation, withProcessSpan } = require('@staffops/otel-helper-kafka');
const ki = require('../dist/internal/kafka-instrumentation.js');
const state = require('../dist/internal/state.js');
const { SCOPE, captureRecords, consumed, fakeKafkajs, metrics, start } = require('./fixtures/fakes.cjs');

const TRACE = '0af7651916cd43dd8448eb211c80319c';
const CREATOR = 'b7ad6b7169203331';
const CREATION = `00-${TRACE}-${CREATOR}-01`;
const DECOY = '00-11111111111111111111111111111111-2222222222222222-01';

test.afterEach(async () => {
  await helper.shutdown().catch(() => undefined);
  testing.reset();
});

/** The package set up, a fake kafkajs patched, a consumer of group `group` whose run() kept the config. */
async function harness(options = {}, { env = {}, run = { eachMessage: async () => undefined } } = {}) {
  const instrumentation = kafkaInstrumentation(options);
  const rec = start(instrumentation, env);
  const mod = fakeKafkajs();
  ki.registry.children(instrumentation)[0].patchEntry(mod, '2.2.4');
  const client = new mod.Kafka({ brokers: ['kafka.example.com:9093'], clientId: 'app-client' });
  const consumer = client.consumer({ groupId: 'orders-group' });
  await consumer.run(run);
  return { rec, mod, consumer, eachMessage: mod.runs[0].eachMessage };
}

const payload = (headers = { traceparent: Buffer.from(CREATION), baggage: 'parity=1' }, extra = {}) => ({ topic: 'orders', partition: 3, message: consumed({ headers, ...extra }) });

test('eachMessage: one CONSUMER span, child of the creation context and linked to it, with the consumer\'s group, client id and address (MQ2, MQ4, MQ7)', async () => {
  let seen;
  const { rec, eachMessage } = await harness({}, { run: { eachMessage: async () => { seen = propagation.getActiveBaggage()?.getEntry('parity')?.value; } } });
  await eachMessage(payload());
  assert.deepEqual(rec.spans.map((s) => s.name), ['process orders']);
  const [span] = rec.spans;
  assert.equal(span.kind, SpanKind.CONSUMER);
  assert.equal(span.instrumentationScope.name, SCOPE);
  assert.equal(span.instrumentationScope.schemaUrl, 'https://opentelemetry.io/schemas/1.45.0');
  assert.equal(span.spanContext().traceId, TRACE);
  assert.equal(span.parentSpanContext.spanId, CREATOR);
  assert.deepEqual(span.links.map((l) => l.context.spanId), [CREATOR]);
  assert.deepEqual(span.attributes, {
    'messaging.system.name': 'kafka',
    'messaging.operation.name': 'process',
    'messaging.operation.type': 'process',
    'messaging.destination.name': 'orders',
    'messaging.consumer.group.name': 'orders-group',
    'messaging.destination.partition.id': '3',
    'kafka.offset': 5,
    'server.address': 'kafka.example.com',
    'server.port': 9093,
    'messaging.client.id': 'app-client',
  });
  assert.equal(seen, '1', 'the handler runs with the extracted baggage (MQ6)');
  const m = await metrics();
  const expected = {
    'messaging.system.name': 'kafka', 'messaging.operation.name': 'process', 'messaging.destination.name': 'orders',
    'messaging.consumer.group.name': 'orders-group', 'server.address': 'kafka.example.com', 'server.port': 9093,
  };
  assert.deepEqual(m['messaging.client.consumed.messages'].points[0].attributes, expected);
  assert.equal(m['messaging.client.consumed.messages'].points[0].value, 1);
  assert.deepEqual(m['messaging.process.duration'].points[0].attributes, expected);
  assert.equal(m['messaging.process.duration'].descriptor.unit, 's');
});

test('repeated traceparent: the last value wins (kafkajs decodes a repeated key to an array, MQ-D7)', async () => {
  const { rec, eachMessage } = await harness();
  await eachMessage(payload({ traceparent: [Buffer.from(DECOY), Buffer.from(CREATION)] }));
  assert.equal(rec.spans[0].parentSpanContext.spanId, CREATOR);
});

test('ambient span different from the creation context: linked too; link-only: ambient parent, creation link (MQ7)', async () => {
  const { rec } = await harness();
  const ambient = trace.getTracer('app').startSpan('consumer', {}, ROOT_CONTEXT);
  const ctx = trace.setSpan(ROOT_CONTEXT, ambient);
  await context.with(ctx, () => withProcessSpan(payload(), async () => undefined));
  await context.with(ctx, () => withProcessSpan(payload(), () => undefined, { linkOnly: true }));
  await withProcessSpan(payload(), () => undefined, { linkOnly: true });
  ambient.end();
  const [child, linkOnly, root] = rec.spans;
  assert.equal(child.parentSpanContext.spanId, CREATOR);
  assert.deepEqual(child.links.map((l) => l.context.spanId), [CREATOR, ambient.spanContext().spanId]);
  assert.equal(linkOnly.parentSpanContext.spanId, ambient.spanContext().spanId);
  assert.deepEqual(linkOnly.links.map((l) => l.context.spanId), [CREATOR]);
  assert.equal(root.parentSpanContext, undefined);
  assert.deepEqual(root.links.map((l) => l.context.spanId), [CREATOR]);
  // withProcessSpan without a consumer: no group, client id or server.* (as Python without one).
  assert.equal(child.attributes['messaging.consumer.group.name'], undefined);
  assert.equal(child.attributes['server.address'], undefined);
});

test('the factory\'s linkOnly applies to eachMessage and is the withProcessSpan default; a per-call value wins', async () => {
  const { rec, eachMessage, consumer } = await harness({ linkOnly: true });
  await eachMessage(payload());
  await withProcessSpan(payload(), () => undefined, { consumer, linkOnly: false });
  const [auto, explicit] = rec.spans;
  assert.equal(auto.parentSpanContext, undefined);
  assert.equal(explicit.parentSpanContext.spanId, CREATOR);
  assert.equal(explicit.attributes['messaging.consumer.group.name'], 'orders-group', 'the consumer option gives its binding');
});

test('no valid creation context: child of the ambient context (a root without one), no creation link; extra links kept (MQ7, MQ9)', async () => {
  const { rec } = await harness();
  const extra = { traceId: '0af7651916cd43dd8448eb211c8031a0', spanId: 'e000000000000001', traceFlags: TraceFlags.SAMPLED, isRemote: true };
  await withProcessSpan(payload({}), () => undefined, { links: [extra, { traceId: 'bad', spanId: 'x', traceFlags: 0 }] });
  await withProcessSpan({ topic: 'orders', partition: 0, message: consumed({ headers: { traceparent: 'garbage' } }) }, () => undefined);
  await withProcessSpan({ topic: 'orders', partition: -1, message: { value: 'x', offset: 'n/a', headers: 'not-an-object' } }, () => undefined);
  const [withExtra, garbage, odd] = rec.spans;
  assert.equal(withExtra.parentSpanContext, undefined);
  assert.deepEqual(withExtra.links.map((l) => l.context.spanId), ['e000000000000001']);
  assert.deepEqual(garbage.links, []);
  assert.equal(odd.attributes['messaging.destination.partition.id'], undefined);
  assert.equal(odd.attributes['kafka.offset'], undefined);
});

test('a handler failure: ERROR without a description, D15 type (override honored), one record in the span\'s context, no event (MQ11, MQ12)', async () => {
  const failure = Object.assign(new Error('parity handler failure'), { [Symbol.for('otel.error_type')]: 'parity.handler_error' });
  const { rec, eachMessage } = await harness({}, { run: { eachMessage: async () => { throw failure; } } });
  const { records, error } = await captureRecords(() => eachMessage(payload(undefined, { key: 'secret-key', value: Buffer.from('parity-secret-payload') })));
  assert.equal(error, failure, 'the handler\'s error is rethrown to kafkajs');
  const [span] = rec.spans;
  assert.equal(span.status.code, SpanStatusCode.ERROR);
  assert.equal(span.status.message, undefined);
  assert.equal(span.attributes['error.type'], 'parity.handler_error');
  assert.deepEqual(span.events, []);
  const mine = records.filter((r) => r['messaging.system.name'] === 'kafka');
  assert.equal(mine.length, 1);
  const [record] = mine;
  assert.equal(record.msg, 'parity handler failure');
  assert.equal(record.level, 'ERROR');
  assert.equal(record.logger, SCOPE);
  assert.equal(record.span_id, span.spanContext().spanId);
  assert.equal(record['exception.type'], 'parity.handler_error');
  assert.equal(record['exception.message'], 'parity handler failure');
  assert.match(record['exception.stacktrace'], /^parity\.handler_error: parity handler failure\n/);
  assert.equal(record['messaging.destination.name'], 'orders');
  assert.equal(record['messaging.operation.name'], 'process');
  assert.equal(record['error.type'], 'parity.handler_error');
  assert.ok(!JSON.stringify(record).includes('parity-secret') && !JSON.stringify(record).includes('secret-key'));
  const m = await metrics();
  assert.equal(m['messaging.process.duration'].points[0].attributes['error.type'], 'parity.handler_error');
  assert.equal(m['messaging.client.consumed.messages'].points[0].attributes['error.type'], undefined);
});

test('a synchronous throw of a non-Error and a cancellation (AbortError): the first fails, the second stays Unset without a record', async () => {
  const { rec } = await harness();
  const { records } = await captureRecords(async () => {
    assert.throws(() => withProcessSpan(payload(), () => { throw 'text failure'; }), (e) => e === 'text failure');
    await assert.rejects(withProcessSpan(payload(), async () => { throw Object.assign(new Error('stop'), { name: 'AbortError' }); }), /stop/);
  });
  const [thrown, cancelled] = rec.spans;
  assert.equal(thrown.status.code, SpanStatusCode.ERROR);
  assert.equal(thrown.attributes['error.type'], 'Error');
  assert.equal(cancelled.status.code, SpanStatusCode.UNSET);
  assert.equal(cancelled.attributes['error.type'], undefined);
  const mine = records.filter((r) => r['messaging.system.name'] === 'kafka');
  assert.equal(mine.length, 1);
  assert.equal(mine[0].msg, 'text failure');
});

test('withProcessSpan: the result and the span; the span ends when the promise settles; nested for the same message reuses it (MQ17)', async () => {
  const { rec, eachMessage } = await harness({}, {
    run: {
      eachMessage: async (p) => {
        const inner = withProcessSpan(p, (span) => span.spanContext().spanId);
        assert.equal(inner, trace.getActiveSpan().spanContext().spanId);
      },
    },
  });
  await eachMessage(payload());
  assert.equal(rec.spans.length, 1, 'no second span for the same message');
  let ended;
  const p = withProcessSpan(payload(), (span) => new Promise((resolve) => setImmediate(() => {
    ended = rec.ended.includes(span);
    resolve(42);
  })));
  assert.equal(await p, 42);
  assert.equal(ended, false, 'open while the promise is pending');
  assert.equal(rec.ended.length, 2);
  assert.equal(withProcessSpan(payload(), () => 'sync'), 'sync');
});

test('key option and tombstone on the process span; never on metrics', async () => {
  const { rec } = await harness({ recordMessageKey: true });
  await withProcessSpan(payload(undefined, { key: Buffer.from('k1'), value: null }), () => undefined);
  assert.equal(rec.spans[0].attributes['kafka.message.key'], 'k1');
  assert.equal(rec.spans[0].attributes['kafka.message.tombstone'], true);
  const m = await metrics();
  assert.equal(m['messaging.process.duration'].points[0].attributes['kafka.message.key'], undefined);
});

test('destination template: span name and metrics use it, the span keeps the topic', async () => {
  const { rec } = await harness({ destinationTemplate: () => 'orders.*' });
  await withProcessSpan(payload(), () => undefined);
  assert.equal(rec.spans[0].name, 'process orders.*');
  assert.equal(rec.spans[0].attributes['messaging.destination.name'], 'orders');
  assert.equal(rec.spans[0].attributes['messaging.destination.template'], 'orders.*');
  const point = (await metrics())['messaging.client.consumed.messages'].points[0];
  assert.equal(point.attributes['messaging.destination.template'], 'orders.*');
  assert.equal(point.attributes['messaging.destination.name'], undefined);
});

test('unsampled: no span, both consumer points recorded; a disabled package or suppressed context runs the handler untraced', async () => {
  const { rec } = await harness({}, { env: { OTEL_TRACES_SAMPLER: 'always_off' } });
  await withProcessSpan(payload(), () => undefined);
  assert.deepEqual(rec.spans, []);
  const m = await metrics();
  assert.equal(m['messaging.client.consumed.messages'].points[0].value, 1);
  assert.equal(m['messaging.process.duration'].points[0].value.count, 1);
  const suppressed = ROOT_CONTEXT.setValue(Symbol.for('OpenTelemetry SDK Context Key SUPPRESS_TRACING'), true);
  let span;
  context.with(suppressed, () => withProcessSpan(payload(), (s) => { span = s; }));
  assert.equal(span.isRecording(), false);
  await helper.shutdown();
  assert.equal(withProcessSpan(payload(), () => 'untraced'), 'untraced');
});

test('run() without eachMessage (eachBatch) is passed through unchanged', async () => {
  const eachBatch = async () => undefined;
  const { mod } = await harness({}, { run: { eachBatch } });
  assert.equal(mod.runs[0].eachBatch, eachBatch);
  assert.equal(mod.runs[0].eachMessage, undefined);
});

test('OTEL_PROPAGATORS=none: no creation parent or link (MQ6)', async () => {
  const { rec } = await harness({}, { env: { OTEL_PROPAGATORS: 'none' } });
  await withProcessSpan(payload(), () => undefined);
  assert.equal(rec.spans[0].parentSpanContext, undefined);
  assert.deepEqual(rec.spans[0].links, []);
});

test('a bound telemetry without instruments records spans only; a throwing instrument is contained (principle 8)', async () => {
  const { rec } = await harness();
  const tracer = trace.getTracerProvider().getTracer(SCOPE);
  const throwing = { add() { throw new Error('x'); }, record() { throw new Error('x'); } };
  const previous = state.bindTelemetry({ enabled: () => true, tracer: () => tracer, instruments: () => undefined });
  try {
    await withProcessSpan(payload(), () => undefined);
    state.bindTelemetry({ enabled: () => true, tracer: () => tracer, instruments: () => ({ operationDuration: throwing, sentMessages: throwing, consumedMessages: throwing, processDuration: throwing }) });
    await withProcessSpan(payload(), () => undefined);
  } finally {
    state.bindTelemetry(previous);
  }
  assert.equal(rec.ended.length, 2);
  assert.ok(rec.diagnostics.some((l) => l.includes('consumed-message point')));
  assert.ok(rec.diagnostics.some((l) => l.includes('process point')));
});

test('withProcessSpan options fail fast (R8)', async () => {
  await harness();
  assert.throws(() => withProcessSpan(payload(), 'fn'), /fn must be a function, got string/);
  for (const [bad, type] of [[null, 'null'], [undefined, 'undefined'], ['orders', 'string'], [[], 'array']]) {
    assert.throws(() => withProcessSpan(bad, () => 1), new RegExp(`payload must be the \\{ topic, partition, message \\} object, got ${type}`), type);
  }
  assert.throws(() => withProcessSpan(payload(), () => 1, { linkOnly: 'yes' }), /linkOnly must be a boolean, got string/);
  assert.throws(() => withProcessSpan(payload(), () => 1, { links: 'x' }), /links must be an array, got string/);
  assert.throws(() => withProcessSpan(payload(), () => 1, { other: 1 }), /unknown key\(s\) other/);
  assert.throws(() => withProcessSpan(payload(), () => 1, []), /options must be an object, got array/);
});
