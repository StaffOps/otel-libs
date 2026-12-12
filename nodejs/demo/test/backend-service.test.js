'use strict';

const assert = require('node:assert/strict');
const { test } = require('node:test');

const { CODE } = require('../lib/grpc-status');
const { INSERT_SQL, SELECT_SQL, UPSERT_SQL } = require('../lib/orders');
const { createBackend, unary } = require('../backend/service');

function harness(query, overrides = {}) {
  const logs = [];
  const queries = [];
  const level = (lvl) => (fields, msg) => logs.push({ lvl, fields, msg });
  const deps = {
    withSpan: async (_name, fn) => fn({}),
    tracer: {},
    pool: { query: async (sql, params) => { queries.push({ sql, params }); return query(sql, params); } },
    run: 'r1',
    log: { info: level('info'), warn: level('warn') },
    processed: { add() {} },
    duration: { record() {} },
    readSchema: () => 'CREATE TABLE x ();',
    pause: async () => {},
    ...overrides,
  };
  return { logs, queries, backend: createBackend(deps) };
}

test('db: the three statements with positional parameters', async () => {
  const h = harness(async () => ({ rows: [{ id: 'ok-1' }] }));
  await h.backend.db.upsert('ok-1', 'c', 1, 'ok');
  await h.backend.db.insert('dup-r1', 'c', 1, 'db_error');
  assert.deepEqual(await h.backend.db.select('ok-1'), { id: 'ok-1' });
  assert.deepEqual(h.queries.map((q) => q.sql), [UPSERT_SQL, INSERT_SQL, SELECT_SQL]);
  assert.deepEqual(h.queries[0].params, ['ok-1', 'c', 1, 'ok']);
});

test('placeOrder runs in the owning span through the injected withSpan', async () => {
  const names = [];
  const rows = {};
  const h = harness(async (sql, params) => {
    if (sql === UPSERT_SQL) rows[params[0]] = { id: params[0], customer: params[1] };
    return { rows: sql === SELECT_SQL ? [rows[params[0]]] : [] };
  }, { withSpan: async (name, fn) => { names.push(name); return fn({}); } });
  const out = await h.backend.placeOrder({ order_id: 'ok-1', customer: 'c', amount: 1, scenario: 'ok' });
  assert.deepEqual(out, { reply: { order_id: 'ok-1', status: 'processed' } });
  assert.deepEqual(names, ['demo.order.process']);
});

test('getOrder: a row is the Order message; no row is NOT_FOUND', async () => {
  const h = harness(async (_sql, params) => ({ rows: params[0] === 'ok-1' ? [{ id: 'ok-1', customer: 'c', amount: '2', scenario: 'ok', updated_at: 't' }] : [] }));
  assert.deepEqual(await h.backend.getOrder({ order_id: 'ok-1' }), {
    reply: { order_id: 'ok-1', customer: 'c', amount: 2, scenario: 'ok', updated_at: 't' },
  });
  assert.deepEqual(await h.backend.getOrder({ order_id: 'nope' }), { error: { code: CODE.NOT_FOUND, details: 'order not found' } });
});

test('unary: reply, error and a rejection all go through the callback', async () => {
  const run = (fn) => new Promise((resolve) => unary(fn)({ request: { a: 1 } }, (err, reply) => resolve({ err, reply })));
  assert.deepEqual(await run(async (req) => ({ reply: req })), { err: null, reply: { a: 1 } });
  assert.deepEqual(await run(async () => ({ error: { code: 5, details: 'x' } })), { err: { code: 5, details: 'x' }, reply: undefined });
  assert.deepEqual(await run(async () => { throw new Error('secret'); }), { err: { code: CODE.INTERNAL, details: 'order failed' }, reply: undefined });
});

test('handlers wires PlaceOrder and GetOrder', async () => {
  const h = harness(async () => ({ rows: [] }));
  assert.deepEqual(Object.keys(h.backend.handlers).sort(), ['GetOrder', 'PlaceOrder']);
  const err = await new Promise((resolve) => h.backend.handlers.GetOrder({ request: { order_id: 'x' } }, (e) => resolve(e)));
  assert.equal(err.code, CODE.NOT_FOUND);
});

test('applySchema retries with one WARN per failed attempt, then gives up', async () => {
  let calls = 0;
  const h = harness(async () => {
    calls += 1;
    if (calls < 3) throw Object.assign(new Error('connection refused'), { name: 'ConnectionError' });
    return { rows: [] };
  });
  await h.backend.applySchema();
  assert.equal(calls, 3);
  assert.deepEqual(h.logs.map((l) => l.msg), ['schema not applied yet, retrying', 'schema not applied yet, retrying', 'schema applied']);
  assert.equal(h.logs[0].fields['error.type'], 'ConnectionError');
  assert.equal(h.queries[0].sql, 'CREATE TABLE x ();');

  const never = harness(async () => { throw new Error('down'); }, { schemaAttempts: 2 });
  await assert.rejects(never.backend.applySchema(), /down/);
  assert.equal(never.logs.length, 1);
});
