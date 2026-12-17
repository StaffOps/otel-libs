// demo-node-backend logic (specs/demo-environment DE3c; DE-D4, DE-D8, DE-D9):
// the demo.v1.OrderService handlers over a PostgreSQL pool and the schema
// apply. Collaborators are injected so the logic is unit-tested with fakes
// (DE17 (b)); app.js wires the real pool, meter and gRPC server.
'use strict';

const { setTimeout: sleep } = require('node:timers/promises');

const { errorTypeOf } = require('../lib/failure');
const { CODE } = require('../lib/grpc-status');
const { INSERT_SQL, SELECT_SQL, UPSERT_SQL, toOrderMessage } = require('../lib/orders');
const { placeOrderInSpan } = require('../lib/place-order');

/** SQLSTATEs of a missing schema: undefined_table, undefined_function. */
const SCHEMA_MISSING = new Set(['42P01', '42883']);
/** The schema is applied again at most once per interval (chosen, not measured). */
const SCHEMA_REAPPLY_INTERVAL_MS = 5_000;

/** A unary handler from an async function: errors go through the callback, never thrown (HOW-TO §3). */
function unary(fn) {
  return (call, callback) => {
    fn(call.request)
      .then((out) => (out.error ? callback(out.error) : callback(null, out.reply)))
      .catch(() => callback({ code: CODE.INTERNAL, details: 'order failed' }));
  };
}

/**
 * @param {object} deps
 *   `{ withSpan, tracer, pool, run, log, processed, duration, readSchema, mirror?(row, request), pause = sleep, schemaAttempts = 30 }`
 *   (`mirror`: the MongoDB leg of lib/mongo.js, MG-D10; `now`: the clock of the schema reapply)
 */
function createBackend(deps) {
  const { pool, log, readSchema, pause = sleep, schemaAttempts = 30, now = Date.now } = deps;
  let lastReapply; // when the schema was last applied again (ms)
  let reapplying; // the reapply in flight, shared by concurrent orders
  let warned = false; // one WARN per series of missing-schema errors; a successful query ends the series

  /**
   * Applies the schema again (idempotent, the start-up statement), serialized and at most once
   * per SCHEMA_REAPPLY_INTERVAL_MS: within the interval the caller only retries.
   */
  function reapplySchema() {
    if (reapplying !== undefined) return reapplying;
    if (lastReapply !== undefined && now() - lastReapply < SCHEMA_REAPPLY_INTERVAL_MS) return Promise.resolve();
    lastReapply = now();
    reapplying = (async () => {
      try {
        await pool.query(readSchema());
        if (!warned) log.warn({ 'db.system.name': 'postgresql' }, 'postgres schema missing: applied again');
        warned = true;
      } catch (err) {
        log.warn({ 'db.system.name': 'postgresql', 'error.type': errorTypeOf(err) }, 'postgres schema missing: not applied');
      }
    })().finally(() => { reapplying = undefined; });
    return reapplying;
  }

  /**
   * One query of an order's work. A replaced demo-postgres (emptyDir) comes back without the
   * schema (MQ-D25 item 6): on 42P01 (undefined table) or 42883 (undefined function, the
   * trigger's) the schema is applied again and the query retried once.
   */
  async function query(sql, params) {
    let result;
    try {
      result = await pool.query(sql, params);
    } catch (err) {
      if (!SCHEMA_MISSING.has(err?.code)) throw err;
      await reapplySchema();
      result = await pool.query(sql, params);
    }
    warned = false;
    return result;
  }

  const db = {
    upsert: (id, customer, amount, scenario) => query(UPSERT_SQL, [id, customer, amount, scenario]),
    insert: (id, customer, amount, scenario) => query(INSERT_SQL, [id, customer, amount, scenario]),
    select: async (id) => (await query(SELECT_SQL, [id])).rows[0],
  };

  /** PlaceOrder in the owning span demo.order.process (lib/place-order.js, DE-D8, DE-D9). */
  function placeOrder(request) {
    const { withSpan, tracer, run, processed, duration, mirror } = deps;
    return placeOrderInSpan({ withSpan, tracer, db, run, log, processed, duration, mirror }, request);
  }

  async function getOrder(request) {
    const row = await db.select(request.order_id);
    return row === undefined
      ? { error: { code: CODE.NOT_FOUND, details: 'order not found' } }
      : { reply: toOrderMessage(row) };
  }

  /** Applies the schema (DEMO_SCHEMA_FILE) as one command without bind parameters (simple query protocol, DE-D4). */
  async function applySchema() {
    const schema = readSchema();
    for (let attempt = 1; ; attempt += 1) {
      try {
        await pool.query(schema);
        log.info({ attempt }, 'schema applied');
        return;
      } catch (err) {
        if (attempt >= schemaAttempts) throw err;
        log.warn({ attempt, 'error.type': errorTypeOf(err) }, 'schema not applied yet, retrying');
        await pause(2_000);
      }
    }
  }

  return {
    db, placeOrder, getOrder, applySchema,
    handlers: { PlaceOrder: unary(placeOrder), GetOrder: unary(getOrder) },
  };
}

module.exports = { SCHEMA_MISSING, SCHEMA_REAPPLY_INTERVAL_MS, createBackend, unary };
