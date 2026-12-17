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

const { SCHEMA_REAPPLY_INTERVAL_MS } = require('../backend/service');

/** A pool whose schema can vanish: order statements fail 42P01 (or `missingCode`) until the schema runs. */
function vanishingPool({ missingCode = '42P01', schemaError } = {}) {
  const state = { schema: false, schemaRuns: 0, queries: [] };
  state.query = async (sql, params) => {
    state.queries.push(sql);
    if (sql === 'CREATE TABLE x ();') {
      state.schemaRuns += 1;
      if (schemaError) throw schemaError;
      state.schema = true;
      return { rows: [] };
    }
    if (!state.schema) throw Object.assign(new Error('relation "orders" does not exist'), { code: missingCode });
    return { rows: sql === SELECT_SQL ? [{ id: params[0], customer: 'c' }] : [] };
  };
  return state;
}

test('schema missing (42P01 / 42883): applied again once, one WARN, the order retried and answered', async () => {
  for (const code of ['42P01', '42883']) {
    const pool = vanishingPool({ missingCode: code });
    const h = harness(null, { pool });
    const out = await h.backend.placeOrder({ order_id: 'ok-1', customer: 'c', amount: 1, scenario: 'ok' });
    assert.deepEqual(out, { reply: { order_id: 'ok-1', status: 'processed' } }, code);
    assert.equal(pool.schemaRuns, 1);
    assert.deepEqual(h.logs.filter((l) => l.lvl === 'warn').map((l) => l.msg), ['postgres schema missing: applied again']);
  }
});

test('schema reapply: serialized for concurrent orders, at most once per interval, one WARN per series', async () => {
  let clock = 1_000;
  const pool = vanishingPool();
  const h = harness(null, { pool, now: () => clock });
  const order = (id) => h.backend.placeOrder({ order_id: id, customer: 'c', amount: 1, scenario: 'ok' });
  const outs = await Promise.all([order('ok-1'), order('ok-2'), order('ok-3')]);
  assert.ok(outs.every((o) => o.reply !== undefined));
  assert.equal(pool.schemaRuns, 1, 'one reapply for three concurrent orders');
  // The schema vanishes again within the interval: no reapply, the retry fails, the order fails.
  pool.schema = false;
  clock += 1_000;
  const failed = await order('ok-4');
  assert.ok(failed.error !== undefined);
  assert.equal(pool.schemaRuns, 1);
  // After the interval: applied again; a new series (a successful query ended the last one) warns again.
  clock += SCHEMA_REAPPLY_INTERVAL_MS;
  assert.ok((await order('ok-5')).reply !== undefined);
  assert.equal(pool.schemaRuns, 2);
  assert.equal(h.logs.filter((l) => l.msg === 'postgres schema missing: applied again').length, 2);
  assert.equal(SCHEMA_REAPPLY_INTERVAL_MS, 5_000);
});

test('schema reapply: a failed apply is a WARN and the order fails; other errors are not retried', async () => {
  const clock = 0;
  const pool = vanishingPool({ schemaError: Object.assign(new Error('down'), { name: 'DatabaseError' }) });
  const h = harness(null, { pool, now: () => clock });
  const out = await h.backend.placeOrder({ order_id: 'ok-1', customer: 'c', amount: 1, scenario: 'ok' });
  assert.ok(out.error !== undefined);
  assert.deepEqual(h.logs.filter((l) => l.lvl === 'warn').map((l) => [l.msg, l.fields['error.type']]), [['postgres schema missing: not applied', 'DatabaseError']]);
  const other = harness(async () => { throw Object.assign(new Error('x'), { code: '23505' }); });
  await assert.rejects(other.backend.db.upsert('ok-1', 'c', 1, 'ok'), /x/);
  assert.equal(other.queries.length, 1, 'no retry for another SQLSTATE');
});
