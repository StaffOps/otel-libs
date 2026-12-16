// The demo's RabbitMQ hop (specs/messaging-instrumentation MQ-D25 items 2, 3 and 5):
// amqplib through @staffops/otel-helper-rabbitmq, which makes the publish and
// process spans and the dead-letter queue gauge. amqplib does not reconnect: the
// session here reconnects with backoff and declares the whole topology on every new
// channel (after a reconnect, and after a channel closed by an AMQP 404). The
// amqplib objects are injected (app.js wires them), so the logic is unit-tested
// with fakes.
'use strict';

const { BACKOFF_INITIAL_MS, nextBackoff, sleep } = require('./bounds');
const { DLQ_MAX_LENGTH } = require('./brokers');
const { ERROR_TYPE } = require('./errors');
const { errorTypeOf } = require('./failure');

const SYSTEM = 'rabbitmq';

/**
 * Declares everything both processes use, with identical arguments in both (MQ-D25 item 2):
 * the fanout dead-letter exchange, the dead-letter queue (x-max-length 10) and its binding,
 * the direct exchange, the queue dead-lettering to the fanout exchange and its binding
 * `order`. A declare of an existing object with the same arguments is a no-op (success).
 */
async function declareRabbitTopology(channel, names) {
  // Everything durable, identical in the api and the worker (cross-language decision of MX19).
  await channel.assertExchange(names.dlx, 'fanout', { durable: true, autoDelete: false });
  await channel.assertQueue(names.dlq, { durable: true, exclusive: false, autoDelete: false, arguments: { 'x-max-length': DLQ_MAX_LENGTH } });
  await channel.bindQueue(names.dlq, names.dlx, '');
  await channel.assertExchange(names.exchange, 'direct', { durable: true, autoDelete: false });
  await channel.assertQueue(names.queue, { durable: true, exclusive: false, autoDelete: false, arguments: { 'x-dead-letter-exchange': names.dlx } });
  await channel.bindQueue(names.queue, names.exchange, names.routingKey);
}

/**
 * AMQP 0-9-1 reply codes -> the lower-hyphen names the helper's spans use as `error.type`
 * (the table of otel-helper-rabbitmq `AMQP_REPLY_NAMES`, design MQ-D11 item 2); any other code is `_OTHER`.
 */
const AMQP_REPLY_NAMES = new Map([
  [311, 'content-too-large'], [312, 'no-route'], [313, 'no-consumers'], [320, 'connection-forced'],
  [402, 'invalid-path'], [403, 'access-refused'], [404, 'not-found'], [405, 'resource-locked'],
  [406, 'precondition-failed'], [501, 'frame-error'], [502, 'syntax-error'], [503, 'command-invalid'],
  [504, 'channel-error'], [505, 'unexpected-frame'], [506, 'resource-error'], [530, 'not-allowed'],
  [540, 'not-implemented'], [541, 'internal-error'],
]);

/** The `error.type` of an AMQP reply code: its name, else `_OTHER`. */
function amqpReplyName(code) {
  return AMQP_REPLY_NAMES.get(code) ?? '_OTHER';
}

/**
 * A publish the broker returned (mandatory, no route): a send failure, never silent (principle 8).
 * Its `error.type` is the reply code's name (312 `no-route`), the one the helper's send span gets.
 */
class MessageReturnedError extends Error {
  constructor(replyCode) {
    super(`message returned by the broker (reply code ${replyCode})`);
    this.name = 'MessageReturnedError';
    this.replyCode = replyCode;
  }

  get [ERROR_TYPE]() {
    return amqpReplyName(this.replyCode);
  }
}

/** A publish without an open channel (the session is connecting). */
class ChannelUnavailableError extends Error {
  constructor() {
    super('no open RabbitMQ channel');
    this.name = 'ChannelUnavailableError';
  }
}

/**
 * One connection and one channel, kept open: `connect()` (amqplib.connect with the options
 * object), a confirm channel or a plain one, the topology declared on it, then `onOpen({
 * connection, channel, newConnection })`. A closed channel (connection still open) is opened
 * and declared again; a closed connection is reconnected; both with backoff. Readiness is
 * latched after the first open (MQ-D25 item 2).
 *
 * @param {object} deps `{ connect(), confirm, names, log, onOpen?, pause = sleep, initialMs? }`
 */
function createRabbitSession(deps) {
  const { connect, confirm, names, log, onOpen = async () => {}, pause = sleep, initialMs = BACKOFF_INITIAL_MS } = deps;
  let connection;
  let channel;
  let stopping = false;
  let latched = false;
  let loop;

  function warn(err, message, extra = {}) {
    log.warn({ 'messaging.system.name': SYSTEM, ...extra, 'error.type': errorTypeOf(err) }, message);
  }

  async function openConnection() {
    const conn = await connect();
    conn.on('error', (err) => warn(err, 'rabbitmq connection error'));
    conn.on('close', () => {
      if (connection !== conn) return;
      connection = undefined;
      channel = undefined;
      schedule();
    });
    connection = conn;
    return conn;
  }

  async function openChannel(conn) {
    const ch = confirm ? await conn.createConfirmChannel() : await conn.createChannel();
    // An 'error' event without a listener would throw; the close that follows reopens it.
    ch.on('error', (err) => warn(err, 'rabbitmq channel error'));
    try {
      await declareRabbitTopology(ch, names);
    } catch (err) {
      await Promise.resolve().then(() => ch.close()).catch(() => {});
      throw err;
    }
    return ch;
  }

  async function run() {
    let delay = initialMs;
    for (let attempt = 1; !stopping; attempt += 1) {
      try {
        const fresh = connection === undefined;
        const conn = fresh ? await openConnection() : connection;
        const ch = await openChannel(conn);
        if (stopping) {
          await Promise.resolve().then(() => ch.close()).catch(() => {});
          return false;
        }
        ch.on('close', () => {
          if (channel !== ch) return;
          channel = undefined;
          schedule();
        });
        channel = ch;
        try {
          await onOpen({ connection: conn, channel: ch, newConnection: fresh });
        } catch (err) {
          channel = undefined;
          await Promise.resolve().then(() => ch.close()).catch(() => {});
          throw err;
        }
        if (!latched) log.info({ 'messaging.system.name': SYSTEM, attempt }, 'messaging topology declared');
        latched = true;
        return true;
      } catch (err) {
        if (attempt === 1 || attempt % 10 === 0) warn(err, 'messaging topology not declared, retrying', { attempt });
        await pause(delay);
        delay = nextBackoff(delay);
      }
    }
    return false;
  }

  /** Starts the open loop unless one runs or the channel is open; resolves when it ends. */
  function schedule() {
    if (stopping) return Promise.resolve(false);
    if (channel !== undefined) return Promise.resolve(true);
    if (loop === undefined) loop = run().finally(() => { loop = undefined; });
    return loop;
  }

  /** Shutdown steps: the channel before the connection (MQ-D25 item 5; MX15: the other order lost an ack). */
  function closeSteps({ channelMs, connectionMs }) {
    return [
      {
        name: 'rabbitmq-channel-close',
        timeoutMs: channelMs,
        run: async () => {
          stopping = true;
          const ch = channel;
          channel = undefined;
          if (ch !== undefined) await ch.close();
        },
      },
      {
        name: 'rabbitmq-connection-close',
        timeoutMs: connectionMs,
        run: async () => {
          stopping = true;
          const conn = connection;
          connection = undefined;
          if (conn !== undefined) await conn.close();
        },
      },
    ];
  }

  return {
    start: schedule,
    current: () => (channel === undefined ? undefined : { connection, channel }),
    ready: () => latched,
    stop: () => { stopping = true; },
    closeSteps,
  };
}

/**
 * The api's publisher on a confirm channel of `session` (MQ-D25 items 2 and 3): every publish is
 * `mandatory` with its own `messageId`; it resolves at the broker's ack and rejects on a nack,
 * a closed channel, or a return. The broker sends `basic.return` before the ack of a returned
 * message and amqplib emits `'return'` before it runs the confirm callback, so a return with the
 * message's id marks it, and the callback reads the mark (r4.3 item 2 note).
 *
 * `attach(channel)` is the session's `onOpen` part: one `'return'` listener per channel.
 *
 * @param {object} deps `{ session, names, newId() }` (`newId`: an opaque id, uuid hex in app.js)
 */
function createRabbitPublisher(deps) {
  const { names, newId } = deps;
  const pendingOf = new WeakMap(); // channel -> Map(messageId -> { returned, replyCode })

  function attach(channel) {
    const pending = new Map();
    pendingOf.set(channel, pending);
    channel.on('return', (msg) => {
      const entry = pending.get(msg?.properties?.messageId);
      if (entry === undefined) return;
      entry.returned = true;
      entry.replyCode = msg?.fields?.replyCode;
    });
  }

  function publish(body) {
    return new Promise((resolve, reject) => {
      const open = deps.session.current();
      if (open === undefined) {
        reject(new ChannelUnavailableError());
        return;
      }
      const { channel } = open;
      const pending = pendingOf.get(channel);
      const messageId = newId();
      const entry = { returned: false, replyCode: undefined };
      pending?.set(messageId, entry);
      const done = (err) => {
        pending?.delete(messageId);
        if (err) reject(err);
        else if (entry.returned) reject(new MessageReturnedError(entry.replyCode));
        else resolve();
      };
      try {
        channel.publish(names.exchange, names.routingKey, body, {
          mandatory: true, messageId, contentType: 'application/json', persistent: false,
        }, done);
      } catch (err) {
        pending?.delete(messageId);
        reject(err);
      }
    });
  }

  /** Waits for the confirms of the publishes in flight (the producer flush of the shutdown). */
  async function flush() {
    const open = deps.session.current();
    if (open !== undefined) await open.channel.waitForConfirms();
  }

  return { attach, publish, flush };
}

/**
 * The worker's consumer (MQ-D25 item 5): on every open channel, prefetch, `consume` with manual
 * acks (the package's automatic process span is around the callback), `handle(message)`, then
 * every tenth message nacked without requeue (the broker dead-letters it), the others acked,
 * inside the callback (the span gets the settlement attributes). On a new connection the
 * dead-letter queue gauge is registered on it (the previous registration ends).
 *
 * @param {object} deps `{ names, handle(message), registerQueueDepth?, log, nackEvery = 10, prefetch = 10 }`
 */
function createRabbitConsumer(deps) {
  const { names, handle, registerQueueDepth, log, nackEvery = 10, prefetch = 10 } = deps;
  let seen = 0;
  let consuming; // { channel, consumerTag }
  let gauge;
  let stopped = false;

  async function onOpen({ connection, channel, newConnection }) {
    if (registerQueueDepth !== undefined && (newConnection || gauge === undefined)) {
      gauge?.unregister();
      gauge = registerQueueDepth(connection, [names.dlq], { vhost: '/' });
    }
    if (stopped) return;
    await channel.prefetch(prefetch);
    const { consumerTag } = await channel.consume(names.queue, (msg) => onMessage(channel, msg), { noAck: false });
    consuming = { channel, consumerTag };
  }

  function onMessage(channel, msg) {
    if (msg === null) {
      // Cancelled by the broker (the queue was deleted): the channel is opened and declared again.
      log.warn({ 'messaging.system.name': SYSTEM }, 'rabbitmq consumer cancelled by the broker');
      Promise.resolve().then(() => channel.close()).catch(() => {});
      return undefined;
    }
    seen += 1;
    const nack = seen % nackEvery === 0;
    try {
      handle(msg, { nack });
    } catch (err) {
      // The message is still settled below; the failure is one WARN, not a lost delivery.
      log.warn({ 'messaging.system.name': SYSTEM, 'error.type': errorTypeOf(err) }, 'order event handling failed');
    } finally {
      if (nack) channel.nack(msg, false, false);
      else channel.ack(msg);
    }
    return undefined;
  }

  /** Stops the consumption: no new delivery after the cancel (the callback is synchronous). */
  async function stop() {
    stopped = true;
    const c = consuming;
    consuming = undefined;
    if (c !== undefined) await c.channel.cancel(c.consumerTag);
  }

  /** The gauge's shutdown step: it stops and closes its own channel. */
  function closeSteps({ gaugeMs }) {
    return [{ name: 'rabbitmq-gauge-unregister', timeoutMs: gaugeMs, run: async () => { gauge?.unregister(); gauge = undefined; } }];
  }

  return { onOpen, onMessage, stop, closeSteps, seen: () => seen };
}

module.exports = {
  AMQP_REPLY_NAMES, ChannelUnavailableError, amqpReplyName, MessageReturnedError, SYSTEM, createRabbitConsumer, createRabbitPublisher, createRabbitSession, declareRabbitTopology,
};
