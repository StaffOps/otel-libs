// The backend's MongoDB leg (specs/mongodb-instrumentation MG-D10): for an `ok` order,
// inside demo.order.process and after the PostgreSQL work, one updateOne with upsert and
// one findOne on the same _id (the PostgreSQL order id, ok-<seq mod 500>), through the
// mongodb driver and @staffops/otel-helper-mongo (which makes the CLIENT spans and, on a
// failure, its own ERROR record). Best effort: both calls share one bound of 1 s, also
// the driver's server-selection timeout; a failure or the bound is one WARN record here,
// the order still succeeds and demo.order.process stays Unset.
'use strict';

const { settleWithin } = require('./bounds');
const { errorTypeOf } = require('./failure');

/** The bound of both calls and the driver's serverSelectionTimeoutMS (MG-D10; chosen, not measured). */
const MONGO_BOUND_MS = 1_000;

/**
 * The MongoClient options of the demo backend (app.js): the bound is also the server selection
 * timeout, the connect timeout and the client-side operation timeout (CSOT `timeoutMS`), so an
 * abandoned call ends in the driver too.
 */
function mongoClientOptions(appName) {
  return { appName, serverSelectionTimeoutMS: MONGO_BOUND_MS, connectTimeoutMS: MONGO_BOUND_MS, timeoutMS: MONGO_BOUND_MS };
}

/**
 * The `error.type` the helper's CLIENT span gets (otel-helper-mongo `failureKeys`, for the two
 * single-document calls here): the server code as text — the error's positive integer `code`,
 * else its `errorResponse.code`, for a driver error (`name` starting with `Mongo`) — else the
 * D15 type of the error.
 */
function mongoErrorType(err) {
  const positive = (v) => (Number.isInteger(v) && v > 0 ? String(v) : undefined);
  if (typeof err?.name === 'string' && err.name.startsWith('Mongo')) {
    const code = positive(err.code) ?? positive(err.errorResponse?.code);
    if (code !== undefined) return code;
  }
  return errorTypeOf(err);
}

/**
 * @param {object} deps `{ collection() -> mongodb Collection, log, boundMs = MONGO_BOUND_MS, timers = globalThis }`
 * @returns `mirror(row, request)`: resolves true when both calls succeeded in time, else false; never rejects.
 */
function createMongoMirror(deps) {
  const { collection, log, boundMs = MONGO_BOUND_MS, timers = globalThis } = deps;

  async function mirror(row, request) {
    const outcome = await settleWithin(async () => {
      const orders = collection();
      await orders.updateOne(
        { _id: row.id },
        { $set: { customer: request.customer, amount: request.amount, scenario: request.scenario, updated_at: new Date() } },
        { upsert: true },
      );
      await orders.findOne({ _id: row.id });
    }, boundMs, { timers });
    if (!outcome.ok) {
      log.warn({ 'db.system.name': 'mongodb', 'order.id': row.id, 'error.type': mongoErrorType(outcome.error) }, 'order not mirrored to MongoDB');
    }
    return outcome.ok;
  }

  return { mirror };
}

module.exports = { MONGO_BOUND_MS, createMongoMirror, mongoClientOptions, mongoErrorType };
