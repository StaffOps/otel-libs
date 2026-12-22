// Node.js messaging probe (specs/messaging-instrumentation MX15, design MQ-D22): one container of a
// messaging probe leg. It drives Kafka (kafkajs) or RabbitMQ (amqplib) through
// @staffops/otel-helper-kafka / @staffops/otel-helper-rabbitmq and exports through the helper. The
// contract every language's probe implements (roles, step order, counts, markers, sync files, span
// names) is the one testing/k8s/messagingprobe.py checks; testing/k8s/messaging/probe.sh runs the
// containers as Kubernetes Jobs.
//
// Environment: PROBE_LANG (node), PROBE_SYSTEM (kafka|rabbitmq), PROBE_ROLE (producer, producer-off,
// consumer, linkonly, ring), PROBE_RUN, PROBE_PREFIX (language legs), PROBE_RING_* (ring legs),
// PROBE_DELAY_S (40), PROBE_TIMEOUT_S (240), PROBE_LINGER_S (6), PROBE_SYNC_DIR (/sync),
// KAFKA_BOOTSTRAP / KAFKA_GROUP, RABBITMQ_HOST / _PORT / _USER / _PASSWORD / _VHOST, and the standard
// OTEL_* variables. Never printed: the RabbitMQ user, password and virtual host, payloads, header
// values, error text. Exit 0 when the role did what the contract says, 1 otherwise.
'use strict';

const fs = require('node:fs');
const path = require('node:path');
const { setup, shutdown, getTracer } = require('@staffops/otel-helper');

// Names the checker looks for (testing/k8s/messagingprobe.py).
const SCOPE = 'mq-probe';
const ROOT_SPAN = 'mq.probe';
const STEP_SPAN = 'mq.probe.step';
const RING_SPAN = 'mq.probe.ring';
const CASE_HEADER = 'x-probe-case';
const SECRET_HEADER = 'x-probe-secret';
const SECRET_HEADER_VALUE = 'parity-secret-header';
const SECRET_PAYLOAD = 'parity-secret-payload';
const KAFKA_KEY = 'parity-secret-key';
const BIG_SIZE = 4096;
const ERROR_TYPE = Symbol.for('otel.error_type');

const SYSTEMS = ['kafka', 'rabbitmq'];
const ROLES = ['producer', 'producer-off', 'consumer', 'linkonly', 'ring'];
const LANGS = ['go', 'python', 'node', 'dotnet'];

/** Expected handler failure of case `fail` (error.type ProbeHandlerError through the D15 override). */
class ProbeHandlerError extends Error {
  constructor() {
    super('probe handler failure');
    this.name = 'ProbeHandlerError';
    this[ERROR_TYPE] = 'ProbeHandlerError';
  }
}

/** Expected handler failure of case `unsampled` (error.type ProbeUnsampledError). */
class ProbeUnsampledError extends Error {
  constructor() {
    super('probe unsampled failure');
    this.name = 'ProbeUnsampledError';
    this[ERROR_TYPE] = 'ProbeUnsampledError';
  }
}

/** A message whose case the role does not expect: a probe failure. */
class UnexpectedCaseError extends Error {
  constructor() {
    super('unexpected message case');
    this.name = 'UnexpectedCaseError';
  }
}

/** A wait of this program that ran out of time (its message names only queues, topics or files). */
class ProbeTimeoutError extends Error {
  constructor(what) {
    super(`timed out waiting for ${what}`);
    this.name = 'ProbeTimeoutError';
  }
}

let failures = 0;
// Errors this program already judged (expected or counted): the rejection the RabbitMQ consume
// wrapper passes on (amqplib ignores the callback's promise) is then not counted twice.
const judged = new WeakSet();

function log(line) {
  console.log(`mqprobe: ${line}`);
}

function failure(line) {
  console.error(`mqprobe: FAIL ${line}`);
  failures += 1;
}

/** The error's type for logs: the class name, plus a Kafka protocol type or an AMQP reply code. */
function errType(err) {
  if (err === null || typeof err !== 'object') return typeof err;
  let out = err.constructor?.name || 'Error';
  const proto = protocolType(err);
  if (proto) out += `/${proto}`;
  if (typeof err.code === 'number') out += `/${err.code}`;
  return out;
}

/** The first kafkajs protocol error type (`MESSAGE_TOO_LARGE`, ...) on the error's cause chain. */
function protocolType(err) {
  for (let e = err, depth = 0; e && typeof e === 'object' && depth < 10; e = e.cause, depth += 1) {
    if (typeof e.type === 'string' && /^[A-Z_]+$/.test(e.type)) return e.type;
  }
  return undefined;
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function whole(name, fallback) {
  const raw = process.env[name] ?? '';
  const value = raw === '' ? fallback : raw;
  if (!/^[0-9]{1,6}$/.test(String(value))) throw new Error(`${name} must be a whole number`);
  return Number(value);
}

function optionalIndex(name) {
  const raw = process.env[name] ?? '';
  if (raw === '') return undefined;
  if (!/^[0-9]{1,3}$/.test(raw)) throw new Error(`${name} must be empty or a whole number`);
  return Number(raw);
}

function required(name, pattern) {
  const value = process.env[name] ?? '';
  if (value === '' || (pattern && !pattern.test(value))) throw new Error(`${name} is missing or invalid`);
  return value;
}

/** Reads and validates the environment (the program exits 1 on a bad value). */
function settings() {
  const lang = required('PROBE_LANG', /^[a-z]+$/);
  if (lang !== 'node') throw new Error('PROBE_LANG must be node for this program');
  const system = required('PROBE_SYSTEM');
  if (!SYSTEMS.includes(system)) throw new Error('PROBE_SYSTEM must be kafka or rabbitmq');
  const role = required('PROBE_ROLE');
  if (!ROLES.includes(role)) throw new Error('PROBE_ROLE is not a known role');
  const cfg = {
    lang,
    system,
    role,
    run: required('PROBE_RUN', /^[a-z0-9-]+$/),
    delayMs: whole('PROBE_DELAY_S', 40) * 1000,
    timeoutMs: whole('PROBE_TIMEOUT_S', 240) * 1000,
    lingerMs: whole('PROBE_LINGER_S', 6) * 1000,
    syncDir: process.env.PROBE_SYNC_DIR || '/sync',
  };
  if (role === 'ring') {
    cfg.ringPrefix = required('PROBE_RING_PREFIX', /^[a-z0-9.-]+$/);
    cfg.ringIn = optionalIndex('PROBE_RING_IN');
    cfg.ringOut = optionalIndex('PROBE_RING_OUT');
    cfg.ringStart = optionalIndex('PROBE_RING_START');
    cfg.ringMessages = whole('PROBE_RING_MESSAGES', 2);
    if (cfg.ringMessages < 1) throw new Error('PROBE_RING_MESSAGES must be at least 1');
    cfg.ringPeers = (process.env.PROBE_RING_PEERS || '').split(/[\s,]+/).filter(Boolean);
    if (cfg.ringPeers.some((p) => !LANGS.includes(p))) throw new Error('PROBE_RING_PEERS names an unknown language');
    if (cfg.ringIn === undefined && cfg.ringStart === undefined) throw new Error('a ring container needs PROBE_RING_IN or PROBE_RING_START');
  } else {
    cfg.prefix = required('PROBE_PREFIX', /^[a-z0-9.-]+$/);
  }
  if (system === 'kafka') {
    cfg.bootstrap = required('KAFKA_BOOTSTRAP', /^[A-Za-z0-9.-]+:[0-9]{1,5}$/);
    if (['consumer', 'linkonly', 'ring'].includes(role)) cfg.group = required('KAFKA_GROUP', /^[A-Za-z0-9._-]+$/);
  } else {
    cfg.rabbit = {
      hostname: required('RABBITMQ_HOST', /^[A-Za-z0-9.-]+$/),
      port: whole('RABBITMQ_PORT', 5672),
      username: required('RABBITMQ_USER'),
      password: required('RABBITMQ_PASSWORD'),
      vhost: required('RABBITMQ_VHOST'),
    };
    if (cfg.rabbit.port < 1 || cfg.rabbit.port > 65535) throw new Error('RABBITMQ_PORT is out of range');
  }
  return cfg;
}

// --- messages ---------------------------------------------------------------------------------

function payload(kase, size) {
  const json = JSON.stringify({ case: kase, secret: SECRET_PAYLOAD });
  return Buffer.from(size ? json.padEnd(size, ' ') : json, 'utf8');
}

function markerHeaders(kase) {
  return { [CASE_HEADER]: kase, [SECRET_HEADER]: SECRET_HEADER_VALUE };
}

/** The case of a message from its headers (kafkajs: Buffer or array of them; amqplib: string or Buffer). */
function caseOf(headers) {
  let v = headers ? headers[CASE_HEADER] : undefined;
  if (Array.isArray(v)) v = v[v.length - 1];
  if (Buffer.isBuffer(v)) return v.toString('utf8');
  return typeof v === 'string' ? v : '';
}

/** Compares the processed cases with the expected multiset; logs a failure on a difference. */
function checkCases(what, seen, expected) {
  const a = [...seen].sort().join(',');
  const b = [...expected].sort().join(',');
  if (a !== b) failure(`${what}: processed cases [${a}], expected [${b}]`);
}

// --- coordination -----------------------------------------------------------------------------

function touch(cfg, name) {
  fs.closeSync(fs.openSync(path.join(cfg.syncDir, name), 'w'));
  log(`wrote ${name}`);
}

async function waitFiles(cfg, names, deadline) {
  for (;;) {
    if (names.every((n) => fs.existsSync(path.join(cfg.syncDir, n)))) return;
    if (Date.now() > deadline) throw new ProbeTimeoutError(names.join(', '));
    await sleep(200);
  }
}

/** A promise with a resolve function and a counter, resolved when `count` reaches `target`. */
function counter(target) {
  let resolve;
  const done = new Promise((r) => {
    resolve = r;
  });
  const c = { count: 0, target, done, cases: [] };
  c.add = (kase) => {
    c.cases.push(kase);
    c.count += 1;
    if (c.count >= c.target) resolve();
  };
  return c;
}

/** Waits for `promise` until the run's deadline; throws on expiry. */
async function untilDeadline(promise, deadline, what) {
  let timer;
  const expiry = new Promise((_, reject) => {
    timer = setTimeout(() => reject(new ProbeTimeoutError(what)), Math.max(0, deadline - Date.now()));
  });
  try {
    return await Promise.race([promise, expiry]);
  } finally {
    clearTimeout(timer);
  }
}

// --- probe spans ------------------------------------------------------------------------------

/** Runs `steps` under one root span `mq.probe`. */
function rootSpan(cfg, fn) {
  const tracer = getTracer(SCOPE);
  return tracer.startActiveSpan(ROOT_SPAN, { root: true, attributes: { 'probe.lang': cfg.lang, 'probe.system': cfg.system } },
    async (span) => {
      try {
        return await fn(tracer);
      } finally {
        span.end();
      }
    });
}

/** Runs one step under its `mq.probe.step` span (current for every send of the step). */
function step(tracer, name, fn) {
  return tracer.startActiveSpan(STEP_SPAN, { attributes: { 'probe.step': name } }, async (span) => {
    try {
      await fn();
    } catch (err) {
      if (err instanceof ProbeTimeoutError) failure(`step=${name} ${err.message}`);
      else failure(`step=${name} unexpected error type=${errType(err)}`);
    } finally {
      span.end();
    }
  });
}

/** Runs one expected failure: an error is logged by type; a success is a probe failure. */
async function expectFailure(name, kase, fn, check) {
  try {
    await fn();
  } catch (err) {
    const why = check ? check(err) : undefined;
    if (why) failure(`step=${name} case=${kase} unexpected error type=${errType(err)} (${why})`);
    else log(`step=${name} case=${kase} outcome=expected-error type=${errType(err)}`);
    return;
  }
  failure(`step=${name} case=${kase} the send succeeded, an error was expected`);
}

// --- Kafka ------------------------------------------------------------------------------------

function kafkaMessage(kase, size) {
  return { key: KAFKA_KEY, value: payload(kase, size), headers: markerHeaders(kase) };
}

function kafkaClient(cfg, kafkajs) {
  // logLevel NOTHING: the probe logs outcomes itself (types only), kafkajs logs error text.
  return new kafkajs.Kafka({ clientId: `mq-probe-${cfg.lang}-${cfg.role}`, brokers: [cfg.bootstrap], logLevel: kafkajs.logLevel.NOTHING });
}

async function kafkaSend(producer, topic, kase, options = {}) {
  await producer.send({ topic, acks: options.acks ?? -1, messages: [kafkaMessage(kase, options.size)] });
}

async function kafkaProducer(cfg, kafkajs, deadline) {
  const kafka = kafkaClient(cfg, kafkajs);
  const main = `${cfg.prefix}.main`;
  await waitFiles(cfg, ['consumer-ready', 'linkonly-ready'], deadline);
  const producer = kafka.producer({ allowAutoTopicCreation: false });
  await producer.connect();
  const acks0 = cfg.role === 'producer' ? kafka.producer({ allowAutoTopicCreation: false }) : undefined;
  if (acks0) await acks0.connect();
  try {
    await rootSpan(cfg, async (tracer) => {
      const sendCase = async (name, p, topic, kase, options) => {
        await kafkaSend(p, topic, kase, options);
        log(`step=${name} case=${kase} outcome=ok`);
      };
      if (cfg.role === 'producer-off') {
        await step(tracer, 'unsampled', () => sendCase('unsampled', producer, main, 'unsampled'));
        return;
      }
      await step(tracer, 'send', async () => {
        for (let i = 0; i < 3; i += 1) await sendCase('send', producer, main, 'ok');
      });
      await step(tracer, 'fail', () => sendCase('fail', producer, main, 'fail'));
      // kafkajs: acks 0 has no partition or offset in the answer (a recorded Node.js difference).
      await step(tracer, 'acks0', () => sendCase('acks0', acks0, main, 'ok-acks0', { acks: 0 }));
      await step(tracer, 'linkonly', async () => {
        for (let i = 0; i < 2; i += 1) await sendCase('linkonly', producer, `${cfg.prefix}.linkonly`, 'linkonly');
      });
      await step(tracer, 'broker_error', () => expectFailure('broker_error', 'big',
        () => kafkaSend(producer, `${cfg.prefix}.big`, 'big', { size: BIG_SIZE }),
        (err) => (protocolType(err) === 'MESSAGE_TOO_LARGE' ? undefined : 'no MESSAGE_TOO_LARGE in the cause chain')));
      await step(tracer, 'delayed', () => sendCase('delayed', producer, main, 'delayed'));
    });
  } finally {
    // kafkajs sends at once (no linger): disconnect is the flush.
    await producer.disconnect();
    if (acks0) await acks0.disconnect();
  }
}

/** The consumer role's handler of one case (inside the helper's process span). */
async function kafkaCase(cfg, kase) {
  switch (kase) {
    case 'ok':
    case 'ok-acks0':
      return;
    case 'fail':
      throw new ProbeHandlerError();
    case 'unsampled':
      throw new ProbeUnsampledError();
    case 'delayed':
      await sleep(cfg.delayMs);
      return;
    default:
      throw new UnexpectedCaseError();
  }
}

const EXPECTED_ERRORS = { fail: ProbeHandlerError, unsampled: ProbeUnsampledError };

/** Logs one handler outcome: an expected error by type, anything else as a failure. */
function judgeOutcome(where, kase, err) {
  if (err && typeof err === 'object') judged.add(err);
  const expected = EXPECTED_ERRORS[kase];
  if (err === undefined) {
    if (expected) failure(`${where} case=${kase} the handler succeeded, ${expected.name} was expected`);
    else log(`${where} case=${kase} outcome=ok`);
  } else if (expected && err instanceof expected) {
    log(`${where} case=${kase} outcome=expected-error type=${errType(err)}`);
  } else {
    failure(`${where} case=${kase} handler error type=${errType(err)}`);
  }
}

/** Subscribes, writes the ready file after the group assignment, returns the consumer. */
async function kafkaSubscribe(cfg, kafka, topic, ready, extra = {}) {
  const consumer = kafka.consumer({ groupId: cfg.group, ...extra });
  let joined = false;
  consumer.on(consumer.events.GROUP_JOIN, () => {
    if (joined) return;
    joined = true;
    touch(cfg, ready);
  });
  consumer.on(consumer.events.CRASH, ({ payload: p }) => failure(`consumer crash type=${errType(p?.error)}`));
  await consumer.connect();
  await consumer.subscribe({ topics: [topic], fromBeginning: true });
  return consumer;
}

async function kafkaConsumer(cfg, kafkajs, kafkaHelper, deadline) {
  const kafka = kafkaClient(cfg, kafkajs);
  const topic = `${cfg.prefix}.main`;
  const seen = counter(7);
  // The delayed handler sleeps PROBE_DELAY_S: a session longer than that, plus heartbeats while it runs.
  const sessionTimeout = Math.min(300_000, Math.max(30_000, cfg.delayMs + 30_000));
  const consumer = await kafkaSubscribe(cfg, kafka, topic, 'consumer-ready', { sessionTimeout, rebalanceTimeout: sessionTimeout });
  // eachBatch + withProcessSpan (the package's documented consume helper): an eachMessage handler that
  // throws makes kafkajs redeliver the message, the contract wants each failure processed once.
  await consumer.run({
    eachBatchAutoResolve: false,
    autoCommitThreshold: 1,
    eachBatch: async ({ batch, resolveOffset, heartbeat, commitOffsetsIfNecessary, isRunning, isStale }) => {
      for (const message of batch.messages) {
        if (!isRunning() || isStale() || seen.count >= seen.target) break;
        const kase = caseOf(message.headers);
        const beat = setInterval(() => heartbeat().catch(() => undefined), 3000);
        let err;
        try {
          await kafkaHelper.withProcessSpan({ topic: batch.topic, partition: batch.partition, message },
            () => kafkaCase(cfg, kase), { consumer });
        } catch (e) {
          err = e;
        } finally {
          clearInterval(beat);
        }
        judgeOutcome('consume', kase, err);
        resolveOffset(message.offset);
        await commitOffsetsIfNecessary();
        await heartbeat();
        seen.add(kase);
      }
    },
  });
  try {
    await untilDeadline(seen.done, deadline, `${seen.target} messages on ${topic}`);
    checkCases('consume', seen.cases, ['ok', 'ok', 'ok', 'fail', 'ok-acks0', 'delayed', 'unsampled']);
  } finally {
    await consumer.disconnect();
  }
}

async function kafkaLinkOnly(cfg, kafkajs, deadline) {
  const kafka = kafkaClient(cfg, kafkajs);
  const topic = `${cfg.prefix}.linkonly`;
  const seen = counter(2);
  const consumer = await kafkaSubscribe(cfg, kafka, topic, 'linkonly-ready');
  // The automatic eachMessage process span, link-only through kafkaInstrumentation({ linkOnly: true }).
  await consumer.run({
    eachMessage: async ({ message }) => {
      const kase = caseOf(message.headers);
      if (kase === 'linkonly') log(`consume case=${kase} outcome=ok`);
      else failure(`consume case=${kase} unexpected case`);
      seen.add(kase);
    },
  });
  try {
    await untilDeadline(seen.done, deadline, `${seen.target} messages on ${topic}`);
  } finally {
    await consumer.disconnect();
  }
}

async function kafkaRing(cfg, kafkajs, deadline) {
  const kafka = kafkaClient(cfg, kafkajs);
  const producer = kafka.producer({ allowAutoTopicCreation: false });
  await producer.connect();
  const readyName = `ring-ready-${cfg.lang}`;
  const seen = counter(cfg.ringMessages);
  let consumer;
  try {
    if (cfg.ringIn !== undefined) {
      const topic = `${cfg.ringPrefix}.${cfg.ringIn}`;
      consumer = await kafkaSubscribe(cfg, kafka, topic, readyName);
      // The automatic eachMessage process span; the relay send is its child.
      await consumer.run({
        eachMessage: async ({ message }) => {
          const kase = caseOf(message.headers);
          if (kase !== 'ring') {
            failure(`ring case=${kase} unexpected case`);
          } else if (cfg.ringOut !== undefined) {
            try {
              await kafkaSend(producer, `${cfg.ringPrefix}.${cfg.ringOut}`, 'ring');
              log(`ring case=ring outcome=ok relayed-to=${cfg.ringOut}`);
            } catch (err) {
              failure(`ring relay send type=${errType(err)}`);
            }
          } else {
            log('ring case=ring outcome=ok');
          }
          seen.add(kase);
        },
      });
    } else {
      touch(cfg, readyName);
    }
    if (cfg.ringStart !== undefined) {
      await waitFiles(cfg, [readyName, ...cfg.ringPeers.map((p) => `ring-ready-${p}`)], deadline);
      const tracer = getTracer(SCOPE);
      for (let i = 1; i <= cfg.ringMessages; i += 1) {
        await tracer.startActiveSpan(RING_SPAN, { root: true, attributes: { 'probe.ring.message': i } }, async (span) => {
          try {
            await kafkaSend(producer, `${cfg.ringPrefix}.${cfg.ringStart}`, 'ring');
            log(`ring start message=${i} outcome=ok`);
          } catch (err) {
            failure(`ring start message=${i} type=${errType(err)}`);
          } finally {
            span.end();
          }
        });
      }
    }
    if (consumer) await untilDeadline(seen.done, deadline, `${seen.target} ring messages`);
  } finally {
    if (consumer) await consumer.disconnect();
    await producer.disconnect();
  }
}

async function runKafka(cfg, deadline) {
  const kafkaHelper = require('@staffops/otel-helper-kafka');
  setup({ instrumentations: [kafkaHelper.kafkaInstrumentation({ linkOnly: cfg.role === 'linkonly' })] });
  // After setup(): the replaced Kafka class records the brokers and the client id.
  const kafkajs = require('kafkajs');
  switch (cfg.role) {
    case 'producer':
    case 'producer-off':
      return kafkaProducer(cfg, kafkajs, deadline);
    case 'consumer':
      return kafkaConsumer(cfg, kafkajs, kafkaHelper, deadline);
    case 'linkonly':
      return kafkaLinkOnly(cfg, kafkajs, deadline);
    default:
      return kafkaRing(cfg, kafkajs, deadline);
  }
}

// --- RabbitMQ ---------------------------------------------------------------------------------

/** Publishes on a confirm channel and resolves at the broker's confirm (rejects on a nack, a close, a throw). */
function confirmPublish(ch, exchange, routingKey, kase, extra = {}) {
  return new Promise((resolve, reject) => {
    try {
      ch.publish(exchange, routingKey, payload(kase), { headers: markerHeaders(kase), contentType: 'application/json', ...extra },
        (err) => (err ? reject(err) : resolve()));
    } catch (err) {
      reject(err);
    }
  });
}

async function rabbitConnect(cfg, amqplib) {
  // The parts, never a URL string: nothing secret is built into a printable value.
  const conn = await amqplib.connect({ protocol: 'amqp', heartbeat: 30, ...cfg.rabbit });
  conn.on('error', (err) => failure(`connection error type=${errType(err)}`));
  return conn;
}

/** Declares the language leg's queues as the consumer does (durable, the main queue dead-letters to the DLQ). */
async function declareLegQueues(cfg, ch, which) {
  const durable = { durable: true, exclusive: false, autoDelete: false };
  if (which.includes('dlq')) await ch.assertQueue(`${cfg.prefix}.dlq`, durable);
  if (which.includes('main')) {
    await ch.assertQueue(`${cfg.prefix}.main`, { ...durable, deadLetterExchange: '', deadLetterRoutingKey: `${cfg.prefix}.dlq` });
  }
  if (which.includes('linkonly')) await ch.assertQueue(`${cfg.prefix}.linkonly`, durable);
  if (which.includes('rpc')) await ch.assertQueue(`${cfg.prefix}.rpc`, durable);
}

/**
 * Consumes `queue` through the helper's automatic process span (the consume callback). `handle(kase, msg,
 * state)` runs inside the span; once the span has ended (setImmediate after the handler settled) the
 * delivery is acked on success or nacked with requeue=false after an error, unless the handler settled it
 * (state.settled), and `onDone(kase, err)` runs.
 */
async function rabbitConsume(ch, queue, handle, onDone) {
  return ch.consume(queue, (msg) => {
    if (msg === null) {
      failure(`consumer of ${queue} cancelled by the broker`);
      return undefined;
    }
    const kase = caseOf(msg.properties.headers);
    const state = { settled: false };
    const result = (async () => handle(kase, msg, state))();
    const after = (err) => setImmediate(() => {
      try {
        if (!state.settled) {
          if (err === undefined) ch.ack(msg);
          else ch.nack(msg, false, false);
        }
      } catch (e) {
        failure(`settlement on ${queue} type=${errType(e)}`);
      }
      onDone(kase, err);
    });
    result.then(() => after(undefined), (err) => {
      // Marked at once: Node.js reports the helper's unhandled copy of this rejection before setImmediate.
      if (err && typeof err === 'object') judged.add(err);
      after(err);
    });
    // Returned so the helper's span ends when the handler settles, with the error when it rejects.
    return result;
  }, { noAck: false });
}

async function rabbitConsumer(cfg, amqplib, rabbitHelper, deadline) {
  const conn = await rabbitConnect(cfg, amqplib);
  try {
    const ch = await conn.createChannel();
    ch.on('error', (err) => failure(`consume channel error type=${errType(err)}`));
    const replies = await conn.createConfirmChannel();
    replies.on('error', (err) => failure(`reply channel error type=${errType(err)}`));
    await declareLegQueues(cfg, ch, ['dlq', 'main', 'linkonly', 'rpc']);
    // The missing queue is expected: no point, one diagnostics line of the package.
    const gauge = rabbitHelper.registerQueueDepth(conn, [`${cfg.prefix}.dlq`, `${cfg.prefix}.missing`]);
    await ch.prefetch(1);
    const main = counter(7);
    const rpc = counter(1);
    const handleMain = async (kase, msg, state) => {
      switch (kase) {
        case 'ok':
          return;
        case 'fail':
          throw new ProbeHandlerError();
        case 'unsampled':
          throw new ProbeUnsampledError();
        case 'nack':
          // The package's settlement path while the span is active: otelhelper.messaging.settlement=nack.
          ch.nack(msg, false, false);
          state.settled = true;
          return;
        case 'delayed':
          await sleep(cfg.delayMs);
          return;
        default:
          throw new UnexpectedCaseError();
      }
    };
    const handleRpc = async (kase, msg) => {
      if (kase !== 'rpc') throw new UnexpectedCaseError();
      const { replyTo, correlationId } = msg.properties;
      if (!replyTo) throw new UnexpectedCaseError();
      await confirmPublish(replies, '', replyTo, 'rpc-reply', { correlationId });
    };
    const mainTag = await rabbitConsume(ch, `${cfg.prefix}.main`, handleMain, (kase, err) => {
      judgeOutcome(`consume queue=main`, kase, err);
      main.add(kase);
    });
    const rpcTag = await rabbitConsume(ch, `${cfg.prefix}.rpc`, handleRpc, (kase, err) => {
      judgeOutcome(`consume queue=rpc`, kase, err);
      rpc.add(kase);
    });
    touch(cfg, 'consumer-ready');
    await untilDeadline(Promise.all([main.done, rpc.done]), deadline, 'the main and rpc messages');
    checkCases('consume queue=main', main.cases, ['ok', 'ok', 'ok', 'fail', 'nack', 'delayed', 'unsampled']);
    checkCases('consume queue=rpc', rpc.cases, ['rpc']);
    await ch.cancel(mainTag.consumerTag);
    await ch.cancel(rpcTag.consumerTag);
    // Linger with the connection open: the gauge must export the final DLQ depth (3).
    await lingerAndShutdown(cfg);
    gauge.unregister();
  } finally {
    await conn.close().catch(() => undefined);
  }
}

async function rabbitLinkOnly(cfg, amqplib, deadline) {
  const conn = await rabbitConnect(cfg, amqplib);
  try {
    const ch = await conn.createChannel();
    ch.on('error', (err) => failure(`consume channel error type=${errType(err)}`));
    await declareLegQueues(cfg, ch, ['linkonly']);
    await ch.prefetch(1);
    const seen = counter(2);
    // Link-only through rabbitmqInstrumentation({ linkOnly: true }).
    await rabbitConsume(ch, `${cfg.prefix}.linkonly`, async (kase) => {
      if (kase !== 'linkonly') throw new UnexpectedCaseError();
    }, (kase, err) => {
      judgeOutcome('consume queue=linkonly', kase, err);
      seen.add(kase);
    });
    touch(cfg, 'linkonly-ready');
    await untilDeadline(seen.done, deadline, '2 link-only messages');
  } finally {
    await conn.close().catch(() => undefined);
  }
}

async function rabbitProducer(cfg, amqplib, deadline) {
  const conn = await rabbitConnect(cfg, amqplib);
  const main = `${cfg.prefix}.main`;
  try {
    await waitFiles(cfg, ['consumer-ready', 'linkonly-ready'], deadline);
    const ch = await conn.createConfirmChannel();
    ch.on('error', (err) => failure(`publish channel error type=${errType(err)}`));
    await rootSpan(cfg, async (tracer) => {
      const sendCase = async (name, queue, kase) => {
        await confirmPublish(ch, '', queue, kase);
        log(`step=${name} case=${kase} outcome=ok`);
      };
      if (cfg.role === 'producer-off') {
        await step(tracer, 'unsampled', () => sendCase('unsampled', main, 'unsampled'));
        return;
      }
      await step(tracer, 'send', async () => {
        for (let i = 0; i < 3; i += 1) await sendCase('send', main, 'ok');
      });
      await step(tracer, 'fail', () => sendCase('fail', main, 'fail'));
      await step(tracer, 'nack', () => sendCase('nack', main, 'nack'));
      await step(tracer, 'rpc', async () => {
        // A server-named exclusive auto-delete reply queue, consumed through the helper.
        const { queue: replyQueue } = await ch.assertQueue('', { exclusive: true, autoDelete: true });
        const correlationId = `${cfg.run}-rpc-1`;
        const replied = counter(1);
        const consumed = await rabbitConsume(ch, replyQueue, async (kase, msg) => {
          if (kase !== 'rpc-reply' || msg.properties.correlationId !== correlationId) throw new UnexpectedCaseError();
        }, (kase, err) => {
          judgeOutcome('step=rpc reply', kase, err);
          replied.add(kase);
        });
        await confirmPublish(ch, '', `${cfg.prefix}.rpc`, 'rpc', { replyTo: replyQueue, correlationId });
        log('step=rpc case=rpc outcome=ok');
        await untilDeadline(replied.done, Math.min(deadline, Date.now() + 30_000), 'the rpc reply');
        await ch.cancel(consumed.consumerTag);
      });
      await step(tracer, 'linkonly', async () => {
        for (let i = 0; i < 2; i += 1) await sendCase('linkonly', `${cfg.prefix}.linkonly`, 'linkonly');
      });
      await step(tracer, 'broker_error', async () => {
        // A dedicated channel: the broker closes it with 404 not-found.
        const bad = await conn.createConfirmChannel();
        bad.on('error', () => undefined);
        await expectFailure('broker_error', 'ok', () => confirmPublish(bad, `${cfg.prefix}.no-such-exchange`, main, 'ok'));
      });
      await step(tracer, 'closed_channel', async () => {
        const closed = await conn.createConfirmChannel();
        closed.on('error', () => undefined);
        await closed.close();
        await expectFailure('closed_channel', 'ok', () => confirmPublish(closed, '', main, 'ok'));
      });
      await step(tracer, 'delayed', () => sendCase('delayed', main, 'delayed'));
    });
    await lingerAndShutdown(cfg);
  } finally {
    await conn.close().catch(() => undefined);
  }
}

async function rabbitRing(cfg, amqplib, deadline) {
  const conn = await rabbitConnect(cfg, amqplib);
  const readyName = `ring-ready-${cfg.lang}`;
  try {
    const ch = await conn.createConfirmChannel();
    ch.on('error', (err) => failure(`ring channel error type=${errType(err)}`));
    const queueOf = (i) => `${cfg.ringPrefix}.${i}`;
    for (const i of [cfg.ringIn, cfg.ringOut, cfg.ringStart]) {
      if (i !== undefined) await ch.assertQueue(queueOf(i), { durable: true });
    }
    await ch.prefetch(1);
    const seen = counter(cfg.ringMessages);
    if (cfg.ringIn !== undefined) {
      await rabbitConsume(ch, queueOf(cfg.ringIn), async (kase) => {
        if (kase !== 'ring') throw new UnexpectedCaseError();
        // Inside the process span: the relay publish is its child.
        if (cfg.ringOut !== undefined) await confirmPublish(ch, '', queueOf(cfg.ringOut), 'ring');
      }, (kase, err) => {
        judgeOutcome(`ring queue=${cfg.ringIn}`, kase, err);
        seen.add(kase);
      });
    }
    touch(cfg, readyName);
    if (cfg.ringStart !== undefined) {
      await waitFiles(cfg, cfg.ringPeers.map((p) => `ring-ready-${p}`), deadline);
      const tracer = getTracer(SCOPE);
      for (let i = 1; i <= cfg.ringMessages; i += 1) {
        await tracer.startActiveSpan(RING_SPAN, { root: true, attributes: { 'probe.ring.message': i } }, async (span) => {
          try {
            await confirmPublish(ch, '', queueOf(cfg.ringStart), 'ring');
            log(`ring start message=${i} outcome=ok`);
          } catch (err) {
            failure(`ring start message=${i} type=${errType(err)}`);
          } finally {
            span.end();
          }
        });
      }
    }
    if (cfg.ringIn !== undefined) await untilDeadline(seen.done, deadline, `${seen.target} ring messages`);
    await lingerAndShutdown(cfg);
  } finally {
    await conn.close().catch(() => undefined);
  }
}

async function runRabbit(cfg, deadline) {
  const rabbitHelper = require('@staffops/otel-helper-rabbitmq');
  setup({ instrumentations: [rabbitHelper.rabbitmqInstrumentation({ linkOnly: cfg.role === 'linkonly' })] });
  // After setup(): connect() records the configured broker address and the virtual host.
  const amqplib = require('amqplib');
  switch (cfg.role) {
    case 'producer':
    case 'producer-off':
      return rabbitProducer(cfg, amqplib, deadline);
    case 'consumer':
      return rabbitConsumer(cfg, amqplib, rabbitHelper, deadline);
    case 'linkonly':
      return rabbitLinkOnly(cfg, amqplib, deadline);
    default:
      return rabbitRing(cfg, amqplib, deadline);
  }
}

// --- main -------------------------------------------------------------------------------------

let shutDown = false;

/** Lingers PROBE_LINGER_S (metric export, gauge collection), then the helper's shutdown and flush. */
async function lingerAndShutdown(cfg) {
  if (shutDown) return;
  await sleep(cfg.lingerMs);
  shutDown = true;
  try {
    await shutdown(15_000);
    log('telemetry flushed');
  } catch (err) {
    failure(`telemetry shutdown incomplete type=${errType(err)}`);
  }
}

async function main() {
  let cfg;
  try {
    cfg = settings();
  } catch (err) {
    console.error(`mqprobe: bad environment: ${err.message}`);
    return 1;
  }
  log(`start system=${cfg.system} role=${cfg.role}`);
  // amqplib ignores what a consume callback returns: the helper's promise of a failing handler is then
  // unhandled. Errors already judged here are expected or counted; any other rejection is a failure.
  process.on('unhandledRejection', (reason) => {
    if (reason && typeof reason === 'object' && judged.has(reason)) return;
    failure(`unhandled rejection type=${errType(reason)}`);
  });
  const deadline = Date.now() + cfg.timeoutMs;
  const watchdog = setTimeout(() => {
    failure('PROBE_TIMEOUT_S expired');
    shutdown(5_000).catch(() => undefined).finally(() => process.exit(1));
  }, cfg.timeoutMs + cfg.lingerMs + 20_000);
  try {
    if (cfg.system === 'kafka') await runKafka(cfg, deadline);
    else await runRabbit(cfg, deadline);
  } catch (err) {
    // Type only (no URL, no broker or driver text), except this program's own timeouts.
    if (err instanceof ProbeTimeoutError) failure(`role failed: ${err.message}`);
    else failure(`role failed type=${errType(err)}`);
  }
  await lingerAndShutdown(cfg);
  clearTimeout(watchdog);
  if (failures) {
    console.error(`mqprobe: done with ${failures} failure(s)`);
    return 1;
  }
  log('done');
  return 0;
}

// Exit explicitly once the flush is done: a handle left open must not keep the Job running.
main().then((code) => process.exit(code), () => process.exit(1));
