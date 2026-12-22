'use strict';
// The factory and the instrumentation (specs/messaging-instrumentation MQ1,
// MQ16, MQ17; design MQ-D2, MQ-D16, MQ-D17): options (contract R8), the shared
// instance, the patch targets of the kafkajs entry, the version gate, a target
// of another shape, another instrumentation's wrapper (at patch time and after
// it), unpatch, the scope and schema URL, setup() refusing contrib
// instrumentation-kafkajs next to the package.
const test = require('node:test');
const assert = require('node:assert/strict');
const { trace } = require('@opentelemetry/api');
const { isWrapped } = require('@opentelemetry/instrumentation');
const helper = require('@staffops/otel-helper');
const testing = require('@staffops/otel-helper/testing');
const { kafkaInstrumentation, withOutbox, withSendLinks } = require('@staffops/otel-helper-kafka');
const ki = require('../dist/internal/kafka-instrumentation.js');
const proc = require('../dist/internal/process.js');
const { settings } = require('../dist/internal/state.js');
const { fakeKafkajs, start } = require('./fixtures/fakes.cjs');

test.afterEach(async () => {
  await helper.shutdown().catch(() => undefined);
  testing.reset();
});

const child = () => ki.registry.children(kafkaInstrumentation())[0];

/** Diagnostics written while `fn` runs. */
function diagnostics(fn) {
  const lines = [];
  testing.reset();
  testing.setDiagnosticSink((line) => lines.push(line));
  fn();
  return lines;
}

/** A shimmer-shaped foreign wrapper (contrib instrumentation-kafkajs wraps the prototype methods so). */
function foreignWrap(holder, name) {
  const original = holder[name];
  const wrapped = function foreign(...args) {
    return original.apply(this, args);
  };
  Object.assign(wrapped, { __original: original, __unwrap() { holder[name] = original; }, __wrapped: true });
  holder[name] = wrapped;
}

test('options: booleans and a template function; unknown keys and non-objects fail fast (R8); the last call applies', () => {
  assert.throws(() => kafkaInstrumentation({ recordMessageKey: 'yes' }), /recordMessageKey must be a boolean, got string/);
  assert.throws(() => kafkaInstrumentation({ linkOnly: 1 }), /linkOnly must be a boolean, got number/);
  assert.throws(() => kafkaInstrumentation({ destinationTemplate: 'orders' }), /destinationTemplate must be a function/);
  assert.throws(() => kafkaInstrumentation({ record_message_key: true }), /unknown key\(s\) record_message_key/);
  assert.throws(() => kafkaInstrumentation(null), /options must be an object, got null/);
  assert.throws(() => kafkaInstrumentation(new Map()), /options must be an object/);
  const template = (t) => t;
  kafkaInstrumentation({ recordMessageKey: true, linkOnly: true, destinationTemplate: template, other: undefined });
  assert.deepEqual({ ...settings }, { recordMessageKey: true, linkOnly: true, destinationTemplate: template });
  kafkaInstrumentation(Object.create(null));
  assert.deepEqual({ ...settings }, { recordMessageKey: false, linkOnly: false, destinationTemplate: undefined });
});

test('withOutbox and withSendLinks fail fast on invalid arguments (R8)', () => {
  assert.throws(() => withOutbox('traceparent', () => 1), /stored must be the object storeContext\(\) returned, got string/);
  assert.throws(() => withOutbox(null, () => 1), /got null/);
  assert.throws(() => withOutbox([], () => 1), /got array/);
  assert.throws(() => withOutbox({}, 1), /fn must be a function, got number/);
  assert.throws(() => withSendLinks('x', () => 1), /links must be an array, got string/);
  assert.throws(() => withSendLinks([], undefined), /fn must be a function, got undefined/);
  assert.equal(withSendLinks(undefined, () => 'ok'), 'ok', 'no links: an empty scope');
});

test('one shared instrumentation per process; the result covers contrib instrumentation-kafkajs', () => {
  const a = kafkaInstrumentation();
  const b = kafkaInstrumentation();
  assert.notEqual(a, b);
  assert.equal(ki.registry.children(a)[0], ki.registry.children(b)[0]);
  assert.deepEqual([...a.libraries], ['kafkajs']);
  assert.deepEqual([...a.coveredInstrumentations], ['@opentelemetry/instrumentation-kafkajs']);
  assert.equal(a.instrumentationName, '@staffops/otel-helper-kafka');
  assert.equal(a.instrumentationVersion, ki.VERSION);
});

test('setup() refuses contrib instrumentation-kafkajs next to the package (MQ17)', () => {
  testing.reset();
  testing.setDiagnosticSink(() => undefined);
  const contrib = { instrumentationName: '@opentelemetry/instrumentation-kafkajs', instrumentationVersion: '1', enable() {}, disable() {}, setTracerProvider() {}, setMeterProvider() {}, setConfig() {}, getConfig: () => ({}) };
  assert.throws(() => helper.setup({ instrumentations: [kafkaInstrumentation(), contrib] }), /two instrumentations/);
});

test('patch: the Kafka class (a subclass recording the configuration) and Kafka.prototype.producer / consumer; unpatch restores them', () => {
  const mod = fakeKafkajs();
  const { Kafka } = mod;
  const { producer, consumer } = Kafka.prototype;
  const c = child();
  c.patchEntry(mod, '2.2.4');
  assert.notEqual(mod.Kafka, Kafka);
  assert.ok(isWrapped(mod.Kafka));
  assert.ok(isWrapped(Kafka.prototype.producer) && isWrapped(Kafka.prototype.consumer));
  const client = new mod.Kafka({ brokers: ['h.example.com:1'], clientId: 'c' });
  assert.ok(client instanceof Kafka, 'instances are still kafkajs clients');
  assert.equal(mod.Kafka.name, 'Kafka');
  assert.deepEqual(ki.bindingOf(client), { address: { host: 'h.example.com', port: 1 }, clientId: 'c', group: undefined });
  c.patchEntry(mod, '2.2.4');
  assert.equal(Kafka.prototype.producer.__original, producer, 'a second patch does not wrap twice');
  c.unpatchEntry(mod);
  assert.equal(mod.Kafka, Kafka);
  assert.equal(Kafka.prototype.producer, producer);
  assert.equal(Kafka.prototype.consumer, consumer);
  c.unpatchEntry(mod);
  c.unpatchEntry(undefined);
});

test('outside the tested versions: one diagnostics line, nothing patched', () => {
  const mod = fakeKafkajs();
  const { Kafka } = mod;
  const lines = diagnostics(() => {
    child().patchEntry(mod, '2.3.0-beta.3');
    child().patchEntry(mod, undefined);
  });
  assert.equal(mod.Kafka, Kafka);
  assert.equal(lines.length, 1, lines.join('\n'));
  assert.match(lines[0], /kafkajs 2\.3\.0-beta\.3 is outside the tested versions 2\.0 to 2\.2/);
  ki.reportUnsupported(7);
});

test('a kafkajs entry of another shape: one line, nothing patched', () => {
  const lines = diagnostics(() => {
    child().patchEntry({}, '2.2.4');
    child().patchEntry({ Kafka: class { producer() {} } }, '2.2.4');
  });
  assert.equal(lines.length, 1);
  assert.match(lines[0], /no Kafka class of the expected shape/);
});

test('a prototype method wrapped by another instrumentation at patch time: not patched, one line naming it (MQ17)', () => {
  const mod = fakeKafkajs();
  const { Kafka } = mod;
  foreignWrap(Kafka.prototype, 'consumer');
  const lines = diagnostics(() => child().patchEntry(mod, '2.2.4'));
  assert.equal(mod.Kafka, Kafka);
  assert.ok(!isWrapped(Kafka.prototype.producer));
  assert.equal(lines.length, 1);
  assert.match(lines[0], /Kafka\.prototype\.consumer is wrapped by another instrumentation/);
});

test('another instrumentation wrapping after the package: its producers and consumers are left to it, one line (MQ17)', async () => {
  const instrumentation = kafkaInstrumentation();
  const rec = start(instrumentation);
  const mod = fakeKafkajs();
  ki.registry.children(instrumentation)[0].patchEntry(mod, '2.2.4');
  foreignWrap(mod.Kafka.prototype, 'producer');
  const producer = new mod.Kafka({ brokers: ['h:1'] }).producer();
  await producer.send({ topic: 't', messages: [{ value: 'x' }] });
  assert.deepEqual(rec.spans, []);
  assert.ok(rec.diagnostics.some((l) => l.includes('Kafka.prototype.producer is wrapped by another instrumentation')));
});

test('a patch that throws is contained: reported once (type only), restored, the module returned', () => {
  const mod = fakeKafkajs();
  const { Kafka } = mod;
  const exports = new Proxy(mod, {
    defineProperty() {
      throw new Error('parity-secret');
    },
  });
  let returned;
  const lines = diagnostics(() => {
    returned = child().patchEntry(exports, '2.2.4');
  });
  assert.equal(returned, exports);
  assert.equal(mod.Kafka, Kafka);
  assert.ok(!isWrapped(Kafka.prototype.producer), 'the prototype wrap was restored');
  assert.equal(lines.length, 1);
  assert.match(lines[0], /could not be patched/);
  assert.ok(!lines[0].includes('parity-secret'));
});

test('producer() / consumer() of other shapes, a transaction that is not a promise, run() without a config', async () => {
  const instrumentation = kafkaInstrumentation();
  const rec = start(instrumentation);
  const mod = fakeKafkajs();
  mod.Kafka.prototype.producer = function producer() {
    return { send: async () => [], transaction: () => 'not a promise' };
  };
  const odd = fakeKafkajs();
  odd.Kafka.prototype.producer = function producer() {
    return { sendBatch: 'not a function' };
  };
  odd.Kafka.prototype.consumer = function consumer() {
    return 'not an object';
  };
  const c = ki.registry.children(instrumentation)[0];
  c.patchEntry(mod, '2.2.4');
  c.patchEntry(odd, '2.2.4');
  const client = new mod.Kafka({ brokers: ['h:1'] });
  const producer = client.producer();
  assert.equal(producer.transaction(), 'not a promise');
  await producer.send({ topic: 't', messages: [{ value: 'x' }] });
  assert.equal(rec.spans.length, 1);
  const oddClient = new odd.Kafka({ brokers: ['h:1'] });
  assert.equal(oddClient.consumer({ groupId: 'g' }), 'not an object');
  assert.deepEqual(oddClient.producer(), { sendBatch: 'not a function' });
  const consumer = client.consumer({ groupId: 'g' });
  await consumer.run();
  await consumer.run('x');
  assert.deepEqual(mod.runs, [undefined, 'x'], 'passed through unchanged');
});

test('wrapEachMessage: a failing binding read runs the handler untraced, reported once', async () => {
  const lines = [];
  testing.reset();
  testing.setDiagnosticSink((line) => lines.push(line));
  const wrapped = proc.wrapEachMessage(async (p) => p.topic, () => { throw new Error('x'); });
  assert.equal(await wrapped({ topic: 't' }), 't');
  assert.ok(lines.some((l) => l.includes('processed untraced')));
});

test('schemaTracerProvider: tracers get the 1.45 schema URL; other members are forwarded', () => {
  const calls = [];
  const provider = {
    getTracer: (...args) => {
      calls.push(args);
      return trace.getTracer('x');
    },
    extra: 7,
    method() {
      return this;
    },
  };
  const wrapped = ki.schemaTracerProvider(provider);
  wrapped.getTracer('n', '1', { schemaUrl: 'old', other: true });
  assert.deepEqual(calls[0], ['n', '1', { schemaUrl: 'https://opentelemetry.io/schemas/1.45.0', other: true }]);
  assert.equal(wrapped.extra, 7);
  assert.equal(wrapped.method(), provider);
});

test('the package\'s own failures are contained: a producer, a transaction, a client config and an unpatch that throw (principle 8)', async () => {
  const instrumentation = kafkaInstrumentation();
  const rec = start(instrumentation);
  const mod = fakeKafkajs();
  const throwing = (o, key) => Object.defineProperty(o, key, { get() { throw new Error('parity-secret'); }, enumerable: false });
  mod.Kafka.prototype.producer = function producer() {
    return throwing({ send: async () => [] }, 'transaction');
  };
  const odd = fakeKafkajs();
  odd.Kafka.prototype.producer = function producer() {
    return { transaction: async () => throwing({}, 'send') };
  };
  odd.Kafka.prototype.consumer = function consumer() {
    return null;
  };
  const c = ki.registry.children(instrumentation)[0];
  c.patchEntry(mod, '2.2.4');
  c.patchEntry(odd, '2.2.4');
  assert.ok(new mod.Kafka({ brokers: ['h:1'] }).producer(), 'the producer is returned');
  const oddClient = new odd.Kafka({ brokers: ['h:1'] });
  assert.ok(await oddClient.producer().transaction(), 'the transaction is returned');
  assert.equal(oddClient.consumer({ groupId: 'g' }), null);
  // A config whose brokers getter throws on the package's read (the fake constructor reads it first).
  let reads = 0;
  const config = Object.defineProperty({}, 'brokers', {
    enumerable: true,
    get() {
      reads += 1;
      if (reads > 1) throw new Error('parity-secret');
      return ['h:1'];
    },
  });
  assert.ok(new mod.Kafka(config));
  mod.Kafka.__unwrap = () => {
    throw new Error('parity-secret');
  };
  c.unpatchEntry(mod);
  for (const text of ['a Kafka producer is not traced', 'a Kafka transaction is not traced', 'client\'s address is not recorded', 'could not be restored']) {
    assert.ok(rec.diagnostics.some((l) => l.includes(text)), `${text}: ${rec.diagnostics.join('\n')}`);
  }
  assert.ok(!rec.diagnostics.join('\n').includes('parity-secret'), 'type only');
});
