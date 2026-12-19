'use strict';

const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const { test } = require('node:test');

const { DeadlineExceededError, deadline } = require('../lib/bounds');

const {
  KAFKA_ACK_TIMEOUT_MS, KAFKA_CLIENT_TIMEOUTS, KAFKA_PRODUCER_RETRY, KAFKA_SEND_TIMEOUT_MS, SYSTEM, kafkaErrorType, kafkaSendWorstCaseMs, createKafkaConsumer, createKafkaSender, declareKafkaTopic, errorChain, isTopicExists, isUnknownTopic, nextOffset,
} = require('../lib/kafka');

const TOPIC = 'demo.node.orders.kafka';

function recordingLog() {
  const logs = [];
  const level = (lvl) => (fields, msg) => logs.push({ lvl, fields, msg });
  return { logs, log: { info: level('info'), warn: level('warn') } };
}

const kafkaError = (type, extra = {}) => Object.assign(new Error(type), { name: 'KafkaJSProtocolError', type, ...extra });

/** A kafkajs admin double; `createResult` is what createTopics resolves with or (an Error) rejects with. */
function fakeAdmin(events, createResult = true) {
  return {
    async connect() { events.push('admin.connect'); },
    async createTopics(args) { events.push(['admin.createTopics', args]); if (createResult instanceof Error) throw createResult; return createResult; },
    async disconnect() { events.push('admin.disconnect'); },
  };
}

/** A kafkajs consumer double: an EventEmitter with the CRASH event name. */
class FakeConsumer extends EventEmitter {
  constructor(events, id, opts = {}) {
    super();
    this.events = { CRASH: 'consumer.crash' };
    this.log = events;
    this.id = id;
    this.opts = opts;
    this.commits = [];
  }

  async connect() { this.log.push(`c${this.id}.connect`); if (this.opts.connectError) throw this.opts.connectError; }

  async subscribe(args) { this.log.push([`c${this.id}.subscribe`, args]); }

  async run(args) { this.log.push([`c${this.id}.run`, { autoCommit: args.autoCommit }]); this.runArgs = args; }

  async commitOffsets(offsets) {
    this.log.push([`c${this.id}.commit`, offsets]);
    this.commits.push(offsets);
    if (this.opts.commitError) throw this.opts.commitError;
  }

  async stop() { this.log.push(`c${this.id}.stop`); }

  async disconnect() { this.log.push(`c${this.id}.disconnect`); if (this.opts.disconnectError) throw this.opts.disconnectError; }
}

function consumerHarness(overrides = {}) {
  const events = [];
  const consumers = [];
  const { logs, log } = recordingLog();
  const handled = [];
  const pauses = [];
  const consumerOpts = overrides.consumerOpts ?? [];
  const deps = {
    createConsumer: () => {
      const c = new FakeConsumer(events, consumers.length + 1, consumerOpts[consumers.length] ?? {});
      consumers.push(c);
      return c;
    },
    admin: () => fakeAdmin(events),
    topic: TOPIC,
    log,
    handle: async (payload) => { events.push(['handle', payload.message.offset]); handled.push(payload); },
    pause: async (ms) => { pauses.push(ms); },
    retryMs: 5,
    ...overrides.deps,
  };
  return { kc: createKafkaConsumer(deps), events, consumers, logs, handled, pauses };
}

const payload = (partition, offset, value = '{}') => ({ topic: TOPIC, partition, message: { offset: String(offset), value: Buffer.from(value) } });

test('errorChain follows cause, originalError and errors, skips non-objects and cycles, bounded', () => {
  const leaf = { type: 'LEAF' };
  const err = { cause: { originalError: leaf }, errors: [null, 'x', leaf] };
  err.cause.cause = err; // cycle
  assert.deepEqual(errorChain(err).length, 3);
  assert.deepEqual(errorChain(null), []);
  assert.deepEqual(errorChain('text'), []);
  const wide = { errors: Array.from({ length: 50 }, (_, i) => ({ i })) };
  assert.equal(errorChain(wide).length, 20);
});

test('isUnknownTopic: UNKNOWN_TOPIC_OR_PARTITION and UNKNOWN_TOPIC_ID, direct or nested', () => {
  assert.equal(isUnknownTopic(kafkaError('UNKNOWN_TOPIC_OR_PARTITION')), true);
  assert.equal(isUnknownTopic(kafkaError('UNKNOWN_TOPIC_ID')), true);
  assert.equal(isUnknownTopic(new Error('wrap', { cause: kafkaError('UNKNOWN_TOPIC_OR_PARTITION') })), true);
  assert.equal(isUnknownTopic(Object.assign(new Error('retry'), { originalError: kafkaError('UNKNOWN_TOPIC_ID') })), true);
  assert.equal(isUnknownTopic(Object.assign(new Error('agg'), { errors: [new Error('x'), kafkaError('UNKNOWN_TOPIC_OR_PARTITION')] })), true);
  assert.equal(isUnknownTopic(kafkaError('NOT_LEADER_FOR_PARTITION')), false);
  assert.equal(isUnknownTopic(undefined), false);
  assert.equal(isTopicExists(Object.assign(new Error('agg'), { errors: [kafkaError('TOPIC_ALREADY_EXISTS')] })), true);
  assert.equal(isTopicExists(kafkaError('UNKNOWN_TOPIC_ID')), false);
});

test('nextOffset is the message offset + 1, exact beyond 2^53', () => {
  assert.equal(nextOffset({ offset: '41' }), '42');
  assert.equal(nextOffset({ offset: '9007199254740993' }), '9007199254740994');
});

test('declareKafkaTopic: one partition, replication 1; created or "already exists" (false) is success; admin disconnected', async () => {
  for (const result of [true, false]) {
    const events = [];
    await declareKafkaTopic(fakeAdmin(events, result), TOPIC);
    assert.deepEqual(events, [
      'admin.connect',
      ['admin.createTopics', { topics: [{ topic: TOPIC, numPartitions: 1, replicationFactor: 1 }], waitForLeaders: true }],
      'admin.disconnect',
    ]);
  }
});

test('declareKafkaTopic: a TOPIC_ALREADY_EXISTS error (direct or aggregated) is success; another error is thrown, admin still disconnected', async () => {
  for (const err of [kafkaError('TOPIC_ALREADY_EXISTS'), Object.assign(new Error('agg'), { errors: [kafkaError('TOPIC_ALREADY_EXISTS')] })]) {
    const events = [];
    await declareKafkaTopic(fakeAdmin(events, err), TOPIC);
    assert.equal(events.at(-1), 'admin.disconnect');
  }
  const events = [];
  const other = kafkaError('CLUSTER_AUTHORIZATION_FAILED');
  await assert.rejects(declareKafkaTopic(fakeAdmin(events, other), TOPIC), other);
  assert.equal(events.at(-1), 'admin.disconnect');
  const failingDisconnect = { ...fakeAdmin([]), async disconnect() { throw new Error('socket'); } };
  await declareKafkaTopic(failingDisconnect, TOPIC); // a failed disconnect is swallowed
});

function senderHarness({ sendErrors = [], isStopping } = {}) {
  const events = [];
  const { logs, log } = recordingLog();
  const producer = {
    async connect() { events.push('producer.connect'); },
    async send(args) {
      events.push(['producer.send', args]);
      const err = sendErrors.shift();
      if (err) throw err;
    },
  };
  const kafka = { admin: () => fakeAdmin(events) };
  const sender = createKafkaSender({ kafka, producer, topic: TOPIC, log, pause: async () => {}, isStopping });
  return { sender, events, logs };
}

test('sender: waits for the declaration, then one message with acks -1 and the send timeout', async () => {
  const { sender, events } = senderHarness();
  assert.equal(sender.ready(), false);
  await sender.send(Buffer.from('v1'));
  assert.equal(sender.ready(), true);
  const names = events.map((e) => (Array.isArray(e) ? e[0] : e));
  assert.deepEqual(names, ['admin.connect', 'admin.createTopics', 'admin.disconnect', 'producer.connect', 'producer.send']);
  assert.equal(KAFKA_SEND_TIMEOUT_MS, 10_000);
  assert.ok(Object.isFrozen(KAFKA_PRODUCER_RETRY));
  assert.deepEqual(events.at(-1)[1], { topic: TOPIC, acks: -1, timeout: KAFKA_ACK_TIMEOUT_MS, messages: [{ value: Buffer.from('v1') }] });
  await sender.send(Buffer.from('v2'));
  assert.equal(events.filter((e) => Array.isArray(e) && e[0] === 'admin.createTopics').length, 1, 'declared once');
});

test('sender: a failed send (unknown topic) rejects and invalidates; the next send declares again first', async () => {
  const unknown = kafkaError('UNKNOWN_TOPIC_OR_PARTITION');
  const { sender, events } = senderHarness({ sendErrors: [unknown] });
  await sender.start();
  await assert.rejects(sender.send(Buffer.from('a')), unknown);
  assert.equal(sender.declarer.declared(), false);
  assert.equal(sender.ready(), true, 'readiness stays latched');
  await sender.send(Buffer.from('b'));
  const names = events.map((e) => (Array.isArray(e) ? e[0] : e));
  assert.equal(names.filter((n) => n === 'admin.createTopics').length, 2);
  assert.ok(names.lastIndexOf('admin.createTopics') < names.lastIndexOf('producer.send'));
});

test('sender: stopping rejects the send without sending', async () => {
  const { sender, events } = senderHarness({ isStopping: () => true });
  await assert.rejects(sender.send(Buffer.from('a')), /stopping/);
  assert.equal(events.length, 0);
});

test('send bound: (retries + 1) x (connection + request + ack timeouts) + backoff stays below 10 s', () => {
  assert.ok(Object.isFrozen(KAFKA_CLIENT_TIMEOUTS));
  const worst = kafkaSendWorstCaseMs();
  assert.equal(worst, 2 * (1_000 + 1_500 + 1_000) + 360);
  assert.ok(worst < KAFKA_SEND_TIMEOUT_MS, `${worst} ms`);
  // The formula caps the backoff at maxRetryTime and grows with the retries.
  assert.equal(kafkaSendWorstCaseMs({ retry: { retries: 3, initialRetryTime: 300, maxRetryTime: 500 } }), 4 * 3_500 + 360 + 500 + 500);
});

test('sender: a send whose declaration is still pending at the bound is skipped, never sent late', async () => {
  const events = [];
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  const producer = { async connect() {}, async send(args) { events.push(args); } };
  const kafka = { admin: () => ({ ...fakeAdmin(events), async createTopics() { await gate; return true; } }) };
  const { log } = recordingLog();
  const sender = createKafkaSender({ kafka, producer, topic: TOPIC, log, pause: async () => {} });
  const bound = deadline(5);
  await assert.rejects(sender.send(Buffer.from('late'), { expired: bound.expired }), DeadlineExceededError);
  release();
  await sender.start();
  assert.equal(events.filter((e) => e.topic === TOPIC).length, 0, 'the abandoned send never went out');
  // A declared topic and a bound that has not passed: sent.
  const live = deadline(1_000);
  await sender.send(Buffer.from('ok'), { expired: live.expired });
  live.cancel();
  assert.equal(events.filter((e) => e.topic === TOPIC).length, 1);
});

test('kafkaErrorType: the protocol type of the first protocol error in the cause chain, else the D15 type', () => {
  assert.equal(kafkaErrorType(kafkaError('NOT_ENOUGH_REPLICAS', { code: 19 })), 'NOT_ENOUGH_REPLICAS');
  assert.equal(kafkaErrorType(new Error('retries', { cause: kafkaError('UNKNOWN_TOPIC_OR_PARTITION', { code: 3 }) })), 'UNKNOWN_TOPIC_OR_PARTITION');
  assert.equal(kafkaErrorType(kafkaError('UNKNOWN', { code: -1 })), 'UNKNOWN_SERVER_ERROR');
  assert.equal(kafkaErrorType(Object.assign(new Error('x'), { name: 'KafkaJSConnectionError' })), 'KafkaJSConnectionError');
  const loop = new TypeError('loop');
  loop.cause = loop;
  assert.equal(kafkaErrorType(loop), 'TypeError');
  assert.equal(kafkaErrorType(undefined), 'Error');
});

test('consumer start: declares, connects, subscribes from the beginning, runs without auto-commit', async () => {
  const h = consumerHarness();
  await h.kc.start();
  assert.equal(h.consumers.length, 1);
  assert.equal(h.kc.current(), h.consumers[0]);
  const names = h.events.map((e) => (Array.isArray(e) ? e[0] : e));
  assert.deepEqual(names, ['admin.connect', 'admin.createTopics', 'admin.disconnect', 'c1.connect', 'c1.subscribe', 'c1.run']);
  assert.deepEqual(h.events[4][1], { topics: [TOPIC], fromBeginning: true });
  assert.deepEqual(h.events[5][1], { autoCommit: false });
  // eachMessage is bound to the consumer that built it: its commits go to that consumer.
  h.events.length = 0;
  await h.consumers[0].runArgs.eachMessage(payload(0, 1));
  assert.deepEqual(h.events.at(-1), ['c1.commit', [{ topic: TOPIC, partition: 0, offset: '2' }]]);
});

test('eachMessage: handle, then commit offset + 1 of that partition', async () => {
  const h = consumerHarness();
  await h.kc.start();
  h.events.length = 0;
  await h.kc.eachMessage(payload(0, 41));
  assert.deepEqual(h.events, [['handle', '41'], ['c1.commit', [{ topic: TOPIC, partition: 0, offset: '42' }]]]);
});

test('eachMessage: a failed commit is one WARN, the message is not failed', async () => {
  const h = consumerHarness({ consumerOpts: [{ commitError: new TypeError('rebalancing') }] });
  await h.kc.start();
  await h.kc.eachMessage(payload(0, 1));
  assert.deepEqual(h.logs.filter((l) => l.lvl === 'warn'), [
    { lvl: 'warn', fields: { 'messaging.system.name': SYSTEM, 'error.type': 'TypeError' }, msg: 'kafka commit failed' },
  ]);
});

test('eachMessage: a handler failure is not committed', async () => {
  const h = consumerHarness({ deps: { handle: async () => { throw new RangeError('bad'); } } });
  await h.kc.start();
  await assert.rejects(h.kc.eachMessage(payload(0, 3)), RangeError);
  assert.equal(h.consumers[0].commits.length, 0);
});

for (const [label, error, restart] of [
  ['restart: false', new TypeError('fatal'), false],
  ['restart: false and an unknown topic', kafkaError('UNKNOWN_TOPIC_ID'), false],
]) {
  test(`CRASH with ${label}: WARN, the consumer is disconnected and built again after a new declaration`, async () => {
    const h = consumerHarness();
    await h.kc.start();
    const first = h.consumers[0];
    first.emit(first.events.CRASH, { payload: { error, restart } });
    await h.kc.rebuild(first); // the rebuild in flight
    assert.equal(h.consumers.length, 2);
    assert.equal(h.kc.current(), h.consumers[1]);
    const names = h.events.map((e) => (Array.isArray(e) ? e[0] : e));
    assert.equal(names.filter((n) => n === 'admin.createTopics').length, 2);
    assert.ok(names.indexOf('c1.disconnect') < names.indexOf('c2.connect'));
    assert.equal(names.at(-1), 'c2.run');
    const crash = h.logs.find((l) => l.msg === 'kafka consumer crashed');
    assert.equal(crash.fields['messaging.system.name'], 'kafka');
    assert.equal(crash.fields['error.type'], error.name === 'Error' ? 'Error' : error.name);
  });
}

for (const [label, error] of [
  ['UNKNOWN_TOPIC_OR_PARTITION', kafkaError('UNKNOWN_TOPIC_OR_PARTITION', { code: 3 })],
  ['UNKNOWN_TOPIC_ID in the cause', new Error('wrapped', { cause: kafkaError('UNKNOWN_TOPIC_ID', { code: 100 }) })],
]) {
  test(`CRASH with ${label} that kafkajs restarts: the topic is declared again, no rebuild`, async () => {
    const h = consumerHarness();
    await h.kc.start();
    const first = h.consumers[0];
    first.emit(first.events.CRASH, { payload: { error, restart: true } });
    await h.kc.declarer.ensure();
    const names = h.events.map((e) => (Array.isArray(e) ? e[0] : e));
    assert.equal(names.filter((n) => n === 'admin.createTopics').length, 2);
    assert.equal(h.consumers.length, 1, 'kafkajs restarts the same consumer');
    assert.ok(!names.includes('c1.disconnect'));
    const crash = h.logs.find((l) => l.msg === 'kafka consumer crashed');
    assert.match(crash.fields['error.type'], /^UNKNOWN_TOPIC_/);
  });
}

test('build stops when the worker starts stopping after a step: the half-built consumer is disconnected', async () => {
  for (const step of ['connect', 'subscribe', 'run']) {
    let flag = false;
    const h = consumerHarness({ deps: { isStopping: () => flag } });
    const real = FakeConsumer.prototype[step];
    h.consumers.push = function push(c) {
      c[step] = async function patched(...args) { await real.apply(this, args); flag = true; };
      return Array.prototype.push.call(this, c);
    };
    await h.kc.start();
    assert.ok(h.events.includes('c1.disconnect'), step);
    if (step !== 'run') assert.equal(h.kc.current(), undefined, step);
  }
});

test('CRASH that kafkajs restarts itself: WARN only, no rebuild', async () => {
  const h = consumerHarness();
  await h.kc.start();
  const first = h.consumers[0];
  first.emit(first.events.CRASH, { payload: { error: new TypeError('transient'), restart: true } });
  first.emit(first.events.CRASH, {});
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(h.consumers.length, 1);
  assert.equal(h.logs.filter((l) => l.msg === 'kafka consumer crashed').length, 2);
});

test('rebuild of a consumer that is no longer current, or while stopping, does nothing', async () => {
  const h = consumerHarness();
  await h.kc.start();
  assert.equal(h.kc.rebuild({}), undefined);
  await h.kc.stop();
  assert.equal(h.kc.rebuild(h.consumers[0]), undefined);
  assert.equal(h.consumers.length, 1);
});

test('rebuild survives a failing disconnect of the crashed consumer', async () => {
  const h = consumerHarness({ consumerOpts: [{ disconnectError: new Error('gone') }] });
  await h.kc.start();
  await h.kc.rebuild(h.consumers[0]);
  assert.equal(h.kc.current(), h.consumers[1]);
});

test('start: a failed build is one WARN, the half-built consumer is disconnected, retried after retryMs', async () => {
  const h = consumerHarness({ consumerOpts: [{ connectError: new TypeError('ECONNREFUSED'), disconnectError: new Error('x') }] });
  await h.kc.start();
  assert.equal(h.consumers.length, 2);
  assert.equal(h.kc.current(), h.consumers[1]);
  assert.ok(h.events.includes('c1.disconnect'));
  assert.deepEqual(h.pauses, [5]);
  const warn = h.logs.find((l) => l.msg === 'kafka consumer not started, retrying');
  assert.deepEqual(warn.fields, { 'messaging.system.name': 'kafka', attempt: 1, 'error.type': 'TypeError' });
  const names = h.events.map((e) => (Array.isArray(e) ? e[0] : e));
  assert.equal(names.filter((n) => n === 'admin.createTopics').length, 2, 'declared again after the failure');
});

test('start: a declaration failure before any consumer exists retries too', async () => {
  let calls = 0;
  const events = [];
  const h = consumerHarness({
    deps: {
      admin: () => {
        calls += 1;
        return calls === 1 ? { ...fakeAdmin(events), async connect() { throw new Error('down'); } } : fakeAdmin(events);
      },
    },
  });
  await h.kc.start();
  assert.equal(h.consumers.length, 1);
});

test('start while stopping (own stop or the injected flag) builds nothing', async () => {
  const h = consumerHarness();
  await h.kc.stop();
  await h.kc.start();
  assert.equal(h.consumers.length, 0);
  const h2 = consumerHarness({ deps: { isStopping: () => true } });
  await h2.kc.start();
  assert.equal(h2.consumers.length, 0);
});

test('a declaration that ends because the worker stops builds no consumer', async () => {
  let stop = false;
  const h = consumerHarness({
    deps: {
      isStopping: () => stop,
      admin: () => ({ ...fakeAdmin([]), async connect() { stop = true; throw new Error('down'); } }),
    },
  });
  await h.kc.start();
  assert.equal(h.consumers.length, 0);
});

test('stop commits the last offsets once more BEFORE kafkajs stop(); closeSteps then disconnect', async () => {
  const h = consumerHarness();
  await h.kc.start();
  await h.kc.eachMessage(payload(0, 5));
  await h.kc.eachMessage(payload(1, 9));
  await h.kc.eachMessage(payload(0, 6));
  h.events.length = 0;
  await h.kc.stop();
  assert.deepEqual(h.events, [
    ['c1.commit', [{ topic: TOPIC, partition: 0, offset: '7' }, { topic: TOPIC, partition: 1, offset: '10' }]],
    'c1.stop',
  ]);
  const steps = h.kc.closeSteps({ disconnectMs: 400 });
  assert.deepEqual(steps.map((s) => [s.name, s.timeoutMs]), [['kafka-consumer-disconnect', 400]]);
  h.events.length = 0;
  for (const s of steps) await s.run();
  assert.deepEqual(h.events, ['c1.disconnect']);
});

test('stop: a failed final commit is one WARN and the consumer still stops', async () => {
  const h = consumerHarness({ consumerOpts: [{ commitError: new TypeError('rebalancing') }] });
  await h.kc.start();
  await h.kc.eachMessage(payload(0, 1));
  await h.kc.stop();
  assert.ok(h.events.includes('c1.stop'));
  assert.equal(h.logs.filter((l) => l.msg === 'kafka commit failed').length, 2);
});

test('stop and closeSteps without a consumer or without a handled message do nothing', async () => {
  const h = consumerHarness();
  await h.kc.stop();
  for (const s of h.kc.closeSteps({ disconnectMs: 1 })) await s.run();
  const h2 = consumerHarness();
  await h2.kc.start();
  h2.events.length = 0;
  await h2.kc.stop();
  assert.deepEqual(h2.events, ['c1.stop'], 'no commit without a handled message');
});
