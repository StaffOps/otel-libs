// Time bounds of the demo's messaging and MongoDB legs (specs/messaging-instrumentation
// MQ-D25 items 2, 4 and 5; specs/mongodb-instrumentation MG-D10): a deadline that
// abandons a call without cancelling it, the backoff of the declaration loops, and
// the shutdown steps that each get their own timeout.
'use strict';

const { setTimeout: sleep } = require('node:timers/promises');

const { errorTypeOf } = require('./failure');

/**
 * The error a bounded call ends with when its deadline passes first. Its name (the error.type of
 * the WARN records) is `TimeoutError`, Node.js's own timeout type (AbortSignal.timeout).
 */
class DeadlineExceededError extends Error {
  constructor(ms) {
    super(`not completed within ${ms} ms`);
    this.name = 'TimeoutError';
  }
}

/**
 * A deadline of `ms`: `expired` resolves `{ timedOut: true }` when it passes; `cancel()` clears
 * the timer (the process is held at most `ms`).
 */
function deadline(ms, timers = globalThis) {
  let handle;
  const expired = new Promise((resolve) => {
    handle = timers.setTimeout(() => resolve({ timedOut: true }), ms);
  });
  return { expired, cancel: () => timers.clearTimeout(handle) };
}

/**
 * The outcome of `fn()` or of the deadline, whichever comes first: `{ ok: true, value }`,
 * `{ ok: false, error }`, or `{ ok: false, error: DeadlineExceededError }`. Never rejects; a
 * call abandoned at the deadline keeps running and its late result is ignored.
 * `expired` (optional) is a shared deadline's promise; else a deadline of `ms` is made here.
 */
async function settleWithin(fn, ms, { timers = globalThis, expired } = {}) {
  const own = expired === undefined ? deadline(ms, timers) : undefined;
  const limit = expired ?? own.expired;
  let work;
  try {
    work = Promise.resolve(fn()).then((value) => ({ ok: true, value }), (error) => ({ ok: false, error }));
  } catch (error) {
    work = Promise.resolve({ ok: false, error });
  }
  const outcome = await Promise.race([work, limit.then(() => ({ ok: false, error: new DeadlineExceededError(ms) }))]);
  if (own !== undefined) own.cancel();
  return outcome;
}

/** Exponential backoff of the declaration loops: 500 ms doubling to 10 s (chosen, not measured). */
const BACKOFF_INITIAL_MS = 500;
const BACKOFF_MAX_MS = 10_000;

function nextBackoff(delayMs) {
  return Math.min(delayMs * 2, BACKOFF_MAX_MS);
}

/**
 * Runs the shutdown `steps` (`{ name, run(), timeoutMs }`) in order, each under its own timeout;
 * an overrun or a failure is one WARN record naming the step, and the next step runs
 * (MQ-D25 item 5: "an overrun abandons that call and goes on").
 */
async function runSteps(steps, { log, timers = globalThis }) {
  for (const step of steps) {
    const outcome = await settleWithin(step.run, step.timeoutMs, { timers });
    if (outcome.ok) continue;
    const abandoned = outcome.error instanceof DeadlineExceededError;
    log.warn({ 'demo.shutdown.step': step.name, 'error.type': errorTypeOf(outcome.error) },
      abandoned ? 'shutdown step abandoned' : 'shutdown step failed');
  }
}

/** The sum of the steps' timeouts: what runSteps can take at most. */
function stepsBudget(steps) {
  return steps.reduce((sum, step) => sum + step.timeoutMs, 0);
}

module.exports = {
  BACKOFF_INITIAL_MS, BACKOFF_MAX_MS, DeadlineExceededError, deadline, nextBackoff, runSteps, settleWithin, sleep, stepsBudget,
};
