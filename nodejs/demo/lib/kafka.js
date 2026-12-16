// The demo's Kafka hop (specs/messaging-instrumentation MQ-D25 items 2, 3 and 5):
// kafkajs through @staffops/otel-helper-kafka, which makes the send and process
// spans. The api sends with `acks: -1`; the worker consumes with `eachMessage`,
// `autoCommit: false` and `fromBeginning: true`, commits after each message and
// once more on shutdown, before the consumer stops (kafkajs drops the group at stop()). The kafkajs objects are injected (app.js wires them), so
// the logic is unit-tested with fakes.
'use strict';

const { DeadlineExceededError, sleep } = require('./bounds');
const { createDeclarer } = require('./declarer');
const { errorTypeOf } = require('./failure');

const SYSTEM = 'kafka';

/**
 * Bound of one Kafka send (cross-language decision of MX19: a send opened during an outage ends
 * within 10 s). kafkajs has no single delivery timeout, so the bound is built from its parts:
 * every attempt can take a connection timeout, a request timeout and the produce request's
 * acknowledgement timeout, and there are `retries + 1` attempts with a backoff between them
 * (kafkajs: `initialRetryTime * 2^n`, randomized by at most 20 %, capped at `maxRetryTime`).
 * {@link kafkaSendWorstCaseMs} adds them up; a unit test keeps it below KAFKA_SEND_TIMEOUT_MS.
 */
const KAFKA_SEND_TIMEOUT_MS = 10_000;
/** The api's `new Kafka({...})` timeouts (ms). */
const KAFKA_CLIENT_TIMEOUTS = Object.freeze({ connectionTimeout: 1_000, requestTimeout: 1_500 });
/** The produce request's `timeout` (the broker's wait for the acknowledgements, acks -1). */
const KAFKA_ACK_TIMEOUT_MS = 1_000;
/** The api client's and producer's retry policy. */
const KAFKA_PRODUCER_RETRY = Object.freeze({ retries: 1, initialRetryTime: 300, maxRetryTime: 1_000 });

/** What one send can take at most with the settings above (not measured; the formula of the comment above). */
function kafkaSendWorstCaseMs({ timeouts = KAFKA_CLIENT_TIMEOUTS, ackTimeoutMs = KAFKA_ACK_TIMEOUT_MS, retry = KAFKA_PRODUCER_RETRY } = {}) {
  const attempt = timeouts.connectionTimeout + timeouts.requestTimeout + ackTimeoutMs;
  let backoff = 0;
  for (let n = 0; n < retry.retries; n += 1) backoff += Math.min(retry.maxRetryTime, retry.initialRetryTime * 2 ** n * 1.2);
  return (retry.retries + 1) * attempt + backoff;
}

// kafkajs error types (`err.type`) of a missing topic. A client can keep the id of a
// deleted topic, hence UNKNOWN_TOPIC_ID too (MQ-D25 item 2, not verified per client).
const UNKNOWN_TOPIC_TYPES = new Set(['UNKNOWN_TOPIC_OR_PARTITION', 'UNKNOWN_TOPIC_ID']);
const TOPIC_EXISTS_TYPE = 'TOPIC_ALREADY_EXISTS';

/** The errors of a kafkajs failure: the error, its `cause` / `originalError` chain and aggregated `errors` (bounded). */
function errorChain(err) {
  const out = [];
  const queue = [err];
  while (queue.length > 0 && out.length < 20) {
    const e = queue.shift();
    if (e === null || typeof e !== 'object' || out.includes(e)) continue;
    out.push(e);
    queue.push(e.cause, e.originalError);
    if (Array.isArray(e.errors)) queue.push(...e.errors);
  }
  return out;
}

/**
 * The `error.type` the helper's send span gets for a kafkajs failure (otel-helper-kafka
 * `sendErrorType`): the protocol name of the first kafkajs protocol error (an integer `code`
 * and a string `type`) in the error or its `cause` chain — `UNKNOWN_SERVER_ERROR` for code -1 —
 * else the D15 type of the error.
 */
function kafkaErrorType(err) {
  const seen = new Set();
  for (let e = err, depth = 0; depth < 10 && e !== null && typeof e === 'object' && !seen.has(e); depth += 1, e = e.cause) {
    seen.add(e);
    if (Number.isInteger(e.code) && typeof e.type === 'string') return e.code === -1 ? 'UNKNOWN_SERVER_ERROR' : e.type;
  }
  return errorTypeOf(err);
}

/** True when the failure says the topic (or its id) is unknown to the broker. */
function isUnknownTopic(err) {
  return errorChain(err).some((e) => UNKNOWN_TOPIC_TYPES.has(e.type));
}

/** True when the failure is only "the topic already exists". */
function isTopicExists(err) {
  return errorChain(err).some((e) => e.type === TOPIC_EXISTS_TYPE);
}

/**
 * Creates the topic (one partition, replication 1) through a short-lived admin client;
 * "already exists" is success (kafkajs resolves false, or a TOPIC_ALREADY_EXISTS error).
 */
async function declareKafkaTopic(admin, topic) {
  await admin.connect();
  try {
    await admin.createTopics({ topics: [{ topic, numPartitions: 1, replicationFactor: 1 }], waitForLeaders: true });
  } catch (err) {
    if (!isTopicExists(err)) throw err;
  } finally {
    await admin.disconnect().catch(() => {});
  }
}

/**
 * The api's producer: `send(value)` waits for the topic's declaration (the first one, or the
 * one after an invalidation) and sends one message with acks from all replicas. A failed send
 * invalidates the declaration (an unknown topic, or a broker that came back empty), so the next
 * send declares again first.
 *
 * @param {object} deps `{ kafka, producer, topic, log, pause?, isStopping? }`
 */
function createKafkaSender(deps) {
  const { kafka, producer, topic, log, pause, isStopping } = deps;
  const declarer = createDeclarer({
    system: SYSTEM,
    log,
    pause,
    isStopping,
    declare: async () => {
      await declareKafkaTopic(kafka.admin(), topic);
      await producer.connect();
    },
  });

  /**
   * `expired` (optional) is the caller's bound: a send whose declaration is still pending when
   * it passes is skipped, never started late (an abandoned call must not send afterwards).
   */
  async function send(value, { expired } = {}) {
    let late = false;
    let ready;
    if (expired === undefined) {
      ready = await declarer.ensure();
    } else {
      void expired.then(() => { late = true; });
      ready = await Promise.race([declarer.ensure(), expired.then(() => 'expired')]);
    }
    if (ready === 'expired' || late) throw new DeadlineExceededError(0);
    if (!ready) throw new Error('kafka producer is stopping');
    try {
      await producer.send({ topic, acks: -1, timeout: KAFKA_ACK_TIMEOUT_MS, messages: [{ value }] });
    } catch (err) {
      declarer.invalidate();
      throw err;
    }
  }

  return { send, start: () => declarer.ensure(), ready: () => declarer.ready(), declarer };
}

/** The offset to commit after `message` (the next one to read). */
function nextOffset(message) {
  return (BigInt(message.offset) + 1n).toString();
}

/**
 * The worker's consumer: declares the topic, builds a consumer of the group, subscribes from
 * the beginning and runs `eachMessage` (the package's automatic process span) with
 * `handle(payload)` and a commit of that message inside it, on the consumer that delivered it.
 * After a crash kafkajs does not restart itself (`restart: false`) the consumer is closed and
 * built again; after an unknown-topic crash kafkajs restarts it, and the topic is declared again
 * here (MQ-D25 item 2).
 *
 * @param {object} deps
 *   `{ createConsumer() -> kafkajs consumer, admin() -> kafkajs admin, topic, log, handle(payload), pause?, retryMs?, isStopping? }`
 */
function createKafkaConsumer(deps) {
  const { createConsumer, admin, topic, log, handle, pause = sleep, retryMs = 1_000 } = deps;
  let stopping = false;
  let consumer;
  let rebuilding;
  const committed = new Map(); // partition -> the last offset handed to commitOffsets
  const isStopping = () => stopping || (deps.isStopping?.() ?? false);
  const declarer = createDeclarer({ system: SYSTEM, log, pause, isStopping, declare: () => declareKafkaTopic(admin(), topic) });

  async function eachMessage(payload, owner = consumer) {
    await handle(payload);
    const offset = nextOffset(payload.message);
    committed.set(payload.partition, offset);
    try {
      await owner.commitOffsets([{ topic: payload.topic, partition: payload.partition, offset }]);
    } catch (err) {
      // The shutdown commit or the next message's commit covers it; a redelivery is allowed.
      log.warn({ 'messaging.system.name': SYSTEM, 'error.type': errorTypeOf(err) }, 'kafka commit failed');
    }
  }

  /** Disconnects `c` when the worker started stopping during a build step; true when it did. */
  async function abandoned(c) {
    if (!isStopping()) return false;
    if (consumer === c) consumer = undefined;
    await c.disconnect().catch(() => {});
    return true;
  }

  async function build() {
    if (!(await declarer.ensure()) || isStopping()) return;
    const c = createConsumer();
    consumer = c;
    c.on(c.events.CRASH, (event) => {
      const error = event?.payload?.error;
      log.warn({ 'messaging.system.name': SYSTEM, 'error.type': kafkaErrorType(error) }, 'kafka consumer crashed');
      if (event?.payload?.restart === false) {
        void rebuild(c);
      } else if (isUnknownTopic(error)) {
        // kafkajs restarts the consumer itself; the topic is declared again before it fetches.
        declarer.invalidate();
        void declarer.ensure();
      }
    });
    await c.connect();
    if (await abandoned(c)) return;
    await c.subscribe({ topics: [topic], fromBeginning: true });
    if (await abandoned(c)) return;
    await c.run({ autoCommit: false, eachMessage: (payload) => eachMessage(payload, c) });
    await abandoned(c);
  }

  /** Closes `failed` (when it is still the current consumer) and builds a new one, with backoff. */
  function rebuild(failed) {
    if (stopping || failed !== consumer || rebuilding !== undefined) return rebuilding;
    declarer.invalidate();
    rebuilding = (async () => {
      await failed.disconnect().catch(() => {});
      if (consumer === failed) consumer = undefined;
      await start();
    })().finally(() => { rebuilding = undefined; });
    return rebuilding;
  }

  /** Builds and runs the consumer, retrying with backoff until it runs or the worker stops. */
  async function start() {
    for (let attempt = 1; !isStopping(); attempt += 1) {
      try {
        await build();
        return;
      } catch (err) {
        log.warn({ 'messaging.system.name': SYSTEM, attempt, 'error.type': errorTypeOf(err) }, 'kafka consumer not started, retrying');
        const failed = consumer;
        consumer = undefined;
        if (failed !== undefined) await failed.disconnect().catch(() => {});
        declarer.invalidate();
        await pause(retryMs);
      }
    }
  }

  /**
   * Commits the last offsets once more (a failed per-message commit is retried here), then stops
   * fetching; resolves once the message being handled (and its own commit) is done. The commit
   * comes first: kafkajs drops the consumer group at stop(), so a commit after it cannot work.
   */
  async function stop() {
    stopping = true;
    const c = consumer;
    if (c === undefined) return;
    if (committed.size > 0) {
      try {
        await c.commitOffsets([...committed].map(([partition, offset]) => ({ topic, partition, offset })));
      } catch (err) {
        log.warn({ 'messaging.system.name': SYSTEM, 'error.type': errorTypeOf(err) }, 'kafka commit failed');
      }
    }
    await c.stop();
  }

  /** Shutdown step after stop(): the disconnect. */
  function closeSteps({ disconnectMs }) {
    return [
      { name: 'kafka-consumer-disconnect', timeoutMs: disconnectMs, run: async () => { if (consumer !== undefined) await consumer.disconnect(); } },
    ];
  }

  return { start, stop, closeSteps, eachMessage, rebuild, current: () => consumer, declarer };
}

module.exports = {
  KAFKA_ACK_TIMEOUT_MS, KAFKA_CLIENT_TIMEOUTS, KAFKA_PRODUCER_RETRY, KAFKA_SEND_TIMEOUT_MS, SYSTEM, kafkaErrorType, kafkaSendWorstCaseMs, createKafkaConsumer, createKafkaSender, declareKafkaTopic, errorChain, isTopicExists, isUnknownTopic, nextOffset,
};
