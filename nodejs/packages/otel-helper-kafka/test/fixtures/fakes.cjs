'use strict';
// kafkajs-shaped fakes for the unit tests (no broker): a module entry whose
// `Kafka` class keeps its configuration in a closure (as KJS/src/index.js) and
// builds producers (send / sendBatch / transaction) and consumers (run), and
// the helper set up with a start-order span recorder and the package enabled.
const helper = require('@staffops/otel-helper');
const testing = require('@staffops/otel-helper/testing');

const SCOPE = 'StaffOps.OtelHelper.Kafka';

/** A protocol error as kafkajs builds it (KJS/src/errors.js KafkaJSProtocolError), wrapped as its retrier does. */
class KafkaJSError extends Error {
  constructor(message, { cause } = {}) {
    super(message);
    this.name = 'KafkaJSError';
    this.cause = cause;
  }
}

class KafkaJSProtocolError extends KafkaJSError {
  constructor(type, code) {
    super(`protocol ${type}`);
    this.type = type;
    this.code = code;
    this.name = 'KafkaJSProtocolError';
  }
}

class KafkaJSNonRetriableError extends KafkaJSError {
  constructor(e) {
    super(e.message, { cause: e.cause || e });
    this.name = 'KafkaJSNonRetriableError';
  }
}

/**
 * A fake `kafkajs` entry. `behavior.send(request)` decides a send's outcome
 * (a value, a thrown error, a rejected promise); every request is kept in
 * `calls`. A consumer's `run(config)` keeps the config; `deliver(payload)`
 * calls its `eachMessage`.
 */
function fakeKafkajs(behavior = {}) {
  const calls = [];
  const runs = [];
  const result = (request) => [{ topicName: request.topic ?? request.topicMessages?.[0]?.topic, partition: 0, errorCode: 0, baseOffset: '7' }];
  const outcome = (request) => (behavior.send === undefined ? Promise.resolve(result(request)) : behavior.send(request));
  function producerOf() {
    const p = {
      send: (request) => {
        calls.push({ kind: 'send', request });
        return outcome(request);
      },
      sendBatch: (request) => {
        calls.push({ kind: 'sendBatch', request });
        return outcome(request);
      },
      transaction: async () => ({
        send: (request) => {
          calls.push({ kind: 'tx-send', request });
          return outcome(request);
        },
        sendBatch: (request) => {
          calls.push({ kind: 'tx-sendBatch', request });
          return outcome(request);
        },
      }),
      connect: async () => undefined,
    };
    return p;
  }
  function consumerOf() {
    return {
      run: async (config) => {
        runs.push(config);
      },
    };
  }
  class Kafka {
    constructor(config) {
      // The configuration stays in a closure, as kafkajs's CREATE_CLUSTER.
      const kept = { ...config };
      this.config = () => kept;
    }

    producer() {
      return producerOf();
    }

    consumer() {
      return consumerOf();
    }
  }
  return { Kafka, calls, runs, logLevel: { NOTHING: 0 } };
}

/** The spans of the package, in start order (a SpanProcessor). */
function recorder() {
  const spans = [];
  const ended = [];
  return {
    spans,
    ended,
    onStart(span) {
      if (span.instrumentationScope?.name === SCOPE) spans.push(span);
    },
    onEnd(span) {
      if (span.instrumentationScope?.name === SCOPE) ended.push(span);
    },
    forceFlush: async () => {},
    shutdown: async () => {},
  };
}

/** Resets the helper, then sets it up with the package and a recorder; returns the recorder (and the diagnostics). */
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

/** The package's metric points, by instrument name, from the installed MeterProvider. */
async function metrics() {
  const collector = testing.getProviders()?.meterProvider?._sharedState?.metricCollectors?.[0];
  const { resourceMetrics } = await collector.collect();
  const out = {};
  for (const sm of resourceMetrics.scopeMetrics) {
    if (sm.scope.name !== SCOPE) continue;
    for (const m of sm.metrics) out[m.descriptor.name] = { scope: sm.scope, descriptor: m.descriptor, points: m.dataPoints };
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

/** A consumed kafkajs message: Buffers, as kafkajs decodes them (a repeated header key is an array). */
function consumed({ headers = {}, key = null, value = Buffer.from('v'), offset = '5' } = {}) {
  return { key, value, offset, timestamp: '0', attributes: 0, headers, size: 0 };
}

module.exports = {
  SCOPE, KafkaJSError, KafkaJSNonRetriableError, KafkaJSProtocolError,
  captureRecords, consumed, fakeKafkajs, metrics, recorder, start,
};
