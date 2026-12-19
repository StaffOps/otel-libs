'use strict';
// The defensive paths (AGENTS.md principle 8: a helper failure never reaches the
// application) and the shapes kafkajs never produces but an app or a later
// kafkajs could: a span or point that cannot be completed, a tracer that throws,
// a non-array send result, objects instrumented twice, the instrumentation's
// module definition (review of MX9, item M3).
const test = require('node:test');
const assert = require('node:assert/strict');
const { context, ROOT_CONTEXT, trace } = require('@opentelemetry/api');
const helper = require('@staffops/otel-helper');
const testing = require('@staffops/otel-helper/testing');
const { kafkaInstrumentation, withProcessSpan } = require('@staffops/otel-helper-kafka');
const ki = require('../dist/internal/kafka-instrumentation.js');
const send = require('../dist/internal/send.js');
const proc = require('../dist/internal/process.js');
const state = require('../dist/internal/state.js');
const { SCOPE, captureRecords, consumed, fakeKafkajs, start } = require('./fixtures/fakes.cjs');

test.afterEach(async () => {
  await helper.shutdown().catch(() => undefined);
  testing.reset();
});

const CALL = { binding: state.NO_BINDING, linkOnly: false, links: [] };
const PAYLOAD = () => ({ topic: 'orders', partition: 0, message: consumed() });
const REQUEST = () => ({ topic: 't', messages: [{ value: 'x' }] });

/** A telemetry whose tracer and instruments are given; the previous binding is restored by the returned function. */
function bind(tracer, instruments) {
  const previous = state.bindTelemetry({ enabled: () => true, tracer: () => tracer(), instruments: () => instruments() });
  return () => state.bindTelemetry(previous);
}

const throwingInstrument = { add() { throw new Error('x'); }, record() { throw new Error('x'); } };
const throwingInstruments = () => ({ operationDuration: throwingInstrument, sentMessages: throwingInstrument, consumedMessages: throwingInstrument, processDuration: throwingInstrument });

/** A tracer whose spans throw on end(). */
function endThrowingTracer() {
  const real = trace.getTracerProvider().getTracer(SCOPE);
  return {
    startSpan(...args) {
      const span = real.startSpan(...args);
      span.end = () => {
        throw new Error('end');
      };
      return span;
    },
  };
}

test('send: a second end() does nothing; throwing instruments and a throwing span end are contained; a non-array result', async () => {
  const rec = start(kafkaInstrumentation());
  const tracer = trace.getTracerProvider().getTracer(SCOPE);
  const restore = bind(() => tracer, throwingInstruments);
  try {
    const telemetry = { enabled: () => true, tracer: () => tracer, instruments: throwingInstruments };
    const s = send.startSend(telemetry, 'send', REQUEST(), state.NO_BINDING, ROOT_CONTEXT);
    s.send.end(false, undefined, 'not an array');
    s.send.end(true, new Error('again'), undefined);
    assert.equal(s.send.span.attributes['error.type'], undefined, 'the second end() changed nothing');
    assert.equal(s.send.span.attributes['messaging.destination.partition.id'], undefined);
    const t2 = { enabled: () => true, tracer: endThrowingTracer, instruments: () => undefined };
    send.startSend(t2, 'send', REQUEST(), state.NO_BINDING, ROOT_CONTEXT).send.end(false, undefined, []);
  } finally {
    restore();
  }
  assert.ok(rec.diagnostics.some((l) => l.includes('a Kafka send point was not recorded')));
  assert.ok(rec.diagnostics.some((l) => l.includes('a Kafka send span or point was not completed')));
});

test('send: a tracer that throws at start runs the call untraced, reported once', async () => {
  const instrumentation = kafkaInstrumentation();
  const rec = start(instrumentation);
  const mod = fakeKafkajs({ send: () => Promise.resolve('not an array') });
  ki.registry.children(instrumentation)[0].patchEntry(mod, '2.2.4');
  const producer = new mod.Kafka({ brokers: ['h:1'] }).producer();
  assert.equal(await producer.send(REQUEST()), 'not an array', 'a non-array result is returned and ends the span');
  assert.equal(rec.ended.length, 1);
  const restore = bind(() => {
    throw new Error('tracer');
  }, () => undefined);
  try {
    assert.equal(await producer.send(REQUEST()), 'not an array');
  } finally {
    restore();
  }
  assert.equal(mod.calls.length, 2);
  assert.ok(rec.diagnostics.some((l) => l.includes('a Kafka send is not traced')));
});

test('process: a second end() does nothing; a throwing span end is contained; a record without a topic; a tracer that throws at start', async () => {
  const rec = start(kafkaInstrumentation());
  const tracer = trace.getTracerProvider().getTracer(SCOPE);
  const telemetry = { enabled: () => true, tracer: () => tracer, instruments: () => undefined };
  const open = proc.startProcess(telemetry, PAYLOAD(), CALL, ROOT_CONTEXT);
  open.end(false, undefined);
  open.end(true, new Error('again'));
  assert.equal(open.span.attributes['error.type'], undefined);
  proc.startProcess({ ...telemetry, tracer: endThrowingTracer }, PAYLOAD(), CALL, ROOT_CONTEXT).end(false, undefined);
  assert.ok(rec.diagnostics.some((l) => l.includes('a Kafka process span or point was not completed')));
  // A failure of a message without a topic: the record has no messaging.destination.name.
  const { records } = await captureRecords(async () => {
    const noTopic = proc.startProcess(telemetry, { partition: 0, message: consumed() }, CALL, ROOT_CONTEXT);
    assert.equal(noTopic.span.name, 'process');
    noTopic.end(true, new Error('no topic'));
  });
  const mine = records.filter((r) => r['messaging.system.name'] === 'kafka');
  assert.equal(mine.length, 1);
  assert.equal(mine[0]['messaging.destination.name'], undefined);
  const restore = bind(() => {
    throw new Error('tracer');
  }, () => undefined);
  try {
    assert.equal(withProcessSpan(PAYLOAD(), () => 'untraced'), 'untraced');
  } finally {
    restore();
  }
  assert.ok(rec.diagnostics.some((l) => l.includes('processed untraced because a span rule failed')));
});

test('process record text: an Error whose message is not a string or whose getter throws, a value whose String() throws', async () => {
  start(kafkaInstrumentation());
  const weird = new Error('x');
  Object.defineProperty(weird, 'message', { value: 42 });
  const throwing = new Error('y');
  Object.defineProperty(throwing, 'message', { get() { throw new Error('getter'); } });
  const unprintable = { toString() { throw new Error('toString'); } };
  const { records } = await captureRecords(async () => {
    for (const err of [weird, throwing, unprintable]) {
      assert.throws(() => withProcessSpan(PAYLOAD(), () => { throw err; }));
    }
  });
  const mine = records.filter((r) => r['messaging.system.name'] === 'kafka');
  assert.equal(mine.length, 3);
  assert.ok(mine.every((r) => !r.msg && !r['exception.message']), JSON.stringify(mine));
});

test('instrumentation: objects of other shapes, objects instrumented twice, a client method that is not a wrapper, new Kafka() without a config', async () => {
  const instrumentation = kafkaInstrumentation();
  const rec = start(instrumentation);
  const mod = fakeKafkajs();
  const shared = { send: async () => [], transaction: async () => 'not an object', run: async () => undefined };
  mod.Kafka.prototype.producer = function producer() {
    return shared;
  };
  mod.Kafka.prototype.consumer = function consumer() {
    return shared;
  };
  const nulls = fakeKafkajs();
  nulls.Kafka.prototype.producer = function producer() {
    return null;
  };
  const c = ki.registry.children(instrumentation)[0];
  c.patchEntry(mod, '2.2.4');
  c.patchEntry(nulls, '2.2.4');
  const client = new mod.Kafka();
  assert.deepEqual(ki.bindingOf(client), { address: undefined, clientId: undefined, group: undefined });
  // The same object returned twice: its methods are wrapped once.
  const p1 = client.producer();
  const sendOnce = p1.send;
  const p2 = client.producer();
  assert.equal(p2.send, sendOnce);
  assert.equal(await p2.transaction(), 'not an object');
  const runOnce = client.consumer({ groupId: 'g' }).run;
  assert.equal(client.consumer({ groupId: 'g' }).run, runOnce);
  assert.equal(new nulls.Kafka({ brokers: ['h:1'] }).producer(), null);
  // An app's own method on the client (not a shimmer wrapper) that calls the patched one: still instrumented.
  const other = new mod.Kafka({ brokers: ['h:1'] });
  const viaPrototype = Object.getPrototypeOf(Object.getPrototypeOf(other)).producer;
  other.producer = function producer(...args) {
    return viaPrototype.apply(this, args);
  };
  await other.producer().send({ topic: 'own', messages: [{ value: 'x' }] });
  assert.ok(rec.spans.some((s) => s.name === 'send own'));
  assert.ok(!rec.diagnostics.some((l) => l.includes('wrapped by another instrumentation')));
});

test('the module definition\'s patch and unpatch hooks drive patchEntry / unpatchEntry', () => {
  const c = ki.registry.children(kafkaInstrumentation())[0];
  const [definition] = c.getModuleDefinitions();
  assert.equal(definition.name, 'kafkajs');
  const mod = fakeKafkajs();
  const { Kafka } = mod;
  assert.equal(definition.patch(mod, '2.2.4'), mod);
  assert.notEqual(mod.Kafka, Kafka);
  definition.unpatch(mod);
  assert.equal(mod.Kafka, Kafka);
});

test('eachMessage started inside an application span: no ambient link, no leaked baggage, no parent with link-only (MQ7, MQ-D8)', async () => {
  const { propagation } = require('@opentelemetry/api');
  for (const linkOnly of [false, true]) {
    const instrumentation = kafkaInstrumentation({ linkOnly });
    const rec = start(instrumentation);
    const mod = fakeKafkajs();
    ki.registry.children(instrumentation)[0].patchEntry(mod, '2.2.4');
    let seen = 'unset';
    const consumer = new mod.Kafka({ brokers: ['h:1'] }).consumer({ groupId: 'g' });
    const app = trace.getTracer('app').startSpan('app-start', {}, ROOT_CONTEXT);
    const appCtx = propagation.setBaggage(trace.setSpan(ROOT_CONTEXT, app), propagation.createBaggage({ leaked: { value: 'yes' } }));
    // kafkajs's fetch loop inherits the context run() was called in; the fake calls eachMessage from it too.
    await context.with(appCtx, () => consumer.run({ eachMessage: async () => { seen = propagation.getActiveBaggage()?.getEntry('leaked')?.value; } }));
    await context.with(appCtx, () => mod.runs[0].eachMessage(PAYLOAD()));
    app.end();
    const [span] = rec.spans;
    assert.equal(span.parentSpanContext, undefined, `linkOnly=${linkOnly}: a root (the raw message has no creation context)`);
    assert.deepEqual(span.links, [], `linkOnly=${linkOnly}: no link to the span run() was called in`);
    assert.equal(seen, undefined, `linkOnly=${linkOnly}: no baggage of the run() context`);
    await helper.shutdown();
    testing.reset();
  }
});
