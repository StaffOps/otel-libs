'use strict';

const assert = require('node:assert/strict');
const { test } = require('node:test');

const { placeOrderInSpan } = require('../lib/place-order');

/** placeOrderInSpan deps with an event log shared by the database and the MongoDB mirror. */
function deps(mirrorResult) {
  const events = [];
  let inside = false;
  const db = {
    rows: {},
    async upsert(id, customer, amount, scenario) { events.push('pg.upsert'); this.rows[id] = { id, customer, amount, scenario }; },
    async insert() { throw Object.assign(new Error('dup'), { code: '23505' }); },
    async select(id) { events.push('pg.select'); return this.rows[id]; },
  };
  return {
    events,
    mirrorCalls: [],
    withSpan: async (name, fn) => { inside = true; try { return await fn({}); } finally { inside = false; } },
    tracer: {},
    db,
    run: 'r1',
    log: { info: () => events.push('log.info') },
    processed: { add() {} },
    duration: { record() {} },
    mirror: async function mirror(row, request) {
      events.push('mongo.mirror');
      this.mirrorCalls.push({ row, request, inside });
      return mirrorResult;
    },
  };
}

test('MongoDB mirror: ok orders only, after the PostgreSQL work, inside demo.order.process', async () => {
  const d = deps(true);
  d.mirror = d.mirror.bind(d);
  const request = { order_id: 'ok-4', customer: 'c', amount: 11, scenario: 'ok' };
  const out = await placeOrderInSpan(d, request);
  assert.deepEqual(out, { reply: { order_id: 'ok-4', status: 'processed' } });
  assert.deepEqual(d.events, ['pg.upsert', 'pg.select', 'mongo.mirror', 'log.info']);
  assert.equal(d.mirrorCalls.length, 1);
  assert.deepEqual(d.mirrorCalls[0].row, { id: 'ok-4', customer: 'c', amount: 11, scenario: 'ok' });
  assert.equal(d.mirrorCalls[0].request, request);
  assert.equal(d.mirrorCalls[0].inside, true);
});

test('a mirror that reports failure (false) does not fail the order', async () => {
  const d = deps(false);
  d.mirror = d.mirror.bind(d);
  const out = await placeOrderInSpan(d, { order_id: 'ok-5', customer: 'c', amount: 11, scenario: 'ok' });
  assert.deepEqual(out, { reply: { order_id: 'ok-5', status: 'processed' } });
  assert.equal(d.mirrorCalls.length, 1);
});

test('no mirror for a non-ok scenario, even one the database stores (business_error under the limit), nor for failures', async () => {
  const d = deps(true);
  d.mirror = d.mirror.bind(d);
  const stored = await placeOrderInSpan(d, { order_id: 'ord-3', customer: 'c', amount: 11, scenario: 'business_error' });
  assert.deepEqual(stored, { reply: { order_id: 'ord-3', status: 'processed' } });
  await placeOrderInSpan(d, { order_id: 'ord-3', customer: 'c', amount: 5000, scenario: 'business_error' });
  await placeOrderInSpan(d, { order_id: 'ord-6', customer: 'c', amount: 20, scenario: 'db_error' });
  assert.equal(d.mirrorCalls.length, 0);
});
