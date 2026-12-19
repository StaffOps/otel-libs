'use strict';
// Fixtures of the unit tests (no broker): the helper set up with the package and a start-order span recorder;
// amqplib's own channel classes (the installed amqplib, its internal files by absolute path: its `exports` map
// hides them from bare specifiers) on a fake connection object, so publish, confirms, consume, get, settlement
// and channel closes run amqplib's real code without a socket; the metric points and the stdout records.
const path = require('node:path');
const { EventEmitter } = require('node:events');
const helper = require('@staffops/otel-helper');
const testing = require('@staffops/otel-helper/testing');

const SCOPE = 'StaffOps.OtelHelper.RabbitMQ';
const ROOT = path.dirname(require.resolve('amqplib'));

/** An amqplib internal module (`lib/<name>.js`) by absolute path. */
function lib(name) {
  return require(path.join(ROOT, 'lib', `${name}.js`));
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

/** Resets the helper, then sets it up with `instrumentation` and a recorder; returns the recorder (`.diagnostics`). */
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

/** Every metric of the package's scope from the installed MeterProvider: name -> { scope, unit, points }. */
async function metrics() {
  const collector = testing.getProviders()?.meterProvider?._sharedState?.metricCollectors?.[0];
  const { resourceMetrics } = await collector.collect();
  const out = {};
  for (const sm of resourceMetrics.scopeMetrics) {
    if (sm.scope.name !== SCOPE) continue;
    for (const m of sm.metrics) out[m.descriptor.name] = { scope: sm.scope, unit: m.descriptor.unit, descriptor: m.descriptor, points: m.dataPoints };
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

/** A connection object with what amqplib's channels call: every publish and method is kept. */
function fakeConnection() {
  const conn = new EventEmitter();
  conn.published = [];
  conn.methods = [];
  conn.freshChannel = () => 1;
  conn.releaseChannel = () => {};
  conn.sendMessage = (_ch, _method, fields, _propsMethod, properties, content) => {
    conn.published.push({ fields, properties, content });
    return true;
  };
  conn.sendMethod = (_ch, method, fields) => {
    conn.methods.push({ method, fields });
  };
  return conn;
}

/** A channel of amqplib's promise (`channel_model`) or callback (`callback_model`) API on `conn`. */
function channel(conn, { confirm = false, model = 'channel_model' } = {}) {
  const m = lib(model);
  const ch = new (confirm ? m.ConfirmChannel : m.Channel)(conn);
  ch.ch = 1;
  ch.on('error', () => {});
  return ch;
}

/** Answers the channel's outstanding RPC with a reply frame (`ch.acceptReply`, amqplib 2.x). */
function reply(ch, method, fields = {}, extra = {}) {
  ch.acceptReply({ id: lib('defs')[method], channel: 1, fields, ...extra });
}

/** A delivery as amqplib builds it. */
function delivery({ tag = 1, exchange = 'orders', routingKey = 'orders.created', consumerTag = 'ctag-1', headers = {}, messageId, correlationId, content = Buffer.from('payload') } = {}) {
  return {
    fields: { consumerTag, deliveryTag: tag, redelivered: false, exchange, routingKey },
    properties: { headers, ...(messageId === undefined ? {} : { messageId }), ...(correlationId === undefined ? {} : { correlationId }) },
    content,
  };
}

module.exports = { SCOPE, ROOT, captureRecords, channel, delivery, fakeConnection, lib, metrics, recorder, reply, start };
