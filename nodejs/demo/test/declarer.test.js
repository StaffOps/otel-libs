'use strict';

const assert = require('node:assert/strict');
const { test } = require('node:test');

const { createDeclarer } = require('../lib/declarer');

function recordingLog() {
  const logs = [];
  const level = (lvl) => (fields, msg) => logs.push({ lvl, fields, msg });
  return { logs, log: { info: level('info'), warn: level('warn') } };
}

/** A declare function that fails `failures` times, then succeeds. */
function flaky(failures, error = new TypeError('broker down')) {
  const fn = async () => {
    fn.calls += 1;
    if (fn.calls <= failures) throw error;
  };
  fn.calls = 0;
  return fn;
}

test('first ensure declares once, logs one INFO, latches readiness; later ensures do not declare', async () => {
  const { logs, log } = recordingLog();
  const declare = flaky(0);
  const d = createDeclarer({ system: 'kafka', declare, log, pause: async () => {} });
  assert.equal(d.ready(), false);
  assert.equal(d.declared(), false);
  assert.equal(await d.ensure(), true);
  assert.equal(await d.ensure(), true);
  assert.equal(declare.calls, 1);
  assert.equal(d.ready(), true);
  assert.equal(d.declared(), true);
  assert.deepEqual(logs, [{ lvl: 'info', fields: { 'messaging.system.name': 'kafka', attempt: 1 }, msg: 'messaging topology declared' }]);
});

test('concurrent ensures share one declaration', async () => {
  const { log } = recordingLog();
  let release;
  let calls = 0;
  const declare = () => { calls += 1; return new Promise((resolve) => { release = resolve; }); };
  const d = createDeclarer({ system: 'rabbitmq', declare, log, pause: async () => {} });
  const a = d.ensure();
  const b = d.ensure();
  assert.equal(a, b, 'the same promise');
  release();
  assert.deepEqual(await Promise.all([a, b]), [true, true]);
  assert.equal(calls, 1);
});

test('failures retry with backoff; WARN on the first attempt and every tenth only', async () => {
  const { logs, log } = recordingLog();
  const pauses = [];
  const declare = flaky(11);
  const d = createDeclarer({ system: 'kafka', declare, log, pause: async (ms) => { pauses.push(ms); } });
  assert.equal(await d.ensure(), true);
  assert.equal(declare.calls, 12);
  assert.deepEqual(pauses, [500, 1000, 2000, 4000, 8000, 10_000, 10_000, 10_000, 10_000, 10_000, 10_000]);
  const warns = logs.filter((l) => l.lvl === 'warn');
  assert.deepEqual(warns.map((w) => w.fields.attempt), [1, 10]);
  assert.deepEqual(warns[0].fields, { 'messaging.system.name': 'kafka', attempt: 1, 'error.type': 'TypeError' });
  assert.equal(warns[0].msg, 'messaging topology not declared, retrying');
  assert.deepEqual(logs.filter((l) => l.lvl === 'info').map((l) => l.fields.attempt), [12]);
});

test('initialMs sets the first pause', async () => {
  const { log } = recordingLog();
  const pauses = [];
  const d = createDeclarer({ system: 'kafka', declare: flaky(2), log, initialMs: 10, pause: async (ms) => { pauses.push(ms); } });
  await d.ensure();
  assert.deepEqual(pauses, [10, 20]);
});

test('invalidate: the next ensure declares again; readiness stays latched through a later outage, no second INFO', async () => {
  const { logs, log } = recordingLog();
  let failing = false;
  let calls = 0;
  let stop = false;
  const declare = async () => { calls += 1; if (failing) throw new Error('gone'); };
  const d = createDeclarer({
    system: 'kafka', declare, log, isStopping: () => stop, pause: async () => { if (calls >= 4) stop = true; },
  });
  await d.ensure();
  d.invalidate();
  assert.equal(d.declared(), false);
  assert.equal(d.ready(), true);
  failing = true;
  assert.equal(await d.ensure(), false, 'stopping during the outage ends the loop with false');
  assert.equal(d.ready(), true, 'latched');
  assert.equal(d.declared(), false);
  assert.equal(logs.filter((l) => l.lvl === 'info').length, 1);
  stop = false;
  failing = false;
  assert.equal(await d.ensure(), true);
  assert.equal(logs.filter((l) => l.lvl === 'info').length, 1, 'no second INFO after the latch');
});

test('stopping: ensure resolves false without declaring', async () => {
  const { log } = recordingLog();
  const declare = flaky(0);
  const d = createDeclarer({ system: 'kafka', declare, log, isStopping: () => true });
  assert.equal(await d.ensure(), false);
  assert.equal(declare.calls, 0);
  assert.equal(d.ready(), false);
});
