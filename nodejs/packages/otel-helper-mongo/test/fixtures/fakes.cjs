'use strict';
// Driver-shaped fakes for the unit tests (no server): a client, a connection
// whose command() goes through the package's wrapper, operations, bulk objects
// and the driver's error shapes (mongodb 7.x lib/error.js, lib/bulk/common.js), and the helper set up
// with a start-order span recorder and the package enabled.
const helper = require('@staffops/otel-helper');
const testing = require('@staffops/otel-helper/testing');
const { wrapConnectionCommand } = require('../../dist/internal/events.js');

const SCOPE = 'StaffOps.OtelHelper.Mongo';

/** A MongoClient-like value: `options` (seed list or SRV host), `topology`, `monitorCommands` and an emitter. */
function fakeClient({ connected = false, monitor = false, hosts = [{ host: 'db.example.com', port: 27017 }], srvHost, on = true } = {}) {
  const listeners = { commandStarted: [], commandSucceeded: [], commandFailed: [] };
  const client = {
    options: { hosts, ...(srvHost === undefined ? {} : { srvHost }) },
    topology: connected ? {} : null,
    monitorCommands: monitor,
    listeners,
    emit(event, payload) {
      for (const fn of listeners[event]) fn(payload);
    },
  };
  if (on) client.on = function onEvent(event, fn) {
    listeners[event].push(fn);
    return this;
  };
  return client;
}

/** An operation of `commandName` on `db.collection`, run on `address`. */
function fakeOperation(commandName, { db = 'shop', collection = 'items', address = 'db1.example.com:27018', ...rest } = {}) {
  return { commandName, ns: { db, collection }, server: { description: { address } }, ...rest };
}

/** The driver's error classes take their names from getters (lib/error.js). */
class MongoServerError extends Error {
  constructor(message, code, extra = {}) {
    super(message);
    this.code = code;
    this.errorResponse = { errmsg: message, code, ...extra };
    Object.assign(this, extra);
  }

  get name() {
    return 'MongoServerError';
  }
}

class MongoNetworkError extends Error {
  get name() {
    return 'MongoNetworkError';
  }
}

class MongoBulkWriteError extends MongoServerError {
  constructor(error, writeErrors = [], err = undefined) {
    super(error instanceof Error ? error.message : error.message, error instanceof Error ? undefined : error.code);
    this.errorResponse = error;
    this.writeErrors = writeErrors;
    if (err !== undefined) this.err = err;
  }

  get name() {
    return 'MongoBulkWriteError';
  }
}

class MongoClientBulkWriteError extends MongoServerError {
  constructor(message) {
    super(message, undefined);
    this.writeErrors = new Map();
    this.writeConcernErrors = [];
  }

  get name() {
    return 'MongoClientBulkWriteError';
  }
}

/** A WriteError as the driver builds it (getters over `err`). */
function writeError(index, code, errmsg) {
  return { index, code, errmsg, op: { _id: 'document-value' } };
}

/** A command document as an operation builds it: `{ <name>: 'items', ...extra }`. */
function started(commandName, extra = {}) {
  return { [commandName]: 'items', ...extra };
}

/**
 * Sends `cmd` over a connection at `address` through the package's
 * `Connection.prototype.command` wrapper (owner ruling 2026-12-10): resolves
 * `reply`, or rejects `error`. `address` is the connection's own `address`,
 * the socket's remote IP and port in the driver (`streamIdentifier`): the
 * package never reports it (MG-D2, corrected 2026-12-11).
 */
function send(cmd, { address = '10.0.0.9:27018', reply = { ok: 1 }, error } = {}) {
  const command = wrapConnectionCommand(async () => {
    if (error !== undefined) throw error;
    return reply;
  });
  return command.call({ address }, { db: 'shop' }, cmd, {}, undefined);
}

/** The spans of the package, in start order (a SpanProcessor). */
function recorder() {
  const spans = [];
  return {
    spans,
    onStart(span) {
      if (span.instrumentationScope?.name === SCOPE) spans.push(span);
    },
    onEnd() {},
    forceFlush: async () => {},
    shutdown: async () => {},
  };
}

/** Resets the helper, then sets it up with the package (`instrumentation`) and a recorder; returns the recorder. */
function start(instrumentation, env = {}) {
  for (const k of Object.keys(process.env)) if (k.startsWith('OTEL_')) delete process.env[k];
  Object.assign(process.env, { OTEL_SERVICE_NAME: 'svc', OTEL_HELPER_METRICS_PORT: '0' }, env);
  testing.reset();
  const diagnostics = [];
  testing.setDiagnosticSink((line) => diagnostics.push(line));
  const rec = recorder();
  helper.setup({ instrumentations: [instrumentation], spanProcessors: [rec] });
  rec.diagnostics = diagnostics;
  return rec;
}

/** The duration points of the package's metric, from the installed MeterProvider. */
async function points() {
  const collector = testing.getProviders()?.meterProvider?._sharedState?.metricCollectors?.[0];
  const { resourceMetrics } = await collector.collect();
  const out = [];
  for (const sm of resourceMetrics.scopeMetrics) {
    if (sm.scope.name !== SCOPE) continue;
    for (const m of sm.metrics) if (m.descriptor.name === 'db.client.operation.duration') out.push(...m.dataPoints);
  }
  return out;
}

/** The helper's records written to stdout while `fn` runs (no logs exporter: the stdout fallback), and its error. */
async function captureRecords(fn) {
  const original = process.stdout.write;
  const records = [];
  process.stdout.write = function write(chunk, ...rest) {
    const text = String(chunk);
    if (!text.startsWith('{"time":')) return original.call(this, chunk, ...rest);
    for (const line of text.split('\n')) if (line !== '') records.push(JSON.parse(line));
    return true;
  };
  let error;
  try {
    await fn();
  } catch (err) {
    error = err;
  } finally {
    process.stdout.write = original;
  }
  return { records, error };
}

module.exports = {
  SCOPE, MongoBulkWriteError, MongoClientBulkWriteError, MongoNetworkError, MongoServerError,
  captureRecords, fakeClient, fakeOperation, points, recorder, send, start, started, writeError,
};
