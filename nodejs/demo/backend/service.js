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
 *   (`mirror`: the MongoDB leg of lib/mongo.js, MG-D10)
 */
function createBackend(deps) {
  const { pool, log, readSchema, pause = sleep, schemaAttempts = 30 } = deps;
  const db = {
    upsert: (id, customer, amount, scenario) => pool.query(UPSERT_SQL, [id, customer, amount, scenario]),
    insert: (id, customer, amount, scenario) => pool.query(INSERT_SQL, [id, customer, amount, scenario]),
    select: async (id) => (await pool.query(SELECT_SQL, [id])).rows[0],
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

module.exports = { createBackend, unary };
