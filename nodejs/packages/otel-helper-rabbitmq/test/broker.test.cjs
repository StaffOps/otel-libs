'use strict';
// Against a real RabbitMQ broker (specs/messaging-instrumentation MX10; the CI service of the node-test job):
// PARITY_RABBITMQ_URI. Without it the tests skip; PARITY_REQUIRE_RABBITMQ makes that a failure. amqplib is
// required after the first setup(), so its files are patched on load (lib/connect.js included: the configured
// address). The shared cases are in parity/cases.json (amqp_message); these add the confirm close reasons, the
// real round trip of the automatic consume path and the gauge's 404 against the broker. Test queues are
// exclusive and auto-delete (RabbitMQ 4 deprecates transient non-exclusive queues).
const test = require('node:test');
const assert = require('node:assert/strict');
const { context, ROOT_CONTEXT, SpanStatusCode, trace } = require('@opentelemetry/api');
const helper = require('@staffops/otel-helper');
const testing = require('@staffops/otel-helper/testing');
const amqp = require('@staffops/otel-helper-rabbitmq');
const { captureRecords, metrics, start } = require('./fixtures/fakes.cjs');

const URI = process.env.PARITY_RABBITMQ_URI;
const REQUIRE = Boolean(process.env.PARITY_REQUIRE_RABBITMQ);
const skip = URI ? false : 'PARITY_RABBITMQ_URI unset (a RabbitMQ broker)';
const instrumentation = amqp.rabbitmqInstrumentation();

test('a RabbitMQ broker is configured when it is required', () => {
  if (REQUIRE) assert.ok(URI, 'PARITY_REQUIRE_RABBITMQ is set but PARITY_RABBITMQ_URI is not');
});

test.afterEach(async () => {
  await helper.shutdown().catch(() => undefined);
  testing.reset();
});

/** The host and port of the URI ("configured"). */
function configured() {
  const url = new URL(URI);
  return [url.hostname.replace(/^\[|\]$/g, ''), Number(url.port || 5672)];
}

/** Sets the helper up and opens a connection, closed after the test whatever its outcome; returns the recorder and the connection. */
async function connect(t, env = {}) {
  const rec = start(instrumentation, env);
  const amqplib = require('amqplib');
  const conn = await amqplib.connect(URI);
  conn.on('error', () => {});
  t.after(() => conn.close().catch(() => {}));
  return { rec, conn };
}

/** Polls `get` until a message arrives (at most 10 s). */
async function getOne(ch, queue) {
  const deadline = Date.now() + 10_000;
  while (Date.now() < deadline) {
    const msg = await ch.get(queue, { noAck: false });
    if (msg) return msg;
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
  throw new Error(`no message on ${queue} within 10 s`);
}

test('publish then the automatic consume span: configured address, child of the send span, settlement (MQ2, MQ6, MQ13)', { skip }, async (t) => {
  const { rec, conn } = await connect(t);
  const ch = await conn.createChannel();
  const { queue } = await ch.assertQueue('', { exclusive: true, autoDelete: true });
  const app = trace.getTracer('app').startSpan('app', {}, ROOT_CONTEXT);
  context.with(trace.setSpan(ROOT_CONTEXT, app), () => ch.sendToQueue(queue, Buffer.from('parity-secret-payload'), {
    messageId: 'mid', headers: { 'x-secret': 'parity-secret-header' },
  }));
  app.end();
  const done = new Promise((resolve) => {
    void ch.consume(queue, (msg) => {
      ch.nack(msg, false, false);
      resolve(msg);
    });
  });
  const msg = await done;
  await new Promise((resolve) => setTimeout(resolve, 50));
  const [send, processSpan] = rec.spans;
  assert.equal(send.name, 'publish amq.default');
  assert.equal(send.parentSpanContext.spanId, app.spanContext().spanId);
  assert.deepEqual([send.attributes['server.address'], send.attributes['server.port']], configured());
  assert.equal(processSpan.name, 'process', 'a server-named queue: plain process (MQ5)');
  assert.equal(processSpan.attributes['messaging.destination.anonymous'], true);
  assert.equal(processSpan.attributes['messaging.destination.name'], queue, 'the RPC-reply pattern keeps the routing key (MX14 H1)');
  assert.equal(processSpan.parentSpanContext.spanId, send.spanContext().spanId);
  assert.equal(processSpan.attributes['otelhelper.messaging.settlement'], 'nack');
  assert.equal(processSpan.attributes['otelhelper.messaging.requeue'], false);
  assert.equal(processSpan.status.code, SpanStatusCode.UNSET);
  assert.deepEqual(Object.keys(msg.properties.headers).sort(), ['traceparent', 'x-secret']);
  const m = await metrics();
  const dump = JSON.stringify({ spans: rec.spans.map((s) => [s.name, s.attributes]), m: Object.values(m).map((x) => x.points.map((p) => p.attributes)), d: rec.diagnostics });
  assert.ok(!dump.includes('parity-secret'), 'no password, vhost, header value or payload (MQ18)');
});

test('confirm channel: a broker nack is broker-nack; a confirm lost to a broker close carries its reason (MQ-D11, MQ-D24)', { skip }, async (t) => {
  const { rec, conn } = await connect(t);
  const ch = await conn.createConfirmChannel();
  ch.on('error', () => {});
  const { queue } = await ch.assertQueue('', { exclusive: true, autoDelete: true, maxLength: 0, overflow: 'reject-publish' });
  const nacked = await new Promise((resolve) => {
    ch.sendToQueue(queue, Buffer.from('x'), {}, (err) => resolve(err));
  });
  assert.ok(nacked instanceof Error);
  assert.equal(rec.spans[0].attributes['error.type'], 'broker-nack');
  const closed = await new Promise((resolve) => {
    ch.publish('otelhelper.node.no-such-exchange', 'k', Buffer.from('x'), {}, (err) => resolve(err));
  });
  assert.ok(closed instanceof Error);
  assert.equal(rec.spans[1].attributes['error.type'], 'not-found', 'the 404 channel close, never broker-nack');
  assert.equal(rec.spans[1].status.code, SpanStatusCode.ERROR);
});

test('confirm channel: a mandatory publish to an exchange with no binding is returned, then acked: no-route (MX22)', { skip }, async (t) => {
  const { rec, conn } = await connect(t);
  const ch = await conn.createConfirmChannel();
  ch.on('error', () => {});
  const exchange = 'otelhelper.node.unbound';
  await ch.assertExchange(exchange, 'direct', { durable: false, autoDelete: true });
  t.after(() => ch.deleteExchange(exchange).catch(() => {}));
  const returned = new Promise((resolve) => ch.once('return', (msg) => resolve(msg.fields.replyCode)));
  const acked = await new Promise((resolve) => {
    ch.publish(exchange, 'nowhere', Buffer.from('x'), { mandatory: true }, (err) => resolve(err));
  });
  assert.equal(acked, null, 'RabbitMQ acks a returned message');
  assert.equal(await returned, 312, 'the application still receives the return');
  const notMandatory = await new Promise((resolve) => {
    ch.publish(exchange, 'nowhere', Buffer.from('x'), {}, (err) => resolve(err));
  });
  assert.equal(notMandatory, null);
  assert.equal(rec.spans[0].attributes['error.type'], 'no-route');
  assert.equal(rec.spans[0].status.code, SpanStatusCode.ERROR);
  assert.equal(rec.spans[1].attributes['error.type'], undefined, 'a dropped non-mandatory message is a success');
  assert.equal(rec.spans[1].status.code, SpanStatusCode.UNSET);
});

test('a handler failure in a process span: ERROR, one record in its context (MQ11, MQ12)', { skip }, async (t) => {
  const { rec, conn } = await connect(t);
  const ch = await conn.createChannel();
  const { queue } = await ch.assertQueue('', { exclusive: true, autoDelete: true });
  ch.sendToQueue(queue, Buffer.from('x'));
  const msg = await getOne(ch, queue);
  const { records } = await captureRecords(async () => {
    await assert.rejects(amqp.withProcessSpan(msg, async () => {
      ch.ack(msg);
      throw Object.assign(new Error('broker handler failure'), { [Symbol.for('otel.error_type')]: 'app.failure' });
    }), /broker handler failure/);
  });
  const processSpan = rec.spans[1];
  assert.equal(processSpan.status.code, SpanStatusCode.ERROR);
  assert.equal(processSpan.attributes['error.type'], 'app.failure');
  const own = records.filter((r) => r['messaging.system.name'] === 'rabbitmq');
  assert.equal(own.length, 1);
  assert.equal(own[0].span_id, processSpan.spanContext().spanId);
});

test('get + withProcessSpan on a named, exclusive queue: temporary, plain process (MQ5)', { skip }, async (t) => {
  const { rec, conn } = await connect(t);
  const ch = await conn.createChannel();
  await ch.assertQueue('otelhelper.node.test.temporary', { exclusive: true, autoDelete: true });
  ch.sendToQueue('otelhelper.node.test.temporary', Buffer.from('x'));
  const msg = await getOne(ch, 'otelhelper.node.test.temporary');
  await amqp.withProcessSpan(msg, async () => {
    ch.ack(msg);
  });
  const processSpan = rec.spans[1];
  assert.equal(processSpan.name, 'process');
  assert.equal(processSpan.attributes['messaging.destination.temporary'], true);
  assert.equal(processSpan.attributes['messaging.destination.name'], 'otelhelper.node.test.temporary', 'default exchange, routing key = queue, temporary queue: the routing key stays the destination name (MX14 H1)');
});

test('the queue-depth gauge against the broker: the ready count, a missing queue has no point and one line (MQ14, MX13)', { skip }, async (t) => {
  const { rec, conn } = await connect(t);
  const ch = await conn.createChannel();
  const { queue } = await ch.assertQueue('', { exclusive: true, autoDelete: true });
  for (let i = 0; i < 3; i += 1) ch.sendToQueue(queue, Buffer.from('x'));
  await ch.checkQueue(queue);
  const gauge = amqp.registerQueueDepth(conn, ['otelhelper.node.test.missing', queue]);
  const m = await metrics();
  const points = m['otelhelper.rabbitmq.queue.messages'].points;
  assert.deepEqual(points.map((p) => [p.attributes['otelhelper.rabbitmq.queue.name'], p.value]), [[queue, 3]]);
  assert.equal(points[0].attributes['otelhelper.rabbitmq.vhost.name'], decodeURIComponent(new URL(URI).pathname.slice(1)) || '/');
  assert.equal(rec.diagnostics.filter((l) => l.includes('otelhelper.node.test.missing')).length, 1, rec.diagnostics.join('\n'));
  gauge.unregister();
});
