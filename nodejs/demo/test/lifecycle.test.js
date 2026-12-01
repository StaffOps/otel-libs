'use strict';

const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const { test } = require('node:test');

const { createStopper, onStopSignals, reportDrainError } = require('../lib/lifecycle');

test('stop drains once, then exits with the code; a second stop is ignored', async () => {
  const calls = [];
  const { stop, isStopping } = createStopper({
    drain: async () => { calls.push('drain'); },
    exit: (code) => calls.push(`exit ${code}`),
  });
  assert.equal(isStopping(), false);
  const done = stop(1);
  assert.equal(isStopping(), true);
  assert.equal(stop(0), undefined);
  await done;
  assert.deepEqual(calls, ['drain', 'exit 1']);
});

test('a failed drain is reported and the process still exits', async () => {
  const calls = [];
  const { stop } = createStopper({
    drain: () => { throw new TypeError('flush failed'); },
    exit: (code) => calls.push(`exit ${code}`),
    onError: (err) => calls.push(`error ${err.name}`),
  });
  await stop();
  assert.deepEqual(calls, ['error TypeError', 'exit 0']);
});

test('SIGTERM and SIGINT both call stop, each once (DE19 (d))', () => {
  const proc = new EventEmitter();
  const signals = [];
  onStopSignals(() => signals.push('stop'), proc);
  proc.emit('SIGINT');
  proc.emit('SIGINT');
  proc.emit('SIGTERM');
  proc.emit('SIGTERM');
  assert.deepEqual(signals, ['stop', 'stop']);
  assert.equal(proc.listenerCount('SIGINT'), 0);
});

test('SIGINT then SIGTERM stops the app once', async () => {
  const proc = new EventEmitter();
  const calls = [];
  const { stop } = createStopper({ drain: async () => calls.push('drain'), exit: () => calls.push('exit') });
  onStopSignals(stop, proc);
  proc.emit('SIGINT');
  proc.emit('SIGTERM');
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(calls, ['drain', 'exit']);
});

test('the default error report names the type only', (t) => {
  const written = [];
  t.mock.method(process.stderr, 'write', (chunk) => { written.push(String(chunk)); return true; });
  reportDrainError(Object.assign(new RangeError('secret detail'), {}));
  assert.deepEqual(written, ['telemetry shutdown incomplete: RangeError\n']);
});
