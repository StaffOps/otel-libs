'use strict';

const assert = require('node:assert/strict');
const { test } = require('node:test');

const {
  BACKOFF_INITIAL_MS, BACKOFF_MAX_MS, DeadlineExceededError, deadline, nextBackoff, runSteps, settleWithin, stepsBudget,
} = require('../lib/bounds');

/** Timers that fire only when the test says so. */
function fakeTimers() {
  const pending = new Map();
  let next = 0;
  return {
    pending,
    set: [],
    cleared: [],
    setTimeout(fn, ms) { next += 1; pending.set(next, fn); this.set.push(ms); return next; },
    clearTimeout(handle) { this.cleared.push(handle); pending.delete(handle); },
    fireAll() { for (const [h, fn] of [...pending]) { pending.delete(h); fn(); } },
  };
}

function recordingLog() {
  const logs = [];
  const level = (lvl) => (fields, msg) => logs.push({ lvl, fields, msg });
  return { logs, log: { info: level('info'), warn: level('warn') } };
}

test('backoff: 500 ms doubling, capped at 10 s', () => {
  assert.equal(BACKOFF_INITIAL_MS, 500);
  assert.equal(BACKOFF_MAX_MS, 10_000);
  const seq = [BACKOFF_INITIAL_MS];
  for (let i = 0; i < 7; i += 1) seq.push(nextBackoff(seq[seq.length - 1]));
  assert.deepEqual(seq, [500, 1000, 2000, 4000, 8000, 10_000, 10_000, 10_000]);
});

test('deadline: expired resolves timedOut when the timer fires; cancel clears that timer', async () => {
  const timers = fakeTimers();
  const d = deadline(42, timers);
  assert.deepEqual(timers.set, [42]);
  timers.fireAll();
  assert.deepEqual(await d.expired, { timedOut: true });
  const d2 = deadline(7, timers);
  d2.cancel();
  assert.deepEqual(timers.cleared, [2]);
  assert.equal(timers.pending.size, 0);
});

test('deadline: the default timers are the global ones', async () => {
  const d = deadline(1);
  assert.deepEqual(await d.expired, { timedOut: true });
  d.cancel();
});

test('settleWithin: a value, a rejection and a synchronous throw, own timer cancelled', async () => {
  const timers = fakeTimers();
  assert.deepEqual(await settleWithin(async () => 7, 1000, { timers }), { ok: true, value: 7 });
  assert.deepEqual(await settleWithin(() => 8, 1000, { timers }), { ok: true, value: 8 });
  const boom = new TypeError('boom');
  assert.deepEqual(await settleWithin(async () => { throw boom; }, 1000, { timers }), { ok: false, error: boom });
  const sync = new RangeError('sync');
  assert.deepEqual(await settleWithin(() => { throw sync; }, 1000, { timers }), { ok: false, error: sync });
  assert.equal(timers.set.length, 4);
  assert.equal(timers.cleared.length, 4, 'every own deadline is cancelled');
  assert.equal(timers.pending.size, 0);
});

test('settleWithin: the deadline wins over a call that never settles; never rejects', async () => {
  const started = Date.now();
  const outcome = await settleWithin(() => new Promise(() => {}), 10);
  assert.ok(Date.now() - started < 1000);
  assert.equal(outcome.ok, false);
  assert.ok(outcome.error instanceof DeadlineExceededError);
  assert.equal(outcome.error.name, 'TimeoutError', 'error.type of a bound is TimeoutError');
  assert.match(outcome.error.message, /10 ms/);
});

test('settleWithin: a shared deadline makes no timer of its own', async () => {
  const timers = fakeTimers();
  const outcome = await settleWithin(() => new Promise(() => {}), 30, { timers, expired: Promise.resolve({ timedOut: true }) });
  assert.ok(outcome.error instanceof DeadlineExceededError);
  assert.equal(outcome.error.name, 'TimeoutError');
  assert.deepEqual(timers.set, []);
  assert.deepEqual(timers.cleared, []);
});

test('runSteps: in order, each bounded; a failure or an overrun is one WARN and the next step runs', async () => {
  const { logs, log } = recordingLog();
  const ran = [];
  const steps = [
    { name: 'a', timeoutMs: 100, run: async () => { ran.push('a'); } },
    { name: 'b', timeoutMs: 100, run: async () => { ran.push('b'); throw new TypeError('closed'); } },
    { name: 'c', timeoutMs: 10, run: () => { ran.push('c'); return new Promise(() => {}); } },
    { name: 'd', timeoutMs: 100, run: () => { ran.push('d'); } },
  ];
  await runSteps(steps, { log });
  assert.deepEqual(ran, ['a', 'b', 'c', 'd']);
  assert.deepEqual(logs, [
    { lvl: 'warn', fields: { 'demo.shutdown.step': 'b', 'error.type': 'TypeError' }, msg: 'shutdown step failed' },
    { lvl: 'warn', fields: { 'demo.shutdown.step': 'c', 'error.type': 'TimeoutError' }, msg: 'shutdown step abandoned' },
  ]);
});

test('stepsBudget is the sum of the step timeouts', () => {
  assert.equal(stepsBudget([]), 0);
  assert.equal(stepsBudget([{ timeoutMs: 300 }, { timeoutMs: 400 }, { timeoutMs: 5 }]), 705);
});
