'use strict';
// Against a real broker (specs/messaging-instrumentation MX9; CI: the kafka
// service of the node-test job, KRaft, topic auto-creation off): the address
// of PARITY_KAFKA_BOOTSTRAP (host:port). Without it the tests skip;
// PARITY_REQUIRE_KAFKA makes that a failure. Each test creates its own topics
// and group. kafkajs is loaded before setup(), so the re-require of its cached
// entry is what patches it (the order of the parity runner); the `Kafka` class
// is read from the module after setup() (the patched constructor records the
// brokers). The shared cases are in parity/cases.json (kafka_message).
const test = require('node:test');
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const { context, ROOT_CONTEXT, SpanKind, SpanStatusCode, trace } = require('@opentelemetry/api');
const helper = require('@staffops/otel-helper');
const testing = require('@staffops/otel-helper/testing');
const { kafkaInstrumentation, withProcessSpan } = require('@staffops/otel-helper-kafka');
const { captureRecords, metrics, start } = require('./fixtures/fakes.cjs');

const ADDRESS = process.env.PARITY_KAFKA_BOOTSTRAP;
const REQUIRE = Boolean(process.env.PARITY_REQUIRE_KAFKA);
const skip = ADDRESS ? false : 'PARITY_KAFKA_BOOTSTRAP unset (a Kafka broker, host:port)';
const SUPPRESSED = ROOT_CONTEXT.setValue(Symbol.for('OpenTelemetry SDK Context Key SUPPRESS_TRACING'), true);

test('a Kafka broker is configured when it is required', () => {
  if (REQUIRE) assert.ok(ADDRESS, 'PARITY_REQUIRE_KAFKA is set but PARITY_KAFKA_BOOTSTRAP is not');
});

// The application's kafkajs, loaded before the package is enabled.
const kafkajs = ADDRESS ? require('kafkajs') : undefined;
const instrumentation = kafkaInstrumentation();

test.afterEach(async () => {
  await helper.shutdown().catch(() => undefined);
  testing.reset();
});

const [HOST, PORT] = (ADDRESS ?? 'localhost:9092').split(':');
const unique = (prefix) => `${prefix}.${crypto.randomBytes(4).toString('hex')}`;

/** A client the helper does not trace (set-up): admin calls are never instrumented. */
async function createTopic(topic, configEntries = []) {
  const admin = new kafkajs.Kafka({ brokers: [ADDRESS], logLevel: kafkajs.logLevel.NOTHING }).admin();
  await admin.connect();
  try {
    await admin.createTopics({ waitForLeaders: true, topics: [{ topic, numPartitions: 1, replicationFactor: 1, configEntries }] });
  } finally {
    await admin.disconnect();
  }
}

/** A client of the patched class, after setup(). */
const client = () => new kafkajs.Kafka({ brokers: [ADDRESS], clientId: 'otelhelper-test', logLevel: kafkajs.logLevel.NOTHING });

/** Runs a consumer of `topic` with `run(done, consumer)` until `done` is called or 60 s pass. */
async function consume(topic, group, run) {
  const consumer = client().consumer({ groupId: group });
  await consumer.connect();
  await consumer.subscribe({ topics: [topic], fromBeginning: true });
  let done;
  const finished = new Promise((resolve) => {
    done = resolve;
  });
  const timer = setTimeout(() => done(new Error('no message within 60 s')), 60_000);
  try {
    await consumer.run(run(done, consumer));
    const outcome = await finished;
    if (outcome instanceof Error) throw outcome;
  } finally {
    clearTimeout(timer);
    await consumer.disconnect();
  }
}

test('send then eachMessage: PRODUCER and CONSUMER spans, the process span a child of the send span and linked to it (MQ2-MQ7)', { skip, timeout: 120_000 }, async () => {
  const topic = unique('otelhelper.kafka.send');
  await createTopic(topic);
  const rec = start(instrumentation);
  const producer = client().producer({ allowAutoTopicCreation: false });
  await producer.connect();
  const app = trace.getTracer('app').startSpan('app', {}, ROOT_CONTEXT);
  const message = { key: 'k', value: 'parity-secret-payload', headers: { 'x-app': '1', 'x-secret': 'parity-secret-header' } };
  const sent = await context.with(trace.setSpan(ROOT_CONTEXT, app), () => producer.send({ topic, messages: [message] }));
  app.end();
  await producer.disconnect();
  assert.equal(sent.length, 1);
  assert.deepEqual(Object.keys(message.headers), ['x-app', 'x-secret'], 'the caller\'s headers are not mutated');
  let received;
  await consume(topic, unique('otelhelper.group'), (done) => ({
    eachMessage: async ({ message: m }) => {
      received = Object.keys(m.headers).sort();
      done(true);
    },
  }));
  assert.deepEqual(received, ['traceparent', 'x-app', 'x-secret']);
  const [send, processSpan] = rec.spans;
  assert.deepEqual(rec.spans.map((s) => s.name), [`send ${topic}`, `process ${topic}`]);
  assert.equal(send.kind, SpanKind.PRODUCER);
  assert.equal(send.parentSpanContext.spanId, app.spanContext().spanId);
  assert.equal(send.attributes['server.address'], HOST);
  assert.equal(send.attributes['server.port'], Number(PORT));
  assert.equal(send.attributes['messaging.client.id'], 'otelhelper-test');
  assert.equal(send.attributes['messaging.destination.partition.id'], '0');
  assert.ok(Number.isInteger(send.attributes['kafka.offset']));
  assert.equal(processSpan.kind, SpanKind.CONSUMER);
  assert.equal(processSpan.parentSpanContext.spanId, send.spanContext().spanId);
  assert.deepEqual(processSpan.links.map((l) => l.context.spanId), [send.spanContext().spanId]);
  assert.equal(processSpan.attributes['kafka.offset'], send.attributes['kafka.offset']);
  assert.ok(processSpan.attributes['messaging.consumer.group.name'].startsWith('otelhelper.group.'));
  const m = await metrics();
  const dump = JSON.stringify({ s: rec.spans.map((s) => s.attributes), m: Object.values(m).map((x) => x.points.map((p) => p.attributes)), d: rec.diagnostics });
  assert.ok(!dump.includes('parity-secret'), 'MQ18: no header value or payload');
  assert.equal(m['messaging.client.consumed.messages'].points[0].value, 1);
});

test('a record over the topic\'s max.message.bytes: ERROR with MESSAGE_TOO_LARGE through the kafkajs cause chain (MQ11, MQ-D21)', { skip, timeout: 120_000 }, async () => {
  const topic = unique('otelhelper.kafka.small');
  await createTopic(topic, [{ name: 'max.message.bytes', value: '1024' }]);
  const rec = start(instrumentation);
  const producer = client().producer({ allowAutoTopicCreation: false, retry: { retries: 0 } });
  await producer.connect();
  const { records, error } = await captureRecords(() => producer.send({ topic, compression: kafkajs.CompressionTypes.None, messages: [{ value: crypto.randomBytes(2048) }] }));
  await producer.disconnect();
  assert.ok(error, 'the broker refuses the record');
  const [span] = rec.spans;
  assert.equal(span.status.code, SpanStatusCode.ERROR);
  assert.equal(span.attributes['error.type'], 'MESSAGE_TOO_LARGE');
  assert.deepEqual(records.filter((r) => r['messaging.system.name'] === 'kafka'), [], 'a send failure writes no record');
});

test('eachBatch with withProcessSpan (the consumer\'s binding) and a failing handler: one record; a raw send under suppression has no span', { skip, timeout: 120_000 }, async () => {
  const topic = unique('otelhelper.kafka.batch');
  await createTopic(topic);
  const rec = start(instrumentation);
  const producer = client().producer({ allowAutoTopicCreation: false });
  await producer.connect();
  await context.with(SUPPRESSED, () => producer.send({ topic, messages: [{ value: 'raw' }] }));
  await producer.disconnect();
  assert.deepEqual(rec.spans, [], 'suppressed: no send span');
  const group = unique('otelhelper.group');
  const { records } = await captureRecords(async () => {
    await consume(topic, group, (done, consumer) => ({
      eachBatch: async ({ batch }) => {
        for (const message of batch.messages) {
          await withProcessSpan({ topic: batch.topic, partition: batch.partition, message }, async () => {
            throw Object.assign(new Error('handler failed'), { [Symbol.for('otel.error_type')]: 'test.failure' });
          }, { consumer }).catch(() => undefined);
        }
        done(true);
      },
    }));
  });
  assert.deepEqual(rec.spans.map((s) => s.name), [`process ${topic}`]);
  const [span] = rec.spans;
  assert.equal(span.parentSpanContext, undefined, 'no creation context in a raw message');
  assert.equal(span.attributes['error.type'], 'test.failure');
  assert.equal(span.attributes['messaging.consumer.group.name'], group, 'the consumer option gives its group');
  const mine = records.filter((r) => r['messaging.system.name'] === 'kafka');
  assert.equal(mine.length, 1);
  assert.equal(mine[0].span_id, span.spanContext().spanId);
});
