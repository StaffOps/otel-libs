'use strict';

const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const { test } = require('node:test');

const { rabbitNames } = require('../lib/brokers');
const {
  ChannelUnavailableError, MessageReturnedError, SYSTEM, createRabbitConsumer, createRabbitPublisher, createRabbitSession, declareRabbitTopology,
} = require('../lib/rabbitmq');

const NAMES = rabbitNames('node');

function recordingLog() {
  const logs = [];
  const level = (lvl) => (fields, msg) => logs.push({ lvl, fields, msg });
  return { logs, log: { info: level('info'), warn: level('warn') } };
}

const tick = () => new Promise((resolve) => setImmediate(resolve));

/** An amqplib channel double; `fail` maps a method name to an error to throw from it. */
class FakeChannel extends EventEmitter {
  constructor(events, id, { confirm = false, fail = {} } = {}) {
    super();
    this.log = events;
    this.id = id;
    this.confirm = confirm;
    this.fail = fail;
    this.calls = [];
    this.published = [];
    this.closed = false;
  }

  record(method, args) {
    this.calls.push([method, ...args]);
    if (this.fail[method]) throw this.fail[method];
  }

  async assertExchange(...args) { this.record('assertExchange', args); }

  async assertQueue(...args) { this.record('assertQueue', args); }

  async bindQueue(...args) { this.record('bindQueue', args); }

  async prefetch(n) { this.record('prefetch', [n]); }

  async consume(queue, cb, opts) { this.record('consume', [queue, opts]); this.onMessage = cb; return { consumerTag: `tag-${this.id}` }; }

  async cancel(tag) { this.record('cancel', [tag]); }

  ack(msg) { this.calls.push(['ack', msg]); }

  nack(...args) { this.calls.push(['nack', ...args]); }

  publish(exchange, routingKey, body, opts, cb) {
    this.record('publish', [exchange, routingKey, body, opts]);
    this.published.push({ exchange, routingKey, body, opts, cb });
    return true;
  }

  async waitForConfirms() { this.record('waitForConfirms', []); }

  async close() {
    this.log.push(`ch${this.id}.close`);
    if (this.fail.close) throw this.fail.close;
    this.closed = true;
    this.emit('close');
  }
}

class FakeConnection extends EventEmitter {
  constructor(events, id, channelOpts) {
    super();
    this.log = events;
    this.id = id;
    this.channelOpts = channelOpts;
    this.channels = [];
  }

  newChannel(confirm) {
    const opts = this.channelOpts.shift() ?? {};
    const ch = new FakeChannel(this.log, `${this.id}.${this.channels.length + 1}`, { confirm, ...opts });
    this.channels.push(ch);
    this.log.push(`conn${this.id}.${confirm ? 'createConfirmChannel' : 'createChannel'}`);
    return ch;
  }

  async createConfirmChannel() { return this.newChannel(true); }

  async createChannel() { return this.newChannel(false); }

  async close() { this.log.push(`conn${this.id}.close`); this.emit('close'); }
}

/** A session over fake connections; `connectErrors` fail the first connects, `channelOpts` shape channels in order. */
function sessionHarness({ confirm = true, connectErrors = [], channelOpts = [], onOpen, initialMs } = {}) {
  const events = [];
  const connections = [];
  const pauses = [];
  const { logs, log } = recordingLog();
  const opens = [];
  const connect = async () => {
    events.push('connect');
    const err = connectErrors.shift();
    if (err) throw err;
    const conn = new FakeConnection(events, connections.length + 1, channelOpts);
    connections.push(conn);
    return conn;
  };
  const session = createRabbitSession({
    connect,
    confirm,
    names: NAMES,
    log,
    initialMs,
    pause: async (ms) => { pauses.push(ms); },
    onOpen: async (open) => { opens.push(open); if (onOpen) await onOpen(open); },
  });
  return { session, events, connections, pauses, logs, opens };
}

const TOPOLOGY = [
  ['assertExchange', NAMES.dlx, 'fanout', { durable: true, autoDelete: false }],
  ['assertQueue', NAMES.dlq, { durable: true, exclusive: false, autoDelete: false, arguments: { 'x-max-length': 10 } }],
  ['bindQueue', NAMES.dlq, NAMES.dlx, ''],
  ['assertExchange', NAMES.exchange, 'direct', { durable: true, autoDelete: false }],
  ['assertQueue', NAMES.queue, { durable: true, exclusive: false, autoDelete: false, arguments: { 'x-dead-letter-exchange': NAMES.dlx } }],
  ['bindQueue', NAMES.queue, NAMES.exchange, 'order'],
];

test('declareRabbitTopology: all six objects (fanout DLX, DLQ x-max-length 10 bound to it, direct exchange, queue to the DLX, binding order)', async () => {
  const ch = new FakeChannel([], 1);
  await declareRabbitTopology(ch, NAMES);
  assert.deepEqual(ch.calls, TOPOLOGY);
});

test('declareRabbitTopology twice: the same calls with identical arguments (idempotent declares)', async () => {
  const ch = new FakeChannel([], 1);
  await declareRabbitTopology(ch, NAMES);
  await declareRabbitTopology(ch, NAMES);
  assert.deepEqual(ch.calls, [...TOPOLOGY, ...TOPOLOGY]);
});

test('session start: connects, opens a confirm channel, declares, onOpen with newConnection, one INFO, latched', async () => {
  const h = sessionHarness();
  assert.equal(h.session.ready(), false);
  assert.equal(h.session.current(), undefined);
  assert.equal(await h.session.start(), true);
  assert.equal(h.session.ready(), true);
  const conn = h.connections[0];
  const ch = conn.channels[0];
  assert.deepEqual(h.session.current(), { connection: conn, channel: ch });
  assert.deepEqual(ch.calls, TOPOLOGY);
  assert.deepEqual(h.events, ['connect', 'conn1.createConfirmChannel']);
  assert.deepEqual(h.opens, [{ connection: conn, channel: ch, newConnection: true }]);
  assert.deepEqual(h.logs, [{ lvl: 'info', fields: { 'messaging.system.name': SYSTEM, attempt: 1 }, msg: 'messaging topology declared' }]);
  assert.equal(await h.session.start(), true, 'open: no new channel');
  assert.equal(conn.channels.length, 1);
});

test('session with confirm false opens a plain channel (the worker)', async () => {
  const h = sessionHarness({ confirm: false });
  await h.session.start();
  assert.deepEqual(h.events, ['connect', 'conn1.createChannel']);
  assert.equal(h.connections[0].channels[0].confirm, false);
});

test('a channel closed by an AMQP 404 is opened and declared again on the same connection (no new connection)', async () => {
  const h = sessionHarness();
  await h.session.start();
  const conn = h.connections[0];
  const first = conn.channels[0];
  const notFound = Object.assign(new Error("Channel closed by server: 404 (NOT-FOUND) with message \"NOT_FOUND - no exchange\""), { code: 404 });
  first.emit('error', notFound);
  first.emit('close');
  assert.equal(await h.session.start(), true);
  assert.equal(h.connections.length, 1);
  assert.equal(conn.channels.length, 2);
  const second = conn.channels[1];
  assert.deepEqual(second.calls, TOPOLOGY, 'the whole topology again');
  assert.equal(h.session.current().channel, second);
  assert.equal(h.opens[1].newConnection, false);
  assert.deepEqual(h.logs.filter((l) => l.lvl === 'warn'), [
    { lvl: 'warn', fields: { 'messaging.system.name': 'rabbitmq', 'error.type': 'Error' }, msg: 'rabbitmq channel error' },
  ]);
  assert.equal(h.logs.filter((l) => l.lvl === 'info').length, 1, 'latched: one INFO');
});

test('a closed connection is reconnected and the topology declared on the new channel', async () => {
  const h = sessionHarness();
  await h.session.start();
  const conn1 = h.connections[0];
  conn1.emit('error', new TypeError('ECONNRESET'));
  conn1.emit('close');
  assert.equal(await h.session.start(), true);
  assert.equal(h.connections.length, 2);
  assert.deepEqual(h.connections[1].channels[0].calls, TOPOLOGY);
  assert.equal(h.opens[1].newConnection, true);
  assert.equal(h.opens[1].connection, h.connections[1]);
  assert.ok(h.logs.some((l) => l.msg === 'rabbitmq connection error' && l.fields['error.type'] === 'TypeError'));
});

test('a close of a stale channel or connection is ignored', async () => {
  const h = sessionHarness();
  await h.session.start();
  const conn1 = h.connections[0];
  const ch1 = conn1.channels[0];
  ch1.emit('close');
  await h.session.start();
  ch1.emit('close'); // the old channel again
  conn1.emit('close');
  await h.session.start();
  const conn2 = h.connections[1];
  const opened = h.opens.length;
  conn1.emit('close'); // the old connection again
  await tick();
  assert.equal(h.opens.length, opened);
  assert.equal(h.session.current().connection, conn2);
});

test('connect failures retry with backoff; WARN on attempt 1', async () => {
  const h = sessionHarness({ connectErrors: [new TypeError('ECONNREFUSED'), new TypeError('ECONNREFUSED'), new TypeError('ECONNREFUSED')], initialMs: 10 });
  assert.equal(await h.session.start(), true);
  assert.deepEqual(h.pauses, [10, 20, 40]);
  const warns = h.logs.filter((l) => l.lvl === 'warn');
  assert.deepEqual(warns, [{
    lvl: 'warn', fields: { 'messaging.system.name': 'rabbitmq', attempt: 1, 'error.type': 'TypeError' }, msg: 'messaging topology not declared, retrying',
  }]);
});

test('a declare failure closes that channel and retries with a new one', async () => {
  const h = sessionHarness({ channelOpts: [{ fail: { assertQueue: new Error('PRECONDITION_FAILED'), close: new Error('already closed') } }] });
  assert.equal(await h.session.start(), true);
  const conn = h.connections[0];
  assert.equal(conn.channels.length, 2);
  assert.ok(h.events.includes('ch1.1.close'));
  assert.equal(h.session.current().channel, conn.channels[1]);
});

test('an onOpen failure closes the channel, leaves no current channel and retries', async () => {
  let failures = 1;
  const h = sessionHarness({ onOpen: async () => { if (failures-- > 0) throw new TypeError('consume failed'); } });
  assert.equal(await h.session.start(), true);
  const conn = h.connections[0];
  assert.equal(conn.channels.length, 2);
  assert.equal(conn.channels[0].closed, true);
  assert.equal(h.session.current().channel, conn.channels[1]);
  assert.equal(h.opens[1].newConnection, false, 'the connection stayed');
  assert.ok(h.logs.some((l) => l.lvl === 'warn' && l.fields['error.type'] === 'TypeError'));
});

test('stop while connecting: the channel opened late is closed and start resolves false', async () => {
  const events = [];
  let release;
  const { log } = recordingLog();
  const conn = new FakeConnection(events, 1, []);
  const session = createRabbitSession({
    connect: () => new Promise((resolve) => { release = () => resolve(conn); }),
    confirm: true,
    names: NAMES,
    log,
    pause: async () => {},
  });
  const started = session.start();
  session.stop();
  release();
  assert.equal(await started, false);
  assert.equal(conn.channels[0].closed, true);
  assert.equal(session.current(), undefined);
  assert.equal(await session.start(), false, 'no restart after stop');
});

test('stop during the backoff ends the loop with false', async () => {
  let session;
  const { log } = recordingLog();
  session = createRabbitSession({
    connect: async () => { throw new Error('down'); },
    confirm: true,
    names: NAMES,
    log,
    pause: async () => { session.stop(); },
  });
  assert.equal(await session.start(), false);
});

test('closeSteps: the channel closes before the connection; no reopen after', async () => {
  const h = sessionHarness();
  await h.session.start();
  const steps = h.session.closeSteps({ channelMs: 300, connectionMs: 500 });
  assert.deepEqual(steps.map((s) => [s.name, s.timeoutMs]), [['rabbitmq-channel-close', 300], ['rabbitmq-connection-close', 500]]);
  h.events.length = 0;
  for (const s of steps) await s.run();
  assert.deepEqual(h.events, ['ch1.1.close', 'conn1.close']);
  await tick();
  assert.equal(h.connections.length, 1, 'no reconnect after the shutdown close');
  assert.equal(h.connections[0].channels.length, 1);
  assert.equal(h.session.current(), undefined);
});

test('closeSteps before any open do nothing', async () => {
  const h = sessionHarness();
  for (const s of h.session.closeSteps({ channelMs: 1, connectionMs: 1 })) await s.run();
  assert.deepEqual(h.events, []);
});

// ---- publisher ----

function publisherOn(channel, ids = ['m-1', 'm-2', 'm-3']) {
  const session = { open: channel === undefined ? undefined : { connection: {}, channel }, current() { return this.open; } };
  const publisher = createRabbitPublisher({ session, names: NAMES, newId: () => ids.shift() });
  if (channel !== undefined) publisher.attach(channel);
  return { session, publisher };
}

test('publish: mandatory, own messageId, resolves at the ack', async () => {
  const ch = new FakeChannel([], 1, { confirm: true });
  const { publisher } = publisherOn(ch);
  const body = Buffer.from('{"order_id":"ok-1"}');
  const p = publisher.publish(body);
  const sent = ch.published[0];
  assert.equal(sent.exchange, NAMES.exchange);
  assert.equal(sent.routingKey, 'order');
  assert.equal(sent.body, body);
  assert.deepEqual(sent.opts, { mandatory: true, messageId: 'm-1', contentType: 'application/json', persistent: false });
  sent.cb(null);
  await p;
});

test('publish: a nack (callback error) rejects with that error', async () => {
  const ch = new FakeChannel([], 1, { confirm: true });
  const { publisher } = publisherOn(ch);
  const p = publisher.publish(Buffer.from('x'));
  const nack = new Error('message nacked');
  ch.published[0].cb(nack);
  await assert.rejects(p, nack);
});

test('publish: a return with the same messageId before the confirm callback rejects with MessageReturnedError', async () => {
  const ch = new FakeChannel([], 1, { confirm: true });
  const { publisher } = publisherOn(ch);
  const p = publisher.publish(Buffer.from('x'));
  // amqplib emits 'return' (basic.return) before the confirm callback (basic.ack) runs.
  ch.emit('return', { fields: { replyCode: 312, replyText: 'NO_ROUTE' }, properties: { messageId: 'm-1' } });
  ch.published[0].cb(null);
  const err = await p.then(() => assert.fail('resolved'), (e) => e);
  assert.ok(err instanceof MessageReturnedError);
  assert.equal(err.name, 'MessageReturnedError');
  assert.equal(err.replyCode, 312);
  assert.match(err.message, /312/);
});

test('publish: a return for another message id (or without properties) does not fail this publish', async () => {
  const ch = new FakeChannel([], 1, { confirm: true });
  const { publisher } = publisherOn(ch);
  const p1 = publisher.publish(Buffer.from('a'));
  const p2 = publisher.publish(Buffer.from('b'));
  ch.emit('return', { fields: { replyCode: 312 }, properties: { messageId: 'm-2' } });
  ch.emit('return', {});
  ch.emit('return', undefined);
  ch.published[0].cb(null);
  ch.published[1].cb(null);
  await p1;
  await assert.rejects(p2, MessageReturnedError);
  ch.emit('return', { fields: { replyCode: 312 }, properties: { messageId: 'm-1' } }); // late return: already settled
});

test('publish without an open channel rejects with ChannelUnavailableError', async () => {
  const { publisher } = publisherOn(undefined);
  const err = await publisher.publish(Buffer.from('x')).then(() => assert.fail('resolved'), (e) => e);
  assert.ok(err instanceof ChannelUnavailableError);
  assert.equal(err.name, 'ChannelUnavailableError');
  await publisher.flush(); // nothing to wait for
});

test('publish: a synchronous throw of channel.publish (closed channel) rejects', async () => {
  const closed = new Error('Channel closed');
  const ch = new FakeChannel([], 1, { confirm: true, fail: { publish: closed } });
  const { publisher } = publisherOn(ch);
  await assert.rejects(publisher.publish(Buffer.from('x')), closed);
});

test('publish on a channel attach() never saw still settles by its callback', async () => {
  const ch = new FakeChannel([], 1, { confirm: true });
  const session = { current: () => ({ channel: ch }) };
  const publisher = createRabbitPublisher({ session, names: NAMES, newId: () => 'm-9' });
  const p = publisher.publish(Buffer.from('x'));
  ch.published[0].cb(undefined);
  await p;
  const failing = new FakeChannel([], 2, { confirm: true, fail: { publish: new Error('closed') } });
  session.current = () => ({ channel: failing });
  await assert.rejects(publisher.publish(Buffer.from('y')), /closed/);
});

test('flush waits for the confirms of the open channel', async () => {
  const ch = new FakeChannel([], 1, { confirm: true });
  const { publisher } = publisherOn(ch);
  await publisher.flush();
  assert.deepEqual(ch.calls, [['waitForConfirms']]);
});

test('publisher wired as the session onOpen: one return listener per channel, publishes on the reopened one', async () => {
  let publisher;
  const h = sessionHarness({ onOpen: async ({ channel }) => publisher.attach(channel) });
  publisher = createRabbitPublisher({ session: h.session, names: NAMES, newId: (() => { let n = 0; return () => `id-${n += 1}`; })() });
  await h.session.start();
  const first = h.connections[0].channels[0];
  assert.equal(first.listenerCount('return'), 1);
  first.emit('close');
  await h.session.start();
  const second = h.connections[0].channels[1];
  assert.equal(second.listenerCount('return'), 1);
  const p = publisher.publish(Buffer.from('x'));
  assert.equal(second.published.length, 1);
  second.published[0].cb(null);
  await p;
});

// ---- consumer ----

function consumerHarness(overrides = {}) {
  const { logs, log } = recordingLog();
  const handled = [];
  const gauges = [];
  const registerQueueDepth = (connection, queues, options) => {
    const g = { connection, queues, options, unregistered: 0, unregister() { this.unregistered += 1; } };
    gauges.push(g);
    return g;
  };
  const consumer = createRabbitConsumer({
    names: NAMES,
    handle: (msg, flags) => { handled.push([msg.id, flags.nack]); },
    registerQueueDepth,
    log,
    ...overrides,
  });
  return { consumer, logs, handled, gauges };
}

test('consumer onOpen: gauge on the new connection for the DLQ, prefetch, manual-ack consume of the queue', async () => {
  const h = consumerHarness();
  const conn = {};
  const ch = new FakeChannel([], 1);
  await h.consumer.onOpen({ connection: conn, channel: ch, newConnection: true });
  assert.equal(h.gauges.length, 1);
  assert.equal(h.gauges[0].connection, conn);
  assert.deepEqual(h.gauges[0].queues, [NAMES.dlq]);
  assert.deepEqual(h.gauges[0].options, { vhost: '/' });
  assert.deepEqual(ch.calls, [['prefetch', 10], ['consume', NAMES.queue, { noAck: false }]]);
});

test('every tenth message is nacked without requeue, the others acked, inside the callback', () => {
  const h = consumerHarness();
  const ch = new FakeChannel([], 1);
  for (let i = 1; i <= 20; i += 1) {
    const msg = { id: i };
    assert.equal(h.consumer.onMessage(ch, msg), undefined);
    const last = ch.calls.at(-1);
    // settled synchronously, before the callback returned
    if (i % 10 === 0) assert.deepEqual(last, ['nack', msg, false, false]);
    else assert.deepEqual(last, ['ack', msg]);
  }
  assert.equal(h.consumer.seen(), 20);
  assert.equal(ch.calls.filter((c) => c[0] === 'nack').length, 2);
  assert.deepEqual(h.handled.filter(([, nack]) => nack).map(([id]) => id), [10, 20]);
});

test('a handler that throws is one WARN and the message is still settled', () => {
  const h = consumerHarness({ handle: () => { throw new TypeError('bad body'); } });
  const ch = new FakeChannel([], 1);
  h.consumer.onMessage(ch, { id: 1 });
  assert.deepEqual(ch.calls, [['ack', { id: 1 }]]);
  assert.deepEqual(h.logs.filter((l) => l.lvl === 'warn').map((l) => [l.msg, l.fields['error.type']]), [['order event handling failed', 'TypeError']]);
});

test('MessageReturnedError: error.type is the AMQP reply name, _OTHER for an unknown code', () => {
  const { ERROR_TYPE } = require('../lib/errors');
  assert.equal(new MessageReturnedError(312)[ERROR_TYPE], 'no-route');
  assert.equal(new MessageReturnedError(313)[ERROR_TYPE], 'no-consumers');
  assert.equal(new MessageReturnedError(999)[ERROR_TYPE], '_OTHER');
  assert.equal(new MessageReturnedError(undefined)[ERROR_TYPE], '_OTHER');
  assert.equal(new MessageReturnedError(312).name, 'MessageReturnedError');
});

test('a null message (consumer cancelled by the broker) is one WARN and closes the channel', async () => {
  const h = consumerHarness();
  const events = [];
  const ch = new FakeChannel(events, 1, { fail: { close: new Error('already closed') } });
  h.consumer.onMessage(ch, null);
  await tick();
  assert.deepEqual(events, ['ch1.close']);
  assert.deepEqual(h.logs, [{ lvl: 'warn', fields: { 'messaging.system.name': 'rabbitmq' }, msg: 'rabbitmq consumer cancelled by the broker' }]);
  assert.equal(h.consumer.seen(), 0);
});

test('consume callback wired by onOpen settles on its own channel', async () => {
  const h = consumerHarness();
  const ch = new FakeChannel([], 1);
  await h.consumer.onOpen({ connection: {}, channel: ch, newConnection: true });
  ch.onMessage({ id: 1 });
  assert.deepEqual(ch.calls.at(-1), ['ack', { id: 1 }]);
});

test('gauge: a new connection replaces the registration; a channel-only reopen keeps it', async () => {
  const h = consumerHarness();
  const conn1 = {};
  await h.consumer.onOpen({ connection: conn1, channel: new FakeChannel([], 1), newConnection: true });
  await h.consumer.onOpen({ connection: conn1, channel: new FakeChannel([], 2), newConnection: false });
  assert.equal(h.gauges.length, 1, 'not registered again on a channel-only reopen');
  const conn2 = {};
  await h.consumer.onOpen({ connection: conn2, channel: new FakeChannel([], 3), newConnection: true });
  assert.equal(h.gauges.length, 2);
  assert.equal(h.gauges[0].unregistered, 1, 'the previous registration ended');
  assert.equal(h.gauges[1].connection, conn2);
  assert.deepEqual(h.gauges[1].queues, [NAMES.dlq]);
});

test('gauge: registered on the first open even when that open is not a new connection', async () => {
  const h = consumerHarness();
  await h.consumer.onOpen({ connection: {}, channel: new FakeChannel([], 1), newConnection: false });
  assert.equal(h.gauges.length, 1);
});

test('without registerQueueDepth the consumer still consumes', async () => {
  const h = consumerHarness({ registerQueueDepth: undefined });
  const ch = new FakeChannel([], 1);
  await h.consumer.onOpen({ connection: {}, channel: ch, newConnection: true });
  assert.equal(ch.calls.at(-1)[0], 'consume');
  for (const s of h.consumer.closeSteps({ gaugeMs: 1 })) await s.run();
});

test('stop cancels the consumer tag once; an open after stop registers the gauge but does not consume', async () => {
  const h = consumerHarness();
  const ch = new FakeChannel([], 1);
  await h.consumer.onOpen({ connection: {}, channel: ch, newConnection: true });
  await h.consumer.stop();
  await h.consumer.stop();
  assert.deepEqual(ch.calls.filter((c) => c[0] === 'cancel'), [['cancel', 'tag-1']]);
  const ch2 = new FakeChannel([], 2);
  await h.consumer.onOpen({ connection: {}, channel: ch2, newConnection: true });
  assert.deepEqual(ch2.calls, []);
  assert.equal(h.gauges.length, 2);
});

test('consumer closeSteps: the gauge is unregistered once', async () => {
  const h = consumerHarness();
  await h.consumer.onOpen({ connection: {}, channel: new FakeChannel([], 1), newConnection: true });
  const steps = h.consumer.closeSteps({ gaugeMs: 100 });
  assert.deepEqual(steps.map((s) => [s.name, s.timeoutMs]), [['rabbitmq-gauge-unregister', 100]]);
  await steps[0].run();
  await steps[0].run();
  assert.equal(h.gauges[0].unregistered, 1);
});

test('consumer wired as the session onOpen of a plain channel: consumption resumes on the reopened channel', async () => {
  const c = consumerHarness();
  const h = sessionHarness({ confirm: false, onOpen: (open) => c.consumer.onOpen(open) });
  await h.session.start();
  const first = h.connections[0].channels[0];
  first.emit('close');
  await h.session.start();
  const second = h.connections[0].channels[1];
  assert.equal(second.calls.at(-1)[0], 'consume');
  assert.equal(c.gauges.length, 1, 'channel-only reopen: the gauge stays');
});

test('a session without onOpen opens; close failures while stopping or after an onOpen failure are swallowed', async () => {
  const { log } = recordingLog();
  const plain = createRabbitSession({ connect: async () => new FakeConnection([], 1, []), confirm: false, names: NAMES, log });
  assert.equal(await plain.start(), true);

  let release;
  const conn = new FakeConnection([], 2, [{ fail: { close: new Error('already closed') } }]);
  const stopping = createRabbitSession({
    connect: () => new Promise((resolve) => { release = () => resolve(conn); }), confirm: true, names: NAMES, log, pause: async () => {},
  });
  const started = stopping.start();
  stopping.stop();
  release();
  assert.equal(await started, false);

  let failures = 1;
  const h = sessionHarness({
    channelOpts: [{ fail: { close: new Error('already closed') } }],
    onOpen: async () => { if (failures-- > 0) throw new TypeError('consume failed'); },
  });
  assert.equal(await h.session.start(), true);
  assert.equal(h.connections[0].channels.length, 2);
});
