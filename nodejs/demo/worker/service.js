// demo-node-worker logic (specs/demo-environment DE3c; DE-D5, DE-D6, DE-D7,
// DE-D8): the load driver (POST /orders on the scenario cycle, root span
// demo.drive) and the queue consumer (Redis Streams, CONSUMER span with a link
// to and parent = the producer). Collaborators are injected so the logic is
// unit-tested with fakes (DE17 (b)); app.js wires the real clients.
'use strict';

const { setTimeout: sleep } = require('node:timers/promises');

const { CONSUMER_GROUP, consumerSpan } = require('../lib/messaging');
const { errorTypeOf, markPropagated } = require('../lib/failure');
const { waitUntil, withoutTracing } = require('../lib/quiet');
const { buildOrder } = require('../lib/scenarios');

const READ_COUNT = 10;
// Shutdown budget (DE-D7 amendment 2026-12-01): drives in flight get at most
// DRIVE_GRACE_MS, then the telemetry flush at most FLUSH_TIMEOUT_MS, together
// below the pod's terminationGracePeriodSeconds (15 s, demo.sh).
// 7.5 s since MX19 (was 8 s): the consumers stop inside it, and the messaging close (1.5 s)
// and the Redis close (0.3 s) come before the flush.
const DRIVE_GRACE_MS = 8_000;
const FLUSH_TIMEOUT_MS = 5_000;
// Drives running at once; a tick at the cap is skipped, the same cap in the four languages.
const MAX_IN_FLIGHT = 32;
const SKIP_WARN_EVERY_MS = 60_000;

/** The innermost `cause` of an error chain (bounded, cycles stop it). */
function rootCause(err) {
  let current = err;
  for (let i = 0; i < 10 && current instanceof Error && current.cause !== undefined; i += 1) current = current.cause;
  return current;
}

/**
 * @param {object} deps
 *   `{ tracer, startRootSpan, log, fetch, redis, stream, consumer, redisAddr: {host, port},
 *      apiBase, intervalMs, pollMs, requestTimeoutMs = 10000, timers = globalThis, pause = sleep }`
 */
function createWorker(deps) {
  const {
    tracer, startRootSpan, log, redis, stream, consumer, redisAddr, intervalMs, pollMs,
    requestTimeoutMs = 10_000, timers = globalThis, pause = sleep, maxInFlight = MAX_IN_FLIGHT, now = Date.now,
  } = deps;
  const fetchFn = deps.fetch ?? globalThis.fetch;
  const ordersUrl = `${deps.apiBase}/orders`;
  const healthUrl = `${deps.apiBase}/health`;
  const inFlight = new Set();
  let stopping = false;
  let driveTimer;
  let skipped = 0; // ticks skipped at the cap since the last warning

  /** One request of the cycle in its own root span demo.drive (DE-D7, DE-D8 rule). */
  async function drive(seq) {
    const order = buildOrder(seq);
    await startRootSpan('demo.drive', async (span) => {
      let status;
      try {
        const res = await fetchFn(ordersUrl, {
          method: 'POST',
          headers: { 'content-type': 'application/json' },
          body: JSON.stringify(order),
          signal: AbortSignal.timeout(requestTimeoutMs),
        });
        status = res.status;
        await res.arrayBuffer(); // drain, so the connection is reused
      } catch (err) {
        // No answer at all: the exception type name of the root cause (DE-D7 r3.5).
        const type = errorTypeOf(rootCause(err));
        markPropagated(span, type);
        span.setAttribute('demo.outcome', 'error');
        log.warn({ 'error.type': type }, 'order request failed');
        return;
      }
      if (status >= 200 && status < 300) {
        span.setAttribute('demo.outcome', 'ok');
        return;
      }
      markPropagated(span, status);
      span.setAttribute('demo.outcome', 'error');
      log.warn({ 'http.response.status_code': status }, 'order request failed');
    }, { tracer, attributes: { 'demo.scenario': order.scenario } });
  }

  /**
   * One drive at once (t0), then one per interval at a fixed rate, each on
   * its own: a slow request never delays the next tick (DE-D7 r3.5, amendment
   * 2026-12-01). Drives in flight are tracked for the shutdown drain; a tick
   * with `maxInFlight` drives running is skipped (seq does not advance), with
   * one warning per minute at most.
   */
  function startDriving() {
    let seq = 0;
    let lastWarn;
    const tick = () => {
      if (inFlight.size >= maxInFlight) {
        skipped += 1;
        if (lastWarn === undefined || now() - lastWarn >= SKIP_WARN_EVERY_MS) {
          log.warn({ 'demo.drives_in_flight': maxInFlight, 'demo.ticks_skipped': skipped }, 'drive skipped: too many drives in flight');
          lastWarn = now();
          skipped = 0;
        }
        return;
      }
      seq += 1;
      const running = drive(seq).catch((err) => log.warn({ 'error.type': errorTypeOf(err) }, 'drive cycle failed'));
      inFlight.add(running);
      running.finally(() => inFlight.delete(running));
    };
    tick();
    driveTimer = timers.setInterval(() => { if (!stopping) tick(); }, intervalMs);
  }

  /**
   * Stops driving and polling and waits for the drives in flight, at most
   * `maxMs` (the shutdown budget's drive grace); they are not cancelled,
   * so the shutdown marks no demo.drive ERROR (DE-D7 amendment 2026-12-01).
   */
  async function stop(maxMs = DRIVE_GRACE_MS) {
    stopping = true;
    if (driveTimer !== undefined) timers.clearInterval(driveTimer);
    if (skipped > 0) { // the ticks skipped since the last warning, once at stop
      log.warn({ 'demo.drives_in_flight': maxInFlight, 'demo.ticks_skipped': skipped }, 'drive skipped: too many drives in flight');
      skipped = 0;
    }
    if (inFlight.size === 0) return;
    let timer;
    const cap = new Promise((resolve) => { timer = timers.setTimeout(resolve, maxMs); });
    await Promise.race([Promise.allSettled([...inFlight]), cap]);
    timers.clearTimeout(timer);
  }

  /** Creates the consumer group (and the stream) unless it exists; no command fails on the normal path. */
  async function ensureGroup() {
    if (await redis.exists(stream)) {
      const groups = await redis.xInfoGroups(stream);
      if (groups.some((g) => String(g.name) === CONSUMER_GROUP)) return;
    }
    try {
      await redis.xGroupCreate(stream, CONSUMER_GROUP, '$', { MKSTREAM: true });
    } catch (err) {
      // Another worker created it between the check and the create.
      if (!String(err?.message ?? '').startsWith('BUSYGROUP')) throw err;
    }
  }

  /** One message in its CONSUMER span: the record and the XACK are inside it (DE-D6, DR4). */
  async function processMessage(message) {
    const fields = message.message ?? {};
    const { name, parent, options } = consumerSpan(stream, redisAddr, String(message.id), fields);
    await tracer.startActiveSpan(name, options, parent, async (span) => {
      try {
        log.info({
          'order.id': String(fields.order_id ?? ''),
          'demo.scenario': String(fields.scenario ?? ''),
        }, 'order event processed');
        await redis.xAck(stream, CONSUMER_GROUP, message.id);
      } finally {
        span.end();
      }
    });
  }

  /**
   * One XREADGROUP COUNT 10 without BLOCK (DE-D5), always with tracing
   * suppressed: it happens before any producer context exists, and an idle
   * poll would be a root span (DE-D11 r3.6). Each message's CONSUMER span and
   * its XACK are traced.
   */
  async function pollOnce() {
    try {
      const reply = await withoutTracing(() => redis.xReadGroup(CONSUMER_GROUP, consumer, { key: stream, id: '>' }, { COUNT: READ_COUNT }));
      for (const s of reply ?? []) {
        for (const message of s.messages ?? []) await processMessage(message);
      }
    } catch (err) {
      log.warn({ 'error.type': errorTypeOf(err) }, 'queue poll failed');
      // NOGROUP after a Redis restart: create the group again.
      if (String(err?.message ?? '').startsWith('NOGROUP')) await ensureGroup().catch(() => {});
    }
  }

  /** pollOnce every pollMs, one at a time; an overrun skips the wait (no burst). */
  async function consumeLoop() {
    while (!stopping) {
      const started = Date.now();
      await pollOnce();
      if (stopping) return;
      await pause(Math.max(0, pollMs - (Date.now() - started)));
    }
  }

  /** Resolves true once the api's /health answers 200 (probed untraced, DE-D11 r3.6); false when stopping. */
  function waitForApi(intervalMs = 1_000) {
    return waitUntil(() => withoutTracing(async () => {
      const res = await fetchFn(healthUrl, { signal: AbortSignal.timeout(2_000) });
      await res.arrayBuffer();
      return res.status === 200;
    }), { intervalMs, shouldStop: () => stopping, onWait: () => log.info({}, 'waiting for the api to be ready'), pause });
  }

  return {
    drive, startDriving, stop, ensureGroup, processMessage, pollOnce, consumeLoop, waitForApi,
    inFlight: () => inFlight.size,
  };
}

/** The order id and scenario of a messaging body (JSON); empty strings when it does not parse. */
function orderFields(body) {
  try {
    const parsed = JSON.parse(Buffer.isBuffer(body) ? body.toString('utf8') : String(body ?? ''));
    return { 'order.id': String(parsed?.order_id ?? ''), 'demo.scenario': String(parsed?.scenario ?? '') };
  } catch {
    return { 'order.id': '', 'demo.scenario': '' };
  }
}

/**
 * The worker's handling of one Kafka or RabbitMQ order event (MQ-D25 item 5): one INFO record
 * inside the package's process span; a RabbitMQ message the worker nacks on purpose (every
 * tenth) says so. The commit, ack and nack are done by lib/kafka.js and lib/rabbitmq.js.
 */
function createOrderEventHandlers(log) {
  return {
    kafka: (payload) => {
      log.info({ 'messaging.system.name': 'kafka', ...orderFields(payload.message?.value) }, 'order event processed');
    },
    rabbitmq: (msg, { nack }) => {
      log.info({ 'messaging.system.name': 'rabbitmq', ...orderFields(msg.content), 'demo.settlement': nack ? 'nack' : 'ack' },
        nack ? 'order event dead-lettered on purpose' : 'order event processed');
    },
  };
}

module.exports = { DRIVE_GRACE_MS, FLUSH_TIMEOUT_MS, MAX_IN_FLIGHT, createOrderEventHandlers, createWorker, orderFields, rootCause };
