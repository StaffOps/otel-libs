'use strict';
// The queue-depth gauge with a fake promise-API connection (MQ14, design MQ-D13; MX13 part for Node.js): the
// ready count of a passive declare per queue, a missing queue closes the channel and the next queue is read on
// a new one, one line per queue and change of failure kind (one info line when read again), abandon at the
// deadline (the channel closed, a new one next time), a connection that is down, unregister, R8 validation.
const test = require('node:test');
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const { ValueType } = require('@opentelemetry/api');
const helper = require('@staffops/otel-helper');
const testing = require('@staffops/otel-helper/testing');
const amqp = require('@staffops/otel-helper-rabbitmq');
const state = require('../dist/internal/state.js');
const { metrics, start } = require('./fixtures/fakes.cjs');

const instrumentation = amqp.rabbitmqInstrumentation();

test.afterEach(async () => {
  await helper.shutdown().catch(() => undefined);
  testing.reset();
});

/** A promise-API connection whose channels answer `checkQueue` with `answer(queue)` (a value, a throw or a hang). */
/** `vhost`: the virtual host the package saw at `open`; `null`: none seen (amqplib loaded before setup()). */
function fakeModel(answer, vhost = 'parity-vhost') {
  const underlying = {};
  if (vhost !== null) state.vhosts.set(underlying, vhost);
  const model = {
    opened: 0,
    channels: [],
    async createChannel() {
      model.opened += 1;
      const ch = new EventEmitter();
      ch.connection = underlying;
      ch.closed = false;
      ch.reads = [];
      ch.checkQueue = (queue) => {
        ch.reads.push(queue);
        return answer(queue, ch);
      };
      ch.close = async () => {
        ch.closed = true;
        ch.emit('close');
      };
      model.channels.push(ch);
      return ch;
    },
  };
  return model;
}

function amqpError(code) {
  return Object.assign(new Error(`Operation failed: QueueDeclare; ${String(code)}`), { code });
}

/** The gauge points of one collection: queue -> [value, vhost]. */
async function collect() {
  const m = await metrics();
  const out = {};
  for (const p of m['otelhelper.rabbitmq.queue.messages']?.points ?? []) out[p.attributes['otelhelper.rabbitmq.queue.name']] = [p.value, p.attributes['otelhelper.rabbitmq.vhost.name']];
  return out;
}

test('registration: invalid arguments fail fast (R8)', () => {
  start(instrumentation);
  const model = fakeModel(async () => ({ messageCount: 0 }));
  assert.throws(() => amqp.registerQueueDepth(null, ['q']), /connection must be an amqplib connection, got null/);
  assert.throws(() => amqp.registerQueueDepth({}, ['q']), /got object/);
  assert.throws(() => amqp.registerQueueDepth({ createChannel: (options, cb) => [options, cb] }, ['q']), /promise-API connection/);
  assert.throws(() => amqp.registerQueueDepth(model, []), /non-empty array of non-empty strings/);
  assert.throws(() => amqp.registerQueueDepth(model, ['']), /non-empty array/);
  assert.throws(() => amqp.registerQueueDepth(model, 'q'), /non-empty array/);
  assert.throws(() => amqp.registerQueueDepth(model, ['q'], []), /options must be an object, got array/);
  assert.throws(() => amqp.registerQueueDepth(model, ['q'], { timeout: 1 }), /unknown key\(s\) timeout/);
  assert.throws(() => amqp.registerQueueDepth(model, ['q'], { timeoutMs: 0 }), /timeoutMs must be a positive number/);
  assert.throws(() => amqp.registerQueueDepth(model, ['q'], { timeoutMs: Number.NaN }), /timeoutMs/);
  assert.throws(() => amqp.registerQueueDepth(model, ['q'], { meterProvider: {} }), /meterProvider must be a MeterProvider/);
  assert.throws(() => amqp.registerQueueDepth(model, ['q'], { vhost: '' }), /vhost must be a non-empty string/);
  assert.throws(() => amqp.registerQueueDepth(model, ['q'], { vhost: 3 }), /vhost must be a non-empty string/);
  assert.equal(model.opened, 0, 'nothing is opened at registration');
});

test('the ready count per queue with the vhost; a missing queue: no point, one line, read on a new channel, read last (MQ14)', async () => {
  const rec = start(instrumentation);
  let missing = true;
  const model = fakeModel(async (queue) => {
    if (queue === 'parity.missing' && missing) throw amqpError(404);
    return { queue, messageCount: queue === 'parity.dlq' ? 3 : 1, consumerCount: 0 };
  });
  const gauge = amqp.registerQueueDepth(model, ['parity.missing', 'parity.dlq']);
  assert.deepEqual(await collect(), { 'parity.dlq': [3, 'parity-vhost'] });
  assert.equal(model.opened, 2, 'the 404 closed the first channel; the next queue is read on a new one');
  assert.ok(model.channels[0].closed);
  assert.deepEqual(await collect(), { 'parity.dlq': [3, 'parity-vhost'] });
  assert.deepEqual(model.channels.flatMap((c) => c.reads).slice(-2), ['parity.dlq', 'parity.missing'], 'the failing queue is read last');
  const lines = rec.diagnostics.filter((l) => l.includes('queue depth not read'));
  assert.equal(lines.length, 1, rec.diagnostics.join('\n'));
  assert.match(lines[0], /queue=parity\.missing /);
  assert.match(lines[0], /kind="missing queue"/);
  assert.ok(!rec.diagnostics.join('\n').includes('parity-vhost'), 'the vhost never reaches a line (MQ18)');
  missing = false;
  assert.deepEqual(await collect(), { 'parity.missing': [1, 'parity-vhost'], 'parity.dlq': [3, 'parity-vhost'] });
  assert.equal(rec.diagnostics.filter((l) => l.includes('queue depth read again')).length, 1);
  gauge.unregister();
  gauge.unregister();
  const reads = model.channels.flatMap((c) => c.reads).length;
  await collect();
  assert.equal(model.channels.flatMap((c) => c.reads).length, reads, 'nothing is read after unregister');
  assert.ok(model.channels.at(-1).closed, 'its channel is closed');
});

test('the vhost: the option, else the one seen at open, else one line and points without it (MQ14, MX14 L3); int gauge', async () => {
  const rec = start(instrumentation);
  const unseen = fakeModel(async () => ({ messageCount: 2 }), null);
  const gauge = amqp.registerQueueDepth(unseen, ['parity.unseen']);
  assert.deepEqual(await collect(), { 'parity.unseen': [2, undefined] });
  await collect();
  const lines = rec.diagnostics.filter((l) => l.includes('virtual host of a queue-depth connection is unknown'));
  assert.equal(lines.length, 1, 'one line per gauge');
  gauge.unregister();
  const given = amqp.registerQueueDepth(fakeModel(async () => ({ messageCount: 4 }), null), ['parity.given'], { vhost: 'given-vhost' });
  const seen = amqp.registerQueueDepth(fakeModel(async () => ({ messageCount: 5 })), ['parity.seen'], { vhost: 'option-wins' });
  const out = await collect();
  assert.deepEqual([out['parity.given'], out['parity.seen']], [[4, 'given-vhost'], [5, 'option-wins']]);
  assert.equal(rec.diagnostics.filter((l) => l.includes('virtual host')).length, 1);
  const m = await metrics();
  assert.equal(m['otelhelper.rabbitmq.queue.messages'].descriptor.valueType, ValueType.INT);
  given.unregister();
  seen.unregister();
});

test('a read past the deadline is abandoned: no point, a timeout line, the channel closed; a busy read sends nothing new', async (t) => {
  const rec = start(instrumentation);
  let hang = true;
  const model = fakeModel((queue) => (hang ? new Promise(() => {}) : Promise.resolve({ queue, messageCount: 5 })));
  const gauge = amqp.registerQueueDepth(model, ['q'], { timeoutMs: 30 });
  t.after(() => gauge.unregister());
  assert.deepEqual(await collect(), {});
  assert.ok(model.channels[0].closed, 'closed at the deadline');
  // `timeout` has no space, so the diagnostics line does not quote it (`kind=timeout`).
  assert.equal(rec.diagnostics.filter((l) => / kind=timeout(\s|$)/.test(l)).length, 1, rec.diagnostics.join('\n'));
  const reads = model.channels.flatMap((c) => c.reads).length;
  assert.deepEqual(await collect(), {}, 'the abandoned read never settles: busy');
  assert.equal(model.channels.flatMap((c) => c.reads).length, reads, 'no new request while the previous read runs');
  gauge.unregister();
  hang = false;
  const fresh = fakeModel(async (queue) => ({ queue, messageCount: 5 }));
  amqp.registerQueueDepth(fresh, ['q'], { timeoutMs: 1000 });
  assert.deepEqual(await collect(), { q: [5, 'parity-vhost'] });
});

test('a connection that is down: every queue of the collection has no point, one line each (connection lost, access refused)', async () => {
  const rec = start(instrumentation);
  const down = { createChannel: async () => {
    throw Object.assign(new Error('Connection closed (Error: read ECONNRESET)'), { name: 'IllegalOperationError' });
  } };
  amqp.registerQueueDepth(down, ['a', 'b']);
  const refused = { createChannel: async () => {
    throw amqpError(403);
  } };
  amqp.registerQueueDepth(refused, ['c']);
  const lost = fakeModel(async () => {
    throw new Error('Channel ended, no reply will be forthcoming');
  });
  amqp.registerQueueDepth(lost, ['d', 'e']);
  const odd = fakeModel(async () => ({ messageCount: 'x' }));
  amqp.registerQueueDepth(odd, ['f']);
  const precondition = fakeModel(async () => {
    throw amqpError(406);
  });
  amqp.registerQueueDepth(precondition, ['g']);
  const notPromise = { createChannel: () => ({}) };
  amqp.registerQueueDepth(notPromise, ['h']);
  const noCheck = { createChannel: async () => ({}) };
  amqp.registerQueueDepth(noCheck, ['i']);
  assert.deepEqual(await collect(), {});
  const kinds = {};
  for (const line of rec.diagnostics.filter((l) => l.includes('queue depth not read'))) kinds[/queue=(\S+)/.exec(line)[1]] = /kind="([^"]+)"/.exec(line)[1];
  assert.deepEqual(kinds, {
    a: 'connection lost', b: 'connection lost', c: 'access refused', d: 'connection lost', e: 'connection lost',
    f: 'read failed', g: 'read failed', h: 'connection lost', i: 'connection lost',
  });
});

test('the gauge uses an explicit MeterProvider; without setup() the global one (no error)', async () => {
  const observed = [];
  const provider = {
    getMeter: () => ({
      createObservableGauge: () => ({
        addCallback(cb) {
          observed.push(cb);
        },
      }),
    }),
  };
  const model = fakeModel(async () => ({ messageCount: 2 }));
  const gauge = amqp.registerQueueDepth(model, ['q'], { meterProvider: provider, timeoutMs: 500 });
  const points = [];
  await observed[0]({ observe: (value, attributes) => points.push([value, attributes]) });
  assert.deepEqual(points, [[2, { 'otelhelper.rabbitmq.queue.name': 'q', 'otelhelper.rabbitmq.vhost.name': 'parity-vhost' }]]);
  amqp.registerQueueDepth(fakeModel(async () => ({ messageCount: 1 })), ['r'], { meterProvider: provider });
  assert.equal(observed.length, 1, 'one instrument per MeterProvider');
  gauge.unregister();
  // A gauge whose observe throws is reported once and the others still run.
  const broken = fakeModel(async () => ({ messageCount: 1 }));
  const g2 = amqp.registerQueueDepth(broken, ['s'], { meterProvider: provider });
  const out = [];
  await observed[0]({ observe: (value) => {
    out.push(value);
    if (out.length === 1) throw new Error('observe failed');
  } });
  assert.equal(out.length, 2);
  g2.unregister();
  // A channel the vhost of which is unknown: the point has no vhost attribute.
  const bare = { async createChannel() {
    const ch = new EventEmitter();
    ch.checkQueue = async () => ({ messageCount: 4 });
    ch.close = () => {
      throw new Error('already closed');
    };
    return ch;
  } };
  const g3 = amqp.registerQueueDepth(bare, ['t'], { meterProvider: provider });
  const bareOut = [];
  await observed[0]({ observe: (value, attributes) => bareOut.push([value, attributes]) });
  assert.deepEqual(bareOut.at(-1), [4, { 'otelhelper.rabbitmq.queue.name': 't' }]);
  g3.unregister();
});

/** A result that keeps what one collection observed. */
function observer() {
  const points = [];
  return { points, observe: (value, attributes) => points.push([attributes['otelhelper.rabbitmq.queue.name'], value]) };
}

test('Node.js keeps exporting the last value of a queue that was read and then fails (cumulative SDK; MQ-D13 Node.js difference)', async () => {
  const rec = start(instrumentation);
  let missing = false;
  const model = fakeModel(async (queue) => {
    if (missing) throw amqpError(404);
    return { queue, messageCount: 3 };
  });
  amqp.registerQueueDepth(model, ['dlq']);
  assert.deepEqual(await collect(), { dlq: [3, 'parity-vhost'] });
  missing = true;
  assert.deepEqual(await collect(), { dlq: [3, 'parity-vhost'] }, 'the stale last value is still exported: the SDK never drops an unobserved series');
  assert.equal(rec.diagnostics.filter((l) => l.includes('kind="missing queue"')).length, 1);
  assert.ok(rec.diagnostics.some((l) => l.includes('its point is not updated until it is read again')));
});

test('gauge edge paths: a channel that arrives after the deadline, a channel closed by itself, unregister during an open, no `on`', async () => {
  const lines = [];
  testing.reset();
  testing.setDiagnosticSink((line) => lines.push(line));
  const provider = { getMeter: () => ({ createObservableGauge: () => ({ addCallback() {} }) }) };
  // A createChannel that resolves after the deadline: the late channel is closed, never used.
  const late = fakeModel(async () => ({ messageCount: 1 }));
  const create = late.createChannel;
  late.createChannel = () => new Promise((resolve) => setTimeout(() => resolve(create()), 60));
  const g1 = amqp.registerQueueDepth(late, ['q'], { meterProvider: provider, timeoutMs: 10 });
  const r1 = observer();
  await g1.observe(r1);
  assert.deepEqual(r1.points, []);
  const during = observer();
  await g1.observe(during);
  assert.deepEqual(during.points, [], 'a read still in flight: nothing new is sent');
  await new Promise((resolve) => setTimeout(resolve, 120));
  assert.ok(late.channels[0].closed, 'the channel that arrived after the deadline is closed');
  // While that read was in flight a queue keeps its previous kind: still timeout, no new line.
  assert.equal(lines.filter((l) => l.includes('queue=q ')).length, 1);
  g1.unregister();
  // A channel closed by itself: the next read opens a new one; a close of an older channel changes nothing.
  const model = fakeModel(async () => ({ messageCount: 2 }));
  const g2 = amqp.registerQueueDepth(model, ['q2'], { meterProvider: provider });
  await g2.observe(observer());
  model.channels[0].emit('close');
  const r2 = observer();
  await g2.observe(r2);
  assert.deepEqual(r2.points, [['q2', 2]]);
  assert.equal(model.opened, 2);
  model.channels[0].emit('close');
  await g2.observe(observer());
  assert.equal(model.opened, 2, 'an older channel\'s close does not drop the current one');
  g2.unregister();
  await g2.observe({ observe() {
    throw new Error('never called');
  } });
  // unregister while createChannel is pending: the channel is closed when it arrives.
  const slow = fakeModel(async () => ({ messageCount: 1 }));
  const slowCreate = slow.createChannel;
  let release;
  slow.createChannel = () => new Promise((resolve) => {
    release = () => resolve(slowCreate());
  });
  const g3 = amqp.registerQueueDepth(slow, ['q3'], { meterProvider: provider, timeoutMs: 1000 });
  const pending = g3.observe(observer());
  await new Promise((resolve) => setImmediate(resolve));
  g3.unregister();
  release();
  await pending;
  assert.ok(slow.channels[0].closed);
  // A channel without `on`.
  const plain = { createChannel: async () => ({ checkQueue: async () => ({ messageCount: 7 }), close() {} }) };
  const g4 = amqp.registerQueueDepth(plain, ['q4'], { meterProvider: provider });
  const r4 = observer();
  await g4.observe(r4);
  assert.deepEqual(r4.points, [['q4', 7]]);
  g4.unregister();
});
