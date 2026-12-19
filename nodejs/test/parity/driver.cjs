'use strict';
// Parity fixture driver: runs ONE case of parity/cases.json in a fresh Node
// process (design D-JS12; format: parity/README.md).
//
//   node driver.cjs <case.json> <out.json>
//
// runner.test.cjs applies the case env and expands the {receiver…}
// placeholders before spawning it. OTel globals are set-once per process,
// so every case gets its own process. The snapshot is built only from
// helper-owned state: the frozen `Resolved` that `setup()` returns, the
// providers it installs (public OTel API), the helper's `metricsHandler()`
// and what the fake receiver recorded on the wire. Matching happens in the
// parent.
//
// Where the helper API a kind needs does not exist yet, the driver reports
// `adapter_pending` naming the task that adds it (a hard failure for any
// case that is not skipped, like an adapter error). `adapter_error` is a
// fixture/adapter bug: an unknown kind, scenario or `code` key.
//
// The driver exits with process.exit(): parity children must write their
// NODE_V8_COVERAGE data (merged by c8 into the core package's gate), and
// exporters stuck retrying a wrong port must not keep the process alive.

const fs = require('node:fs');
const path = require('node:path');
const cluster = require('node:cluster');

const SHUTDOWN_DEADLINE_MS = 15_000;
// Export cases may set timeouts above the SDK batch default (e.g. 60 000 ms)
// and must see that export finish (same budget as the Go and Python drivers).
const EXPORT_SHUTDOWN_DEADLINE_MS = 75_000;
const TRACE_ID = '0af7651916cd43dd8448eb211c80319c';
const SPAN_ID = 'b7ad6b7169203331';
const SAMPLED = 1;

// ── diagnostics capture ─────────────────────────────────────────────────
// The sink receives (line, {origin, level}) (design D-JS5).
// helper_log: records with origin `helper` (the helper's own diagnostics, any
// level), never the SDK `diag` messages its DiagLogger forwards.
// diagnostics: every record at warn level or above, whatever its origin, plus
// Node process warnings (emitWarning, e.g. DEP0123 from a dependency) — the
// Python driver's "every WARNING+ record and warnings.warn".
// The capture also writes each record to stderr, so `console` sees what an
// app would.
const captured = [];
const helperRecords = [];
const WARN_OR_ABOVE = new Set(['warn', 'error']);

/** Which snapshot fields a sink record lands in, from its metadata. */
function classify(meta) {
  return { diagnostics: WARN_OR_ABOVE.has(meta?.level), helperLog: meta?.origin === 'helper' };
}

function sinkRecord(line, meta) {
  const where = classify(meta);
  if (where.diagnostics) captured.push(line);
  if (where.helperLog) helperRecords.push(line);
  process.stderr.write(`${line}\n`);
}

process.on('warning', (w) => {
  captured.push(`${w.name}: ${w.code ? `[${w.code}] ` : ''}${w.message}`);
});

class Pending extends Error {}
class AdapterError extends Error {}

let testingApi;
function installSink() {
  // `/testing` exists since B1a; setDiagnosticSink is the hook D-JS5 names.
  testingApi = require('@staffops/otel-helper/testing');
  testingApi.setDiagnosticSink(sinkRecord);
}

function helper() {
  return require('@staffops/otel-helper');
}

/** Throws Pending unless every named export is a function. */
function need(mod, names, task, where = '@staffops/otel-helper') {
  const missing = names.filter((n) => typeof mod[n] !== 'function');
  if (missing.length) throw new Pending(`${where} has no ${missing.map((n) => `${n}()`).join(', ')} yet (task ${task})`);
}

// ── code options (fixture snake_case → helper camelCase, design API table) ──
const CODE_KEYS = {
  service_name: 'serviceName',
  environment: 'environment',
  otel_endpoint: 'otelEndpoint',
  traces_endpoint: 'tracesEndpoint',
  metrics_endpoint: 'metricsEndpoint',
  logs_endpoint: 'logsEndpoint',
  otlp_protocol: 'otlpProtocol',
  insecure: 'insecure',
  compression: 'compression',
  export_timeout_ms: 'exportTimeoutMs',
  metric_exporters: 'metricExporters',
  export_interval_ms: 'exportIntervalMs',
  sample_ratio: 'sampleRatio',
  debug: 'debug',
  resource_attributes: 'resourceAttributes',
  health_paths: 'healthPaths',
  disabled_signals: 'disabledSignals',
  prometheus_metrics_port: 'prometheusMetricsPort', // A29 fix round (obs L7)
  http_opt_in_metrics: 'httpOptInMetrics', // A30
  // scope-filter SFT3 (2026-12-10): passed to setup() as is. Updated 2026-12-10 (SFT6): the helper has the
  // option `disabledTracers` now, so the cases pass; before, it rejected the unknown key (xfail:SFT6).
  disabled_tracers: 'disabledTracers',
};

/** Maps a case's `code` object to setup() options; an unmapped key is an adapter error. */
function mapOptions(code) {
  const options = {};
  const unsupported = [];
  for (const key of Object.keys(code ?? {}).sort()) {
    const name = CODE_KEYS[key];
    // disabled_tracers must be a list of strings: a malformed value is an adapter error, never a helper
    // error that could satisfy an xfail.
    if (name === undefined || (key === 'disabled_tracers' && !(Array.isArray(code[key]) && code[key].every((x) => typeof x === 'string')))) unsupported.push(key);
    else options[name] = key === 'debug' ? Boolean(code[key]) : code[key];
  }
  if (unsupported.length) throw new AdapterError(`unsupported code key(s) ${unsupported.join(', ')}`);
  return options;
}

// `extra` carries driver-only options that are not fixture `code` keys
// (`spanProcessors`, design D-JS12).
function setupCase(c, snap, extra = {}) {
  const h = helper();
  need(h, ['setup', 'shutdown'], 'B3');
  const options = { ...mapOptions(c.code), ...extra };
  try {
    return h.setup(options);
  } catch (err) {
    snap.error = `${err?.name ?? 'Error'}: ${err?.message ?? String(err)}`;
    return undefined;
  }
}

/** Shuts the helper down under one deadline; stragglers are abandoned (process.exit follows). */
async function shutdown(deadlineMs = SHUTDOWN_DEADLINE_MS) {
  const h = helper();
  if (typeof h.shutdown !== 'function') return;
  let timer;
  const deadline = new Promise((resolve) => {
    timer = setTimeout(resolve, deadlineMs);
  });
  try {
    await Promise.race([Promise.resolve().then(() => h.shutdown(deadlineMs)).catch(() => undefined), deadline]);
  } finally {
    clearTimeout(timer);
  }
}

function api() {
  return require('@opentelemetry/api');
}

function attrsOf(obj) {
  const out = {};
  for (const [k, v] of Object.entries(obj ?? {})) out[k] = Array.isArray(v) ? v.join(',') : String(v);
  return out;
}

// The resource of the installed TracerProvider, from `/testing` getResource()
// (the 3.0 provider has no public getter; Python reads provider.resource). No
// probe span: it would reach the wire in export cases.
function resourceSnapshot() {
  need(testingApi, ['getResource'], 'B3', '@staffops/otel-helper/testing');
  const resource = testingApi.getResource();
  return resource === undefined ? undefined : attrsOf(resource.attributes);
}

function resolvedField(resolved, name, task) {
  if (resolved === null || typeof resolved !== 'object' || !(name in resolved)) {
    throw new Pending(`Resolved.${name} is not available yet (task ${task})`);
  }
  return resolved[name];
}

// ── kinds ───────────────────────────────────────────────────────────────

async function kindResolve(c) {
  const snap = {};
  const resolved = setupCase(c, snap);
  if (resolved !== undefined) {
    const resource = resourceSnapshot();
    if (resource !== undefined) snap.resource = resource;
    const expect = c.expect ?? {};
    // Read only the fields the case asserts: each lands with its own task.
    if ('metric_exporters' in expect) snap.metric_exporters = [...resolvedField(resolved, 'metricExporters', 'B4c')];
    if ('metric_export_interval_ms' in expect) {
      snap.metric_export_interval_ms = resolvedField(resolved, 'metricExportIntervalMs', 'B4c');
    }
    if ('log_level' in expect) {
      const level = String(resolvedField(resolved, 'logLevel', 'B3')).toUpperCase();
      snap.log_level = level === 'WARNING' ? 'WARN' : level;
    }
    if ('prometheus_metrics_port' in expect) snap.prometheus_metrics_port = resolvedField(resolved, 'prometheusMetricsPort', 'B7');
    if ('prometheus_metrics_host' in expect) snap.prometheus_metrics_host = resolvedField(resolved, 'prometheusMetricsHost', 'A29');
    if ('http_opt_in_metrics' in expect) snap.http_opt_in_metrics = resolvedField(resolved, 'httpOptInMetrics', 'A30');
  }
  await shutdown();
  return snap;
}

function admin(method) {
  const base = process.env.FAKEOTLP_ADMIN?.replace(/\/+$/, '');
  if (!base) throw new AdapterError('FAKEOTLP_ADMIN is not set (the runner sets it for export cases)');
  return fetch(`${base}/requests`, { method, signal: AbortSignal.timeout(5_000) }).then(async (res) => {
    if (!res.ok) throw new Error(`fake receiver ${method} /requests: HTTP ${res.status}`);
    return res.text();
  });
}

function signalOf(proto, p) {
  const lower = p.toLowerCase();
  const tokens = proto === 'grpc'
    ? [['.trace.', 'traces'], ['.metrics.', 'metrics'], ['.logs.', 'logs']]
    : [['trace', 'traces'], ['metric', 'metrics'], ['log', 'logs']];
  for (const [token, sig] of tokens) if (lower.includes(token)) return sig;
  return 'other';
}

/** grpc-timeout header ("<digits><H|M|S|m|u|n>") in milliseconds, else undefined. */
function grpcTimeoutMs(value) {
  const units = { H: 3.6e6, M: 6e4, S: 1e3, m: 1, u: 1e-3, n: 1e-6 };
  const m = /^(\d+)([HMSmun])$/.exec(value ?? '');
  return m ? Number(m[1]) * units[m[2]] : undefined;
}

function emitLog(name, body) {
  const logs = api().logs;
  if (logs === undefined || typeof logs.getLogger !== 'function') {
    throw new AdapterError('@opentelemetry/api has no logs API (it is part of api >= 1.10)');
  }
  logs.getLogger(name).emit({ severityNumber: 13, severityText: 'WARN', body });
}

async function kindExport(c) {
  // The admin calls use fetch before setup and after shutdown only: the helper
  // instruments undici, and the snapshot must not contain the driver's traffic.
  await admin('DELETE');
  const snap = {};
  const resolved = setupCase(c, snap);
  if (resolved !== undefined) {
    const { trace, metrics } = api();
    trace.getTracer('parity').startSpan('parity-span').end();
    metrics.getMeter('parity').createCounter('parity.requests').add(1);
    emitLog('parity', 'parity-log');
  }
  await shutdown(EXPORT_SHUTDOWN_DEADLINE_MS);
  // Only records sent to this case's receiver addresses count: other tests in
  // the same network namespace may export to localhost:4317 meanwhile.
  const dest = new Set((process.env.FAKEOTLP_DEST_IPS ?? '').split(',').filter(Boolean));
  const received = { traces: [], metrics: [], logs: [], other: [] };
  for (const rec of JSON.parse(await admin('GET'))) {
    if (!dest.has(rec.addr)) continue;
    const out = {
      proto: rec.proto,
      tls: rec.tls,
      port: Number(rec.port),
      path: rec.path,
      raw_path: rec.raw_path ?? '',
      encoding: rec.encoding ?? '',
      headers: rec.headers ?? {},
    };
    const ms = grpcTimeoutMs(rec.timeout);
    if (ms !== undefined) out.timeout_ms = ms;
    received[signalOf(rec.proto, rec.path)].push(out);
  }
  snap.received = received;
  return snap;
}

function remoteParent(sampled, debugTracestate = false) {
  const { trace, ROOT_CONTEXT, createTraceState } = api();
  return trace.setSpanContext(ROOT_CONTEXT, {
    traceId: TRACE_ID,
    spanId: SPAN_ID,
    traceFlags: sampled ? SAMPLED : 0,
    isRemote: true,
    traceState: debugTracestate ? createTraceState('debug=true') : undefined,
  });
}

async function kindSampler(c) {
  const snap = {};
  setupCase(c, snap);
  const { trace, propagation, ROOT_CONTEXT } = api();
  const tracer = trace.getTracer('parity');
  const scenario = c.input?.scenario;
  let span;
  switch (scenario) {
    case 'root':
      span = tracer.startSpan('target', {}, ROOT_CONTEXT);
      break;
    case 'remote_sampled':
      span = tracer.startSpan('target', {}, remoteParent(true));
      break;
    case 'remote_unsampled':
      span = tracer.startSpan('target', {}, remoteParent(false));
      break;
    case 'remote_sampled_debug_tracestate':
      span = tracer.startSpan('target', {}, remoteParent(true, true));
      break;
    case 'remote_sampled_debug_baggage': {
      const bag = propagation.createBaggage({ debug: { value: 'true' } });
      span = tracer.startSpan('target', {}, propagation.setBaggage(remoteParent(true), bag));
      break;
    }
    case 'local_child_of_root':
    case 'local_child_of_remote_unsampled': {
      const parentCtx = scenario === 'local_child_of_root' ? ROOT_CONTEXT : remoteParent(false);
      const parent = tracer.startSpan('parent', {}, parentCtx);
      span = tracer.startSpan('target', {}, trace.setSpan(parentCtx, parent));
      parent.end();
      break;
    }
    default:
      throw new AdapterError(`unknown scenario ${JSON.stringify(scenario)}`);
  }
  snap.sampled = (span.spanContext().traceFlags & SAMPLED) === SAMPLED;
  snap.attributes = attrsOf(span.attributes);
  span.end();
  await shutdown();
  return snap;
}

async function kindPropagation(c) {
  const snap = {};
  setupCase(c, snap);
  const { trace, context, propagation } = api();
  const carrier = {};
  // input.traceparent / input.tracestate: an inbound context, extracted with the
  // configured propagator before the span is started (A49).
  const inbound = {};
  for (const k of ['traceparent', 'tracestate']) if (typeof c.input?.[k] === 'string') inbound[k] = c.input[k];
  const parent = propagation.extract(context.active(), inbound);
  const ctx = propagation.setBaggage(parent, propagation.createBaggage({ parity: { value: '1' } }));
  context.with(ctx, () => {
    trace.getTracer('parity').startActiveSpan('parity-span', (span) => {
      propagation.inject(context.active(), carrier);
      span.end();
    });
  });
  snap.headers = Object.keys(carrier).map((k) => k.toLowerCase()).sort();
  for (const k of ['traceparent', 'tracestate']) if (k in carrier) snap[k] = carrier[k];
  await shutdown();
  return snap;
}

// In-memory span capture. The 3.0 SDK accepts span processors only at
// construction, so the driver passes one through the `spanProcessors` setup
// option (test/advanced, not a fixture `code` key; design D-JS7, D-JS12).
function spanRecorder() {
  const { InMemorySpanExporter, SimpleSpanProcessor } = require('@opentelemetry/sdk-trace');
  const exporter = new InMemorySpanExporter();
  // 3.0 processors take options (spike B1c F7).
  return { exporter, options: { spanProcessors: [new SimpleSpanProcessor({ exporter })] } };
}

// ── scope_filter (design SF-D8 of specs/scope-filter, task SFT3, 2026-12-10) ──
// Seams (parity/README.md): spans through the `spanProcessors` setup option (the http_server seam); the
// library meter through the installed SDK MeterProvider of `/testing` getProviders(): its first metric
// collector (`_sharedState.metricCollectors[0].collect()`, SDK 3.0 internals; the provider takes readers only
// at construction and the helper has no reader option).
const SF_REMOTE_TRACE_ID = '4bf92f3577b34da6a3ce929d0e0e4736'; // the logging kind's fixed ids
const SF_REMOTE_SPAN_ID = '00f067aa0ba902b7';
const INVALID_SPAN_ID = '0000000000000000';

async function scopeMetricNames(scope) {
  const collector = testingApi.getProviders?.()?.meterProvider?._sharedState?.metricCollectors?.[0];
  if (collector === undefined) throw new AdapterError('meter reader: the installed MeterProvider has no metric collector (SDK internals changed?)');
  const { resourceMetrics } = await collector.collect();
  return resourceMetrics.scopeMetrics.filter((sm) => sm.scope.name === scope)
    .flatMap((sm) => sm.metrics.map((m) => m.descriptor.name)).sort();
}

async function kindScopeFilter(c) {
  const snap = {};
  const input = c.input ?? {};
  const scope = input.scope || 'parity.lib';
  const { trace, context, propagation, metrics, ROOT_CONTEXT } = api();
  let libTracer = input.obtain === 'before_setup' ? trace.getTracer(scope) : undefined;
  const rec = spanRecorder();
  const resolved = setupCase(c, snap, rec.options);
  if (resolved === undefined) {
    await shutdown();
    return snap;
  }
  libTracer ??= trace.getTracer(scope);
  const app = trace.getTracer('parity.app');
  let parent;
  let base = ROOT_CONTEXT;
  const mode = input.parent ?? 'local';
  if (mode === 'local') {
    parent = app.startSpan('parity-parent', {}, ROOT_CONTEXT);
    base = trace.setSpan(ROOT_CONTEXT, parent);
  } else if (mode === 'remote') {
    base = trace.setSpanContext(ROOT_CONTEXT, { traceId: SF_REMOTE_TRACE_ID, spanId: SF_REMOTE_SPAN_ID, traceFlags: SAMPLED, isRemote: true });
  }
  // explicit_context: the parent context is passed while the active context is empty.
  const library = input.explicit_context
    ? context.with(ROOT_CONTEXT, () => libTracer.startSpan('parity-library', {}, base))
    : context.with(base, () => libTracer.startSpan('parity-library'));
  const carrier = {};
  context.with(trace.setSpan(base, library), () => {
    propagation.inject(context.active(), carrier);
    app.startSpan('parity-child').end();
  });
  library.end();
  parent?.end();
  if (input.library_meter) {
    metrics.getMeter(scope).createCounter('parity.lib.calls').add(1);
    snap.metric_names = await scopeMetricNames(scope);
  }
  const spans = rec.exporter.getFinishedSpans();
  snap.span_names = spans.map((s) => s.name).sort();
  const libId = spans.find((s) => s.name === 'parity-library')?.spanContext().spanId;
  const parentCtx = parent?.spanContext();
  const parentId = parentCtx !== undefined && trace.isSpanContextValid(parentCtx) ? parentCtx.spanId : undefined;
  const classify = (id) => {
    if (libId !== undefined && id === libId) return 'library';
    if (parentId !== undefined && id === parentId) return 'parent';
    if (id === SF_REMOTE_SPAN_ID) return 'remote';
    if (id === undefined || id === INVALID_SPAN_ID) return 'root';
    return 'other';
  };
  const child = spans.find((s) => s.name === 'parity-child');
  snap.child_parent = child === undefined ? 'not_recorded' : classify(child.parentSpanContext?.spanId);
  if (carrier.traceparent === undefined) {
    snap.injected_parent = 'root';
  } else {
    const parts = String(carrier.traceparent).split('-');
    if (parts.length !== 4) throw new AdapterError(`injected traceparent unreadable: ${carrier.traceparent}`);
    snap.injected_parent = classify(parts[2]);
  }
  await shutdown();
  return snap;
}

const SPAN_KIND_SERVER = 1;
const SPAN_KIND_CLIENT = 2;
const serverSpans = (exporter) => exporter.getFinishedSpans().filter((s) => s.kind === SPAN_KIND_SERVER).length;
/** A SERVER span exists and every SERVER span is in the inbound traceparent's trace (fixture field server_continues_inbound). */
function serverContinuesInbound(exporter, traceparent) {
  const parts = String(traceparent ?? '').split('-');
  if (parts.length !== 4) return false;
  const servers = exporter.getFinishedSpans().filter((s) => s.kind === SPAN_KIND_SERVER);
  return servers.length > 0 && servers.every((s) => s.spanContext().traceId === parts[1]);
}
const STATUS_NAMES = ['UNSET', 'OK', 'ERROR'];
/** Status code of the first SERVER span ("UNSET", "ERROR", "OK"), or "none" (fixture field server_span_status). */
function serverSpanStatus(exporter) {
  const span = exporter.getFinishedSpans().find((s) => s.kind === SPAN_KIND_SERVER);
  return span === undefined ? 'none' : (STATUS_NAMES[span.status.code] ?? String(span.status.code));
}

/** Name of the first SERVER span, or "none" (fixture field server_span_name; added 2026-11-05, A30). */
function serverSpanName(exporter) {
  const span = exporter.getFinishedSpans().find((s) => s.kind === SPAN_KIND_SERVER);
  return span === undefined ? 'none' : span.name;
}

/**
 * `error.type` of the first span of `kind` into `snap[field]`: "none" without such a span, the field left
 * out when the span has none (fixture fields server_span_error_type / client_span_error_type; D16, R12).
 */
function spanErrorType(snap, field, exporter, kind) {
  const span = exporter.getFinishedSpans().find((s) => s.kind === kind);
  if (span === undefined) snap[field] = 'none';
  else if (span.attributes['error.type'] !== undefined) snap[field] = errorTypeValue(span.attributes['error.type']);
}

/**
 * Attributes of the first span of `kind` into `snap[field]`, each with its own JSON type (a number stays a
 * number); left out without such a span (fixture fields server_span_attrs / client_span_attrs; SM1, 2026-12-07).
 * An undefined value becomes null: JSON would drop the key, the OTLP exporter sends it.
 */
function spanAttrs(snap, field, exporter, kind) {
  const span = exporter.getFinishedSpans().find((s) => s.kind === kind);
  if (span !== undefined) snap[field] = Object.fromEntries(Object.entries(span.attributes).map(([k, v]) => [k, v ?? null]));
}

/**
 * A string error.type as is; any other type is "<non-string:T>" (T: bool, int64, float64 or slice, the same
 * vocabulary in the four drivers), so a number 500 never matches "500".
 */
function errorTypeValue(value) {
  if (typeof value === 'string') return value;
  if (typeof value === 'boolean') return '<non-string:bool>';
  if (typeof value === 'number') return Number.isInteger(value) ? '<non-string:int64>' : '<non-string:float64>';
  return '<non-string:slice>';
}

/** Name of the first CLIENT span, or "none" (fixture field client_span_name; added 2026-11-08, A30). */
function clientSpanName(exporter) {
  const span = exporter.getFinishedSpans().find((s) => s.kind === SPAN_KIND_CLIENT);
  return span === undefined ? 'none' : span.name;
}

// Calls the helper's mounted handler with in-memory req/res objects: no server
// and no socket, so instrumentation never sees (or counts) the scrape. The mock
// implements the response surface design D-JS8 allows the handler to use.
function scrape() {
  const h = helper();
  need(h, ['metricsHandler'], 'B7');
  const handler = h.metricsHandler();
  return new Promise((resolve, reject) => {
    const chunks = [];
    const headers = {};
    let timer;
    // write/end accept (chunk[, encoding][, callback]) like http.ServerResponse.
    const push = (chunk, enc) => {
      if (chunk !== undefined && chunk !== null && typeof chunk !== 'function') {
        chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(String(chunk), typeof enc === 'string' ? enc : 'utf8'));
      }
    };
    const callbackOf = (...args) => args.find((a) => typeof a === 'function');
    const res = {
      statusCode: 200,
      headersSent: false,
      setHeader: (k, v) => {
        headers[k.toLowerCase()] = v;
      },
      getHeader: (k) => headers[k.toLowerCase()],
      removeHeader: (k) => {
        delete headers[k.toLowerCase()];
      },
      writeHead(status, maybeHeaders) {
        this.statusCode = status;
        if (maybeHeaders && typeof maybeHeaders === 'object') for (const [k, v] of Object.entries(maybeHeaders)) this.setHeader(k, v);
        this.headersSent = true;
        return this;
      },
      write(chunk, enc, cb) {
        push(chunk, enc);
        this.headersSent = true;
        const done = callbackOf(enc, cb);
        if (done) process.nextTick(done);
        return true;
      },
      end(chunk, enc, cb) {
        push(chunk, enc);
        this.headersSent = true;
        clearTimeout(timer);
        resolve({ status: this.statusCode, text: Buffer.concat(chunks).toString('utf8') });
        const done = callbackOf(chunk, enc, cb);
        if (done) process.nextTick(done);
        return this;
      },
      on: () => res,
      once: () => res,
    };
    const req = { method: 'GET', url: '/metrics', headers: { host: 'parity' }, on: () => req, once: () => req };
    timer = setTimeout(() => reject(new Error('metricsHandler did not end the response within 10 s')), 10_000);
    try {
      handler(req, res);
    } catch (err) {
      clearTimeout(timer);
      reject(err);
    }
  });
}

async function scrapeCount(nameRegex) {
  return countIn((await scrape()).text, nameRegex);
}

/** Sum of the sample values on the lines of `text` whose name matches `nameRegex`. */
function countIn(text, nameRegex) {
  let total = 0;
  for (const line of text.split('\n')) {
    if (line.startsWith('#') || !nameRegex.test(line)) continue;
    const value = Number(line.trim().split(/\s+/).pop());
    if (!Number.isNaN(value)) total += value;
  }
  return total;
}

// Raw HTTP/1.1 over node:net (not instrumented): an instrumented client would
// inject its own traceparent and turn every request into a remote-parent one.
function rawGet(port, target, headers) {
  const net = require('node:net');
  return new Promise((resolve, reject) => {
    const sock = net.connect(port, '127.0.0.1');
    const lines = [`GET ${target} HTTP/1.1`, 'Host: 127.0.0.1', 'Connection: close'];
    for (const [k, v] of Object.entries(headers)) lines.push(`${k}: ${v}`);
    let data = '';
    sock.setEncoding('utf8');
    sock.on('connect', () => sock.write(`${lines.join('\r\n')}\r\n\r\n`));
    sock.on('data', (d) => {
      data += d;
    });
    sock.on('end', () => resolve(data));
    sock.on('error', reject);
    sock.setTimeout(10_000, () => sock.destroy(new Error(`GET ${target} timed out`)));
  });
}

async function kindHttpServer(c) {
  const snap = {};
  need(helper(), ['metricsHandler'], 'B7');
  const { exporter, options } = spanRecorder();
  setupCase(c, snap, options);
  if ('error' in snap) return snap;
  // Required after setup on purpose: the instrumentations patch them on load.
  require('node:http');
  const express = require('express');
  const { trace } = api();
  const childSpan = c.input?.child_span === true;
  const responseStatus = c.input?.response_status; // D16, 2026-11-18; unset: the handler as before
  const app = express();
  app.use((_req, res) => {
    if (childSpan) trace.getTracer('parity').startSpan('handler-child').end();
    if (responseStatus === undefined) res.send('ok');
    else res.status(responseStatus).send('ok');
  });
  const server = await new Promise((resolve, reject) => {
    const srv = app.listen(0, '127.0.0.1', (err) => (err ? reject(err) : resolve(srv)));
  });
  const { port } = server.address();
  const headers = c.input?.traceparent ? { traceparent: c.input.traceparent } : {};
  const statuses = [];
  try {
    for (const target of c.input?.requests ?? []) {
      const reply = await rawGet(port, target, headers);
      statuses.push(Number(/^HTTP\/1\.[01] (\d{3})/.exec(reply)?.[1] ?? 0));
    }
  } finally {
    await new Promise((resolve) => server.close(resolve));
  }
  snap.response_statuses = statuses;
  snap.server_spans = serverSpans(exporter);
  snap.server_continues_inbound = serverContinuesInbound(exporter, c.input?.traceparent);
  spanErrorType(snap, 'server_span_error_type', exporter, SPAN_KIND_SERVER);
  spanAttrs(snap, 'server_span_attrs', exporter, SPAN_KIND_SERVER);
  need(testingApi, ['getResource'], 'B3', '@staffops/otel-helper/testing');
  const schemaUrl = testingApi.getResource()?.schemaUrl;
  if (schemaUrl) snap.resource_schema_url = schemaUrl; // left out when the resource has none (SM1)
  snap.handler_child_spans = exporter.getFinishedSpans().filter((s) => s.name === 'handler-child').length;
  const { text } = await scrape();
  snap.scrape = text;
  snap.requests_counted = countIn(text, /^http_server(_request)?_duration[a-z_]*_count[{ ]/);
  await shutdown();
  if (statuses.some((s) => s >= 500) && c.input?.allow_server_error !== true) {
    return { adapter_error: 'a request answered 5xx (an instrumentation or helper failure, not an expectation); set input.allow_server_error to accept it' };
  }
  return snap;
}

const identity = (b) => b;
const SERVING = Buffer.from([0x08, 0x01]); // HealthCheckResponse{status: SERVING}

function method(pathName, responseStream) {
  return {
    path: pathName,
    requestStream: false,
    responseStream,
    requestSerialize: identity,
    requestDeserialize: identity,
    responseSerialize: identity,
    responseDeserialize: identity,
  };
}

async function grpcCall(grpc, target) {
  const server = new grpc.Server();
  const unary = (_call, cb) => cb(null, SERVING);
  server.addService(
    { Check: method('/grpc.health.v1.Health/Check', false), Watch: method('/grpc.health.v1.Health/Watch', true) },
    {
      Check: unary,
      // One update, then the stream completes (as the Python driver's generator).
      Watch: (call) => {
        call.write(SERVING);
        call.end();
      },
    },
  );
  server.addService(
    {
      Ping: method('/parity.v1.Echo/Ping', false),
      NotFound: method('/parity.v1.Echo/NotFound', false),
      FailedPrecondition: method('/parity.v1.Echo/FailedPrecondition', false), // D16, 2026-11-18
      Internal: method('/parity.v1.Echo/Internal', false), // D16, 2026-11-18
    },
    {
      Ping: unary,
      NotFound: (_call, cb) => cb({ code: grpc.status.NOT_FOUND, message: 'not found' }),
      FailedPrecondition: (_call, cb) => cb({ code: grpc.status.FAILED_PRECONDITION, message: 'failed precondition' }),
      Internal: (_call, cb) => cb({ code: grpc.status.INTERNAL, message: 'internal' }),
    },
  );
  const port = await new Promise((resolve, reject) => {
    server.bindAsync('127.0.0.1:0', grpc.ServerCredentials.createInsecure(), (err, p) => (err ? reject(err) : resolve(p)));
  });
  const client = new grpc.Client(`127.0.0.1:${port}`, grpc.credentials.createInsecure());
  // A health call comes from an uninstrumented client (kubelet, grpc_health_probe): tracing is
  // suppressed for it, so no client span and no traceparent reach the server and only the
  // server-side health drop can pass the grpc.health_*_no_span cases (C11 fix round 2, measured:
  // with the instrumented client they passed on the unsampled parent alone). Other calls keep the
  // instrumented client, whose CLIENT span the snapshot reports.
  const { context } = api();
  const callContext = target.startsWith('/grpc.health.v1.Health/')
    ? require('@opentelemetry/core').suppressTracing(context.active())
    : context.active();
  try {
    if (target.endsWith('/Watch')) {
      await new Promise((resolve, reject) => {
        const call = context.with(callContext, () => client.makeServerStreamRequest(target, identity, identity, Buffer.alloc(0)));
        call.on('data', () => {});
        call.on('end', resolve);
        call.on('error', reject);
      });
    } else {
      await new Promise((resolve, reject) => {
        context.with(callContext, () =>
          client.makeUnaryRequest(target, identity, identity, Buffer.alloc(0), (err) => (err ? reject(err) : resolve())));
      });
    }
  } finally {
    client.close();
    await new Promise((resolve) => server.tryShutdown(() => resolve()));
  }
}

async function kindGrpcServer(c) {
  const snap = {};
  need(helper(), ['metricsHandler'], 'B7');
  const { exporter, options } = spanRecorder();
  setupCase(c, snap, options);
  if ('error' in snap) return snap;
  // Required after setup on purpose: the instrumentation patches it on load.
  const grpc = require('@grpc/grpc-js');
  try {
    await grpcCall(grpc, c.input?.method ?? '');
    snap.call_ok = true;
  } catch (err) {
    snap.call_ok = false;
    captured.push(`grpc call failed: ${err?.message ?? String(err)}`);
  }
  snap.server_spans = serverSpans(exporter);
  snap.server_span_status = serverSpanStatus(exporter);
  snap.server_span_name = serverSpanName(exporter);
  snap.client_span_name = clientSpanName(exporter);
  spanErrorType(snap, 'server_span_error_type', exporter, SPAN_KIND_SERVER);
  spanErrorType(snap, 'client_span_error_type', exporter, SPAN_KIND_CLIENT);
  spanAttrs(snap, 'server_span_attrs', exporter, SPAN_KIND_SERVER);
  spanAttrs(snap, 'client_span_attrs', exporter, SPAN_KIND_CLIENT);
  snap.rpcs_counted = await scrapeCount(/^rpc_server(_call)?_duration[a-z_]*_count[{ ]/);
  await shutdown();
  return snap;
}

async function kindLogging(c) {
  // `console` (stdout + stderr) is filled in by the parent from the process output.
  const snap = {};
  setupCase(c, snap);
  const h = helper();
  need(h, ['createLogger'], 'B8');
  // input.attributes: the record's attributes, in key order.
  const attributes = Object.fromEntries(Object.entries(c.input?.attributes ?? {}).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0)));
  if (c.input?.in_span) {
    // input.in_span: the record is written inside a span (contract A23 amendment 2026-11-11).
    // A valid, non-recording span context with fixed ids, whatever tracer is installed.
    const { trace, context } = api();
    const span = trace.wrapSpanContext({ traceId: '4bf92f3577b34da6a3ce929d0e0e4736', spanId: '00f067aa0ba902b7', traceFlags: 1 });
    context.with(trace.setSpan(context.active(), span), () => {
      h.createLogger({ name: 'parity' }).warn('parity-console-record', attributes);
    });
  } else {
    h.createLogger({ name: 'parity' }).warn('parity-console-record', attributes);
  }
  await shutdown();
  return snap;
}

async function kindMetricsScrape(c) {
  const snap = {};
  setupCase(c, snap);
  if ('error' in snap) return snap;
  need(helper(), ['metricsHandler'], 'B7');
  const meter = api().metrics.getMeter('parity');
  meter.createCounter('parity.requests').add(1);
  // A counter with a unit: the scrape name carries the unit word (design D-JS8).
  meter.createCounter('parity.payload', { unit: 'By' }).add(5);
  // Unit 1: a Gauge gets _ratio, an UpDownCounter does not (contract D1 row "Unit 1", A21).
  meter.createGauge('parity.utilization', { unit: '1' }).record(0.5);
  meter.createUpDownCounter('parity.inflight', { unit: '1' }).add(1);
  // B7/A21 fix round: colliding label names, suffix semantics, a mixed-case name.
  meter.createCounter('parity.collide').add(1, { 'a.b': 'x', a_b: 'y' });
  meter.createCounter('parity.collide_order').add(1, { a_b: 'x', 'a.b': 'y' });
  meter.createCounter('probe.bytes-sent', { unit: 'By' }).add(1);
  meter.createCounter('req.total.count').add(1);
  meter.createGauge('ratio.load', { unit: '1' }).record(1);
  meter.createCounter('Parity.Mixed').add(1);
  const { status, text } = await scrape();
  snap.scrape = text;
  snap.scrape_status = status;
  await shutdown();
  return snap;
}

function freePort() {
  const net = require('node:net');
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.once('error', reject);
    srv.listen(0, '127.0.0.1', () => {
      const { port } = srv.address();
      srv.close(() => resolve(port));
    });
  });
}

// Every address the resolver returns for `host`, in its order, without the AI_ADDRCONFIG hint
// net.connect uses (with it, a container without global IPv6 drops ::1 from "localhost").
function lookupAll(host) {
  return new Promise((resolve) => {
    require('node:dns').lookup(host, { all: true }, (err, addresses) => resolve(err ? [] : addresses.map((a) => a.address)));
  });
}

// A connected socket to the first address of `host` that accepts, or null.
async function connectAny(port, host) {
  const net = require('node:net');
  for (const address of await lookupAll(host)) {
    const sock = await new Promise((resolve) => {
      const s = net.connect({ port, host: address }, () => resolve(s));
      s.on('error', () => resolve(null));
    });
    if (sock) return sock;
  }
  return null;
}

// One raw HTTP/1.1 request over node:net (not instrumented); resolves to the status code.
async function rawStatus(port, method, target, host = '127.0.0.1') {
  const sock = await connectAny(port, host);
  if (!sock) throw new Error(`${method} ${target}: no address of ${host} accepts on port ${String(port)}`);
  return new Promise((resolve, reject) => {
    let data = '';
    sock.setEncoding('utf8');
    sock.write(`${method} ${target} HTTP/1.1\r\nHost: ${host}\r\nConnection: close\r\n\r\n`);
    sock.on('data', (d) => {
      data += d;
    });
    sock.on('end', () => resolve(Number(data.split(' ', 2)[1])));
    sock.on('error', reject);
    sock.setTimeout(10_000, () => sock.destroy(new Error(`${method} ${target} timed out`)));
  });
}

// The helper's own /metrics listener on a free port: the status of each "METHOD /path".
async function kindMetricsListener(c) {
  const snap = {};
  need(helper(), ['metricsHandler'], 'B7');
  const port = await freePort();
  process.env.OTEL_HELPER_METRICS_PORT = String(port);
  setupCase(c, snap);
  if ('error' in snap) return snap;
  // input.connect_host: '127.0.0.1' (default) or 'localhost' (every address the resolver returns).
  const host = c.input?.connect_host ?? '127.0.0.1';
  // setup() is synchronous, the bind is not: wait until the port accepts.
  let bound = false;
  for (let i = 0; i < 100 && !bound; i++) {
    const sock = await connectAny(port, host);
    if (sock) sock.destroy();
    const up = sock !== null;
    bound = up;
    if (!up) await new Promise((resolve) => setTimeout(resolve, 20));
  }
  if (!bound) {
    await shutdown();
    return { adapter_error: `listener never bound on port ${String(port)}` };
  }
  snap.listener_statuses = [];
  for (const request of c.input?.requests ?? []) {
    const [method, target] = request.split(' ', 2);
    snap.listener_statuses.push(await rawStatus(port, method, target, host));
  }
  await shutdown();
  return snap;
}

// Prefork model (design D-JS13): cluster.fork() twice; each worker sets up
// and reports its service.instance.id over IPC.
async function forkWorker(c) {
  const snap = {};
  try {
    installSink();
    setupCase(c, snap);
    snap.instance_id = resourceSnapshot()?.['service.instance.id'] ?? null;
    await shutdown();
  } catch (err) {
    if (err instanceof Pending) snap.adapter_pending = err.message;
    else if (err instanceof AdapterError) snap.adapter_error = err.message;
    else snap.crash = err?.stack ?? String(err);
  }
  snap.diag = captured;
  snap.helper = helperRecords;
  process.send(snap, () => process.exit(0));
}

async function kindFork(c) {
  need(helper(), ['setup', 'shutdown'], 'B3');
  mapOptions(c.code);
  cluster.setupPrimary({ exec: __filename, args: process.argv.slice(2), silent: false });
  const workers = [];
  for (let i = 0; i < 2; i++) {
    workers.push(
      new Promise((resolve, reject) => {
        const w = cluster.fork({ PARITY_FORK_WORKER: '1' });
        let msg;
        w.on('message', (m) => {
          msg = m;
        });
        w.on('exit', (code) => (msg ? resolve(msg) : reject(new Error(`cluster worker exited (code ${code}) without a report`))));
      }),
    );
  }
  const reports = await Promise.all(workers);
  const snap = {};
  const ids = [];
  for (const w of reports) {
    if (w.adapter_pending) throw new Pending(w.adapter_pending);
    if (w.adapter_error) throw new AdapterError(w.adapter_error);
    if (w.crash) throw new Error(`cluster worker crashed: ${w.crash}`);
    ids.push(w.instance_id ?? null);
    captured.push(...w.diag);
    helperRecords.push(...w.helper);
    if ('error' in w) snap.error = w.error;
  }
  snap.instance_ids = ids;
  snap.instance_ids_distinct = !ids.includes(null) && new Set(ids).size === ids.length;
  return snap;
}

// ── mongo_command (design MG-D8 of specs/mongodb-instrumentation; MT3 fixture, MT6 runner, 2026-12-10) ──
// Order and readers of parity/README.md ("mongo_command"). Seeding with a client closed before the package is
// enabled (the patches are on the driver's modules and prototypes, so a client built before them is patched too);
// spans through a start-order span processor passed to setup() (`spanProcessors`); records from the helper's stdout
// JSON channel (no logs exporter is configured, so a record takes that channel, its scope in the `logger` field, as
// the Go runner); the metric from the installed SDK MeterProvider's first metric collector (the scope_filter seam).
const MG_DB = 'parity_mongo';
const MG_COLL = 'items';
const MG_COLL2 = 'items2';
const MG_SCOPE = 'StaffOps.OtelHelper.Mongo';
const MG_SPAN_KINDS = ['INTERNAL', 'SERVER', 'CLIENT', 'PRODUCER', 'CONSUMER'];
const MG_STDOUT_RESERVED = new Set(['time', 'level', 'msg', 'logger', 'trace_id', 'span_id']);

/** The package's spans in start order (a SpanProcessor). `onFirst` runs at the next span start (the watch label). */
function mongoSpanRecorder() {
  const spans = [];
  let onFirst;
  return {
    spans,
    nextStart(fn) {
      onFirst = fn;
    },
    onStart(span) {
      if (span.instrumentationScope?.name !== MG_SCOPE) return;
      spans.push(span);
      const fn = onFirst;
      onFirst = undefined;
      fn?.(spans.length);
    },
    onEnd() {},
    forceFlush: async () => {},
    shutdown: async () => {},
  };
}

/**
 * The host of PARITY_MONGO_URI ("configured", parity/README.md): the URI names one host on the
 * default port (the cases assert that server.port is absent), lower case as the driver; a seed
 * list is an adapter error, not a mismatch (review L5, 2026-12-10).
 */
function mongoUriHost(uri) {
  const hosts = uri.split('://').slice(1).join('://').split('/')[0].split('?')[0];
  const host = hosts.slice(hosts.lastIndexOf('@') + 1);
  if (host.includes(',')) throw new AdapterError('PARITY_MONGO_URI must name one host (parity/README.md, mongo_command "Gate")');
  return (host.endsWith(':27017') ? host.slice(0, -':27017'.length) : host).toLowerCase();
}

async function mongoSeed(client, scenario, appName, failpoint) {
  const admin = client.db('admin');
  await admin.command({ configureFailPoint: 'failCommand', mode: 'off' });
  const db = client.db(MG_DB);
  await db.dropDatabase();
  const state = {};
  const counts = {
    find: 3, cleanup_commands: 3, operation_name_table: 3, find_one: 1, find_one_cancelled: 1,
    insert_many_ordered_duplicate: 1, insert_many_unordered_duplicate: 1, bulk_write_mixed_ordered_duplicate: 1,
    bulk_write_unordered_duplicate_update: 1, cursor_batches: 5, count_names: 2, client_bulk_write_errors: 1, change_stream_resume: 1,
  };
  let docs = Array.from({ length: counts[scenario] ?? 0 }, (_, i) => ({ _id: i + 1 }));
  if (scenario === 'bulk_names_and_size') docs = [{ _id: 1, n: 0 }, { _id: 2, n: 0 }];
  if (scenario === 'client_bulk_write_errors') await db.createCollection(MG_COLL2, { validator: { $jsonSchema: { required: ['x'] } } });
  if (scenario === 'change_stream_resume') {
    const reply = await db.command({ ping: 1 });
    if (reply.operationTime === undefined) throw new AdapterError('mongo seed: ping reply has no operationTime (not a replica set?)');
    state.opTime = reply.operationTime;
  }
  if (docs.length > 0) await db.collection(MG_COLL).insertMany(docs);
  if (failpoint) await admin.command({ configureFailPoint: 'failCommand', mode: failpoint.mode, data: { ...failpoint.data, appName } });
  return state;
}

async function mongoQuiet(call) {
  try {
    await call();
  } catch {
    // The call's own error is what the case measures.
  }
}

/** One call per label of the shared operation-name table (MG-D2), in the fixture's order. */
async function mongoOperationTable(client, recorder, labels) {
  const db = client.db(MG_DB);
  const coll = db.collection(MG_COLL);
  const label = async (name, call) => {
    const first = recorder.spans.length;
    await mongoQuiet(call);
    labels[name] = [first, recorder.spans.length];
  };
  const calls = [
    ['find', async () => {
      const cursor = coll.find({});
      await cursor.next();
      await cursor.close();
    }],
    ['findOne', () => coll.findOne({ _id: 1 })],
    ['insertOne', () => coll.insertOne({ _id: 10 })],
    ['insertMany', () => coll.insertMany([{ _id: 11 }, { _id: 12 }])],
    ['updateOne', () => coll.updateOne({ _id: 1 }, { $set: { n: 1 } })],
    ['updateMany', () => coll.updateMany({}, { $set: { n: 2 } })],
    ['replaceOne', () => coll.replaceOne({ _id: 1 }, { n: 3 })],
    ['deleteOne', () => coll.deleteOne({ _id: 10 })],
    ['deleteMany', () => coll.deleteMany({ _id: { $in: [11, 12] } })],
    ['findOneAndUpdate', () => coll.findOneAndUpdate({ _id: 1 }, { $set: { n: 4 } })],
    ['findOneAndReplace', () => coll.findOneAndReplace({ _id: 1 }, { n: 5 })],
    ['findOneAndDelete', () => coll.findOneAndDelete({ _id: 3 })],
    ['countDocuments', () => coll.countDocuments({})],
    ['estimatedDocumentCount', () => coll.estimatedDocumentCount()],
    ['distinct', () => coll.distinct('_id')],
    ['aggregate', () => coll.aggregate([]).toArray()],
    ['createIndex', () => coll.createIndex({ n: 1 })],
    ['listIndexes', () => coll.listIndexes().toArray()],
    ['dropIndex', () => coll.dropIndex('n_1')],
    ['listCollections', () => db.listCollections().toArray()],
    ['listDatabases', () => client.db('admin').admin().listDatabases()],
    ['createCollection', () => db.createCollection('c2')],
    ['createView', () => db.createCollection('v2', { viewOn: MG_COLL, pipeline: [] })],
    ['renameCollection', () => db.collection('c2').rename('c3')],
    ['dropCollection', () => db.dropCollection('c3')],
    ['bulkWriteOneType', () => coll.bulkWrite([{ insertOne: { document: { _id: 20 } } }, { insertOne: { document: { _id: 21 } } }])],
    ['bulkWriteMixed', () => coll.bulkWrite([{ insertOne: { document: { _id: 22 } } }, { updateOne: { filter: { _id: 22 }, update: { $set: { n: 1 } } } }])],
    ['runCommand', () => db.command({ ping: 1 })],
  ];
  for (const [name, call] of calls) await label(name, call);
  // watch: the driver's watch() sends nothing; the change stream's aggregate goes out at its first iteration, which
  // then sends a getMore at once (mongodb 7.x AbstractCursor.fetchBatch). The label covers the watch's aggregate:
  // from the watch() call to the start of the first span (parity/README.md, Node.js note of 2026-12-10).
  {
    const first = recorder.spans.length;
    let end;
    recorder.nextStart((count) => {
      end = count;
    });
    const stream = coll.watch([], { maxAwaitTimeMS: 1 });
    await mongoQuiet(() => stream.tryNext());
    await mongoQuiet(() => stream.close());
    recorder.nextStart(undefined);
    labels.watch = [first, end ?? recorder.spans.length];
  }
  for (const [i, outcome] of ['commitTransaction', 'abortTransaction'].entries()) {
    const session = client.startSession();
    try {
      session.startTransaction();
      await coll.insertOne({ _id: 30 + i }, { session });
      await label(outcome, () => (outcome === 'commitTransaction' ? session.commitTransaction() : session.abortTransaction()));
    } finally {
      await session.endSession();
    }
  }
}

/** Whether the installed driver honours `timeoutMS` (CSOT): mongodb 7.0 to 7.7; a no-op from 7.8. */
function mongoCsot() {
  const [major, minor] = require('mongodb/package.json').version.split('.').map(Number);
  return major < 7 || (major === 7 && minor < 8);
}

/** The case's client options: appName, retryReads and, without CSOT, `socketTimeoutMS` for client_timeout_ms. */
function mongoClientOptions(input, appName) {
  const options = { appName, retryReads: input.retry_reads ?? true };
  if (input.client_timeout_ms !== undefined && !mongoCsot()) options.socketTimeoutMS = input.client_timeout_ms;
  return options;
}

/** Waits (at most `ms`) until every recorded span has ended: a cancelled call's command can outlive the caller. */
async function mongoSpansEnded(recorder, ms) {
  const deadline = Date.now() + ms;
  while (recorder.spans.some((s) => !s.ended) && Date.now() < deadline) await new Promise((r) => setTimeout(r, 50));
}

/** Runs the scenario's calls (step 3). Returns an adapter problem, or ''. */
async function mongoScenario(scenario, input, client, recorder, labels, state) {
  const coll = client.db(MG_DB).collection(MG_COLL);
  switch (scenario) {
    case 'find': {
      const cursor = coll.find({}).sort({ _id: 1 }).batchSize(2);
      await cursor.next();
      await cursor.next();
      await cursor.close();
      break;
    }
    case 'find_one':
      // client_timeout_ms: `timeoutMS` (CSOT) up to mongodb 7.7; from 7.8 `timeoutMS` has no effect (the driver's
      // mongodb.d.ts: "@deprecated `timeoutMS` has no effect"), so the client's `socketTimeoutMS` is the call's
      // client-side timeout there (mongoClientOptions). Never a cancellation token.
      await mongoQuiet(() => coll.findOne({ _id: 1 }, input.client_timeout_ms === undefined || !mongoCsot() ? {} : { timeoutMS: input.client_timeout_ms }));
      break;
    case 'find_one_cancelled': {
      const controller = new AbortController();
      const call = mongoQuiet(() => coll.findOne({ _id: 1 }, { signal: controller.signal }));
      const timer = setTimeout(() => controller.abort(), 200);
      await call;
      clearTimeout(timer);
      await mongoSpansEnded(recorder, 5000);
      break;
    }
    case 'cursor_batches':
      await coll.find({}).sort({ _id: 1 }).batchSize(2).toArray();
      break;
    case 'insert_many_ordered_duplicate':
      await mongoQuiet(() => coll.insertMany([{ _id: 2 }, { _id: 1 }, { _id: 3 }]));
      break;
    case 'insert_many_unordered_duplicate':
      await mongoQuiet(() => coll.insertMany([{ _id: 1 }, { _id: 2 }, { _id: 2 }], { ordered: false }));
      break;
    case 'bulk_write_mixed_ordered_duplicate':
      await mongoQuiet(() => coll.bulkWrite([{ insertOne: { document: { _id: 2 } } }, { updateOne: { filter: { _id: 2 }, update: { $set: { n: 1 } } } }, { insertOne: { document: { _id: 1 } } }]));
      break;
    case 'bulk_write_unordered_duplicate_update':
      await mongoQuiet(() => coll.bulkWrite([{ insertOne: { document: { _id: 1 } } }, { updateOne: { filter: { _id: 1 }, update: { $set: { n: 1 } } } }], { ordered: false }));
      break;
    case 'insert_many_two_batches':
      await coll.insertMany(Array.from({ length: 100001 }, (_, i) => ({ _id: i })));
      break;
    case 'bulk_names_and_size': {
      const update = (id) => ({ updateOne: { filter: { _id: id }, update: { $set: { n: 2 } } } });
      const replace = (id) => ({ replaceOne: { filter: { _id: id }, replacement: { n: 1 } } });
      for (const models of [
        [{ insertOne: { document: { _id: 10 } } }, { insertOne: { document: { _id: 11 } } }],
        [update(1), update(2)],
        [replace(1), replace(2)],
        [update(1), { updateMany: { filter: {}, update: { $set: { n: 2 } } } }],
        [update(1), replace(2)],
        [{ insertOne: { document: { _id: 12 } } }],
      ]) await coll.bulkWrite(models);
      await coll.insertMany([{ _id: 13 }, { _id: 14 }]);
      break;
    }
    case 'client_bulk_write':
      await client.bulkWrite([
        { name: 'insertOne', namespace: `${MG_DB}.${MG_COLL}`, document: { _id: 1 } },
        { name: 'insertOne', namespace: `${MG_DB}.${MG_COLL2}`, document: { _id: 1 } },
      ]);
      break;
    case 'client_bulk_write_errors':
      await mongoQuiet(() => client.bulkWrite([
        { name: 'insertOne', namespace: `${MG_DB}.${MG_COLL2}`, document: { _id: 5 } },
        { name: 'insertOne', namespace: `${MG_DB}.${MG_COLL}`, document: { _id: 1 } },
      ], { ordered: false }));
      break;
    case 'change_stream_resume': {
      // Batch size 0 (empty first batch): the driver drops a `batchSize` of 0 from the aggregate
      // (`if (options.batchSize && …)`, mongodb 7.x src/operations/aggregate.ts:133), so it goes in the
      // aggregate's `cursor` option, which the driver sends as is (`command.cursor = options.cursor || {}`, :132)
      // and keeps for the resume aggregate (ChangeStreamCursor.resumeOptions copies the options).
      const stream = coll.watch([], { cursor: { batchSize: 0 }, startAtOperationTime: state.opTime });
      const deadline = Date.now() + 30_000;
      let change = null;
      try {
        while (change === null && Date.now() < deadline) change = await stream.tryNext();
      } finally {
        await stream.close();
      }
      if (change === null) return 'change stream: no event within 30 s';
      break;
    }
    case 'count_names':
      await coll.countDocuments({});
      await coll.estimatedDocumentCount();
      break;
    case 'cleanup_commands': {
      const cursor = coll.find({}).batchSize(1);
      await cursor.next();
      await cursor.close();
      const session = client.startSession();
      await coll.findOne({ _id: 1 }, { session });
      await session.endSession();
      await client.close();
      break;
    }
    case 'sensitive_command':
      await mongoQuiet(() => client.db(MG_DB).command({ createUser: 'parity_user', pwd: 'parity-test-only', roles: [] }));
      break;
    case 'operation_name_table':
      await mongoOperationTable(client, recorder, labels);
      break;
    default:
      return `unknown scenario ${JSON.stringify(scenario)}`;
  }
  return '';
}

function mongoSnapshot(recorder, parent, address, lines, metricData, labels, scenario) {
  const spans = recorder.spans;
  const index = new Map(spans.map((s, i) => [s.spanContext().spanId, i]));
  const parentId = parent?.spanContext().spanId;
  const ref = (spanId, named) => {
    if (!spanId || spanId === INVALID_SPAN_ID) return named;
    if (parentId !== undefined && spanId === parentId) return 'app';
    return index.has(spanId) ? `span:${index.get(spanId)}` : 'other';
  };
  const cursors = new Map();
  const cursorRef = (value) => {
    if (typeof value !== 'number' || !Number.isInteger(value)) return `<non-int:${typeof value}>`;
    if (value === 0) return 'cursor:0';
    if (!cursors.has(value)) cursors.set(value, cursors.size + 1);
    return `cursor:${cursors.get(value)}`;
  };
  const attrMap = (attributes) => {
    const out = {};
    for (const [k, v] of Object.entries(attributes ?? {})) out[k] = k === 'db.mongodb.cursor_id' ? cursorRef(v) : v;
    return out;
  };
  const serverField = (attrs) => (attrs['server.address'] === undefined ? 'absent' : attrs['server.address'] === address ? 'configured' : 'other');
  const consistent = (attrs) => {
    const code = attrs['db.response.status_code'];
    return code === undefined || (typeof code === 'string' && /^[0-9]+$/.test(code) && attrs['error.type'] === code);
  };
  const seconds = ([s, ns]) => s + ns / 1e9;
  const snap = { span_names: spans.map((s) => s.name), spans: {} };
  spans.forEach((s, i) => {
    const attrs = attrMap(s.attributes);
    snap.spans[String(i)] = {
      name: s.name,
      kind: MG_SPAN_KINDS[s.kind] ?? String(s.kind),
      scope: s.instrumentationScope.name,
      status: STATUS_NAMES[s.status.code] ?? String(s.status.code),
      status_description: s.status.message ?? '',
      server_address: serverField(attrs),
      status_code_consistent: consistent(attrs),
      attributes: attrs,
      event_names: s.events.map((e) => e.name),
      events: Object.fromEntries(s.events.map((e, j) => [String(j), { name: e.name, attributes: attrMap(e.attributes) }])),
      links: s.links.map((l) => ref(l.context.spanId, 'other')),
      parent: ref(s.parentSpanContext?.spanId, 'root'),
      duration_s: seconds(s.endTime ?? s.startTime) - seconds(s.startTime),
    };
  });
  if (parent !== undefined) snap.app_span_attribute_keys = Object.keys(parent.attributes ?? {}).sort();
  const records = {};
  let n = 0;
  for (const line of lines) {
    if (line.logger !== MG_SCOPE) continue;
    const attributes = {};
    for (const [k, v] of Object.entries(line)) if (!MG_STDOUT_RESERVED.has(k)) attributes[k] = v;
    records[String(n)] = { scope: line.logger, severity: String(line.level ?? '').toUpperCase(), body: line.msg, attributes: attrMap(attributes), context: ref(line.span_id, 'none') };
    n += 1;
  }
  snap.records = records;
  snap.record_count = n;
  let metric = { count: 0 };
  for (const sm of metricData?.scopeMetrics ?? []) {
    if (sm.scope.name !== MG_SCOPE) continue;
    for (const m of sm.metrics) {
      if (m.descriptor.name !== 'db.client.operation.duration') continue;
      const series = m.dataPoints.map((p) => {
        const attrs = attrMap(p.attributes);
        const key = Object.entries(attrs).map(([k, v]) => `${k}=${v}`).sort().join('\x00');
        const exemplar = p.exemplars?.[0]?.spanId ? ref(p.exemplars[0].spanId, 'none') : 'none';
        return [key, { attributes: attrs, count: p.value.count, server_address: serverField(attrs), exemplar }];
      }).sort((a, b) => (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0));
      metric = {
        scope: sm.scope.name,
        unit: m.descriptor.unit,
        count: series.reduce((sum, [, v]) => sum + v.count, 0),
        series: Object.fromEntries(series.map(([, v], i) => [String(i), v])),
      };
    }
  }
  snap.metric = metric;
  if (scenario === 'operation_name_table') {
    const table = {};
    for (const [name, [first, end]] of Object.entries(labels)) {
      const names = spans.slice(first, end).map((s) => s.attributes['db.operation.name']).filter((v) => v !== undefined).map(String);
      table[name] = names.length > 0 ? names.join(',') : '<none>';
    }
    snap.operation_names = table;
  }
  return snap;
}

async function kindMongoCommand(c) {
  const snap = {};
  const input = c.input ?? {};
  const scenario = input.scenario;
  const uri = process.env.PARITY_MONGO_URI;
  const appName = `parity-${c.id}`.slice(0, 128);
  let mongodb;
  let mongo;
  try {
    mongodb = require('mongodb');
    mongo = require('@staffops/otel-helper-mongo');
  } catch (err) {
    return { error: `mongo_command: ${err?.name ?? 'Error'}: ${err?.message ?? String(err)}` };
  }
  // (1) seed with a client closed before the package is enabled.
  let state;
  const seeding = new mongodb.MongoClient(uri);
  try {
    state = await mongoSeed(seeding, scenario, appName, input.failpoint);
  } catch (err) {
    if (err instanceof AdapterError) throw err;
    throw new AdapterError(`mongo seed: ${err?.name ?? 'Error'}: ${err?.message ?? String(err)}`);
  } finally {
    await seeding.close();
  }
  // (2) the helper with the case's environment, the package, the client. Records: the stdout channel, captured.
  const recorder = mongoSpanRecorder();
  const chunks = [];
  const write = process.stdout.write.bind(process.stdout);
  process.stdout.write = (chunk, ...rest) => {
    chunks.push(String(chunk));
    return write(chunk, ...rest);
  };
  let client;
  let parent;
  const labels = {};
  try {
    const resolved = setupCase(c, snap, { spanProcessors: [recorder], instrumentations: [mongo.mongoInstrumentation({ metricTarget: input.metric_target ?? true })] });
    if (resolved === undefined) return snap;
    const collector = testingApi.getProviders?.()?.meterProvider?._sharedState?.metricCollectors?.[0];
    if (collector === undefined) throw new AdapterError('meter reader: the installed MeterProvider has no metric collector (SDK internals changed?)');
    client = new mongodb.MongoClient(uri, mongoClientOptions(input, appName));
    // (3) the scenario under parity-parent.
    const { trace, context, ROOT_CONTEXT } = api();
    let base = ROOT_CONTEXT;
    if ((input.parent ?? 'app') !== 'none') {
      parent = trace.getTracer('parity.app').startSpan('parity-parent', {}, ROOT_CONTEXT);
      base = trace.setSpan(ROOT_CONTEXT, parent);
    }
    let problem;
    try {
      problem = await context.with(base, () => mongoScenario(scenario, input, client, recorder, labels, state));
    } catch (err) {
      problem = `scenario ${scenario}: ${err?.name ?? 'Error'}: ${err?.message ?? String(err)}`;
    } finally {
      parent?.end();
    }
    if (problem) throw new AdapterError(problem);
    // (4) the snapshot, then the clean-up.
    const { resourceMetrics } = await collector.collect();
    const lines = chunks.join('').split('\n').filter((l) => l.startsWith('{"time":')).map((l) => {
      try {
        return JSON.parse(l);
      } catch {
        return {};
      }
    });
    Object.assign(snap, mongoSnapshot(recorder, parent, mongoUriHost(uri), lines, resourceMetrics, labels, scenario));
  } finally {
    process.stdout.write = write;
    await mongoQuiet(() => client?.close());
    await shutdown();
    const cleanup = new mongodb.MongoClient(uri);
    await mongoQuiet(async () => {
      await cleanup.db('admin').command({ configureFailPoint: 'failCommand', mode: 'off' });
      await cleanup.db(MG_DB).dropDatabase();
    });
    await mongoQuiet(() => cleanup.close());
  }
  return snap;
}

// ── kafka_message (design MQ-D21 of specs/messaging-instrumentation; MX4 fixture, MX9 runner, 2026-12-12) ──
// Order and readers of parity/README.md ("Messaging cases"). The package's factory is created before kafkajs is
// required, so setup() patches the cached entry; the broker objects are created first with an admin client
// (admin calls are never instrumented). Sends go through a producer of the patched class (a raw send, for
// duplicate_traceparent, runs in a context that suppresses tracing). The process step consumes with a group
// consumer of parity-group (no commits, from the start of the topic) through `eachBatch`, which has no automatic
// span, and hands only the message at the sent partition and offset to withProcessSpan() with the consumer
// (Go hands it to Process the same way). Spans through a start-order span processor passed to setup(); records
// from the helper's stdout JSON channel (no logs exporter), selected by messaging.system.name; metrics from the
// installed SDK MeterProvider's first metric collector; no exemplars in Node.js ("none").
const KF_TOPIC = 'parity.messages';
const KF_SMALL = 'parity.small';
const KF_GROUP = 'parity-group';
const KF_CLIENT_ID = 'parity-client';
const KF_SCOPE = 'StaffOps.OtelHelper.Kafka';
const KF_STORED_TP = '00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01';
const KF_STORED_SPAN = 'b7ad6b7169203331';
const KF_DECOY_TP = '00-11111111111111111111111111111111-2222222222222222-01';
const KF_EXTRA_TRACE = '0af7651916cd43dd8448eb211c8031a0';
const KF_MALFORMED_TP = '00-parity-not-a-traceparent-01';
const KF_SUPPRESS_KEY = Symbol.for('OpenTelemetry SDK Context Key SUPPRESS_TRACING');
const KF_STDOUT_RESERVED = new Set(['time', 'level', 'msg', 'logger', 'trace_id', 'span_id']);

/** The package's spans in start order (a SpanProcessor). */
function kafkaSpanRecorder() {
  const spans = [];
  return {
    spans,
    onStart(span) {
      if (span.instrumentationScope?.name === KF_SCOPE) spans.push(span);
    },
    onEnd() {},
    forceFlush: async () => {},
    shutdown: async () => {},
  };
}

/** The host and port of PARITY_KAFKA_BOOTSTRAP (one broker, host:port). */
function kafkaAddress(addr) {
  const at = addr.lastIndexOf(':');
  const port = Number(addr.slice(at + 1));
  if (at <= 0 || !Number.isInteger(port) || port < 1 || addr.includes(',')) throw new AdapterError('PARITY_KAFKA_BOOTSTRAP must be one host:port (parity/README.md, messaging "Gate")');
  return { host: addr.slice(0, at), port };
}

/** The extra_links valid span contexts (extra:<i>), then one invalid one that must be dropped. */
function kafkaExtraLinks(input) {
  const n = Number.isInteger(input.extra_links) ? input.extra_links : 0;
  if (n <= 0) return [];
  const links = [];
  for (let i = 0; i < n; i += 1) {
    links.push({ traceId: KF_EXTRA_TRACE, spanId: `e${(i + 1).toString(16).padStart(15, '0')}`, traceFlags: 1, isRemote: true });
  }
  links.push({ traceId: '0'.repeat(32), spanId: INVALID_SPAN_ID, traceFlags: 0 });
  return links;
}

/** The outbox map of stored_context (default valid). */
function kafkaStoredMap(input) {
  switch (input.stored_context) {
    case 'missing_traceparent':
      return { baggage: 'parity=stored' };
    case 'malformed_traceparent':
      return { traceparent: KF_MALFORMED_TP };
    default:
      return { traceparent: KF_STORED_TP, baggage: 'parity=stored' };
  }
}

/** The message of a case: x-parity-app, the sentinels, the decoy traceparent, the key. */
function kafkaMessage(input, value) {
  const headers = { 'x-parity-app': '1' };
  if (input.sentinels === true) headers['x-parity-secret'] = 'parity-secret-header';
  if (input.preset_traceparent === true) headers.traceparent = KF_DECOY_TP;
  const message = { value, headers };
  if (typeof input.message_key === 'string') message.key = input.message_key;
  return message;
}

/** Creates the topics (one partition each); an existing topic is kept. Admin calls are not instrumented. */
async function kafkaSeed(kafkajs, addr) {
  const admin = new kafkajs.Kafka({ brokers: [addr], clientId: 'parity-admin', logLevel: kafkajs.logLevel.NOTHING }).admin();
  await admin.connect();
  try {
    const existing = new Set(await admin.listTopics());
    const topics = [
      { topic: KF_TOPIC, numPartitions: 1, replicationFactor: 1 },
      { topic: KF_SMALL, numPartitions: 1, replicationFactor: 1, configEntries: [{ name: 'max.message.bytes', value: '1024' }] },
    ].filter((t) => !existing.has(t.topic));
    if (topics.length > 0) {
      try {
        await admin.createTopics({ waitForLeaders: true, topics });
      } catch (err) {
        // Another runner created it in between: an "already exists" answer is not an error.
        if (!/TOPIC_ALREADY_EXISTS|already exists/i.test(`${err?.type ?? ''} ${err?.message ?? ''}`)) throw err;
      }
    }
  } finally {
    await admin.disconnect();
  }
}

/** Consumes `sent` (topic, partition, offset) with a group consumer of parity-group; returns the message and the consumer. */
async function kafkaReceive(run, sent, handle) {
  const consumer = new run.Kafka({ brokers: [run.addr], clientId: KF_CLIENT_ID, logLevel: run.quiet }).consumer({ groupId: KF_GROUP, maxWaitTimeInMs: 250 });
  await consumer.connect();
  let settle;
  const finished = new Promise((resolve) => {
    settle = resolve;
  });
  const timer = setTimeout(() => settle(new AdapterError('consume: the sent message did not arrive within 60 s')), 60_000);
  try {
    await consumer.subscribe({ topics: [sent.topic], fromBeginning: true });
    const { ROOT_CONTEXT, context } = api();
    await context.with(ROOT_CONTEXT, () => consumer.run({
      autoCommit: false,
      eachBatch: async ({ batch }) => {
        if (batch.partition !== sent.partition) return;
        for (const message of batch.messages) {
          if (message.offset !== sent.offset) continue;
          try {
            await handle(message, consumer);
            settle(undefined);
          } catch (err) {
            settle(err instanceof AdapterError ? err : new AdapterError(`process: ${err?.name ?? 'Error'}: ${err?.message ?? String(err)}`));
          }
          return;
        }
      },
    }));
    const outcome = await finished;
    if (outcome instanceof Error) throw outcome;
  } finally {
    clearTimeout(timer);
    await consumer.disconnect().catch(() => undefined);
  }
}

/** The header names as received (sorted; a repeated header, an array in kafkajs, once per occurrence). */
function kafkaHeaderNames(headers) {
  const names = [];
  for (const [k, v] of Object.entries(headers ?? {})) {
    for (let i = 0; i < (Array.isArray(v) ? v.length : 1); i += 1) names.push(k);
  }
  return names.sort();
}

function kafkaSnapshot(run, spans, lines, metricData, consoleText) {
  const index = new Map(spans.map((s, i) => [s.spanContext().spanId, i]));
  const extras = new Map(Array.from({ length: 16 }, (_, i) => [`e${(i + 1).toString(16).padStart(15, '0')}`, `extra:${i}`]));
  const ref = (spanId, named) => {
    if (!spanId || spanId === INVALID_SPAN_ID) return named;
    if (run.parent !== undefined && spanId === run.parent.spanContext().spanId) return 'app';
    if (run.consumerSpan !== undefined && spanId === run.consumerSpan.spanContext().spanId) return 'consumer';
    if (spanId === KF_STORED_SPAN) return 'stored';
    if (index.has(spanId)) return `span:${index.get(spanId)}`;
    return extras.get(spanId) ?? 'other';
  };
  const serverField = (attrs) => {
    if (attrs['server.address'] === undefined) return 'absent';
    return attrs['server.address'] === run.address.host && attrs['server.port'] === run.address.port ? 'configured' : 'other';
  };
  const snap = { span_names: spans.map((s) => s.name), spans: {} };
  const dumpSpans = [];
  spans.forEach((s, i) => {
    const attrs = { ...s.attributes };
    snap.spans[String(i)] = {
      name: s.name,
      kind: MG_SPAN_KINDS[s.kind] ?? String(s.kind),
      scope: s.instrumentationScope.name,
      schema_url: s.instrumentationScope.schemaUrl ?? '',
      status: STATUS_NAMES[s.status.code] ?? String(s.status.code),
      status_description: s.status.message ?? '',
      server_address: serverField(attrs),
      attributes: attrs,
      event_names: s.events.map((e) => e.name),
      links: s.links.map((l) => ref(l.context.spanId, 'other')),
      parent: ref(s.parentSpanContext?.spanId, 'root'),
    };
    dumpSpans.push({ name: s.name, attributes: attrs, status_description: s.status.message ?? '', events: s.events.map((e) => ({ name: e.name, attributes: e.attributes })) });
  });
  const records = {};
  const dumpRecords = [];
  for (const line of lines) {
    if (line['messaging.system.name'] !== 'kafka') continue;
    const attributes = {};
    for (const [k, v] of Object.entries(line)) if (!KF_STDOUT_RESERVED.has(k)) attributes[k] = v;
    records[String(Object.keys(records).length)] = { severity: String(line.level ?? '').toUpperCase(), body: line.msg, attributes, context: ref(line.span_id, 'none') };
    dumpRecords.push({ body: line.msg, attributes });
  }
  snap.records = records;
  snap.record_count = Object.keys(records).length;
  const metrics = {};
  const dumpMetrics = [];
  for (const sm of metricData?.scopeMetrics ?? []) {
    if (sm.scope.name !== KF_SCOPE) continue;
    for (const m of sm.metrics) {
      const series = m.dataPoints.map((p) => {
        const attrs = { ...p.attributes };
        dumpMetrics.push(attrs);
        const key = Object.entries(attrs).map(([k, v]) => `${k}=${v}`).sort().join('\x00');
        const count = typeof p.value === 'number' ? p.value : p.value.count;
        return [key, { attributes: attrs, count, server_address: serverField(attrs), exemplar: p.exemplars?.[0]?.spanId ? ref(p.exemplars[0].spanId, 'none') : 'none' }];
      }).sort((a, b) => (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0));
      if (series.length === 0) continue;
      metrics[m.descriptor.name] = {
        scope: sm.scope.name,
        schema_url: sm.scope.schemaUrl ?? '',
        unit: m.descriptor.unit,
        count: series.reduce((sum, [, v]) => sum + v.count, 0),
        series: Object.fromEntries(series.map(([, v], i) => [String(i), v])),
      };
    }
  }
  snap.metrics = metrics;
  if (run.headers !== undefined) snap.message_headers = run.headers;
  if (run.baggage !== undefined) snap.handler_baggage = run.baggage;
  snap.dump = JSON.stringify({ spans: dumpSpans, records: dumpRecords, metrics: dumpMetrics, diagnostics: captured.join('\n'), console: consoleText });
  return snap;
}

/** Step 3: the calls of the case's scenario; the sends' own errors are the telemetry under test. */
async function kafkaScenario(run, kafka, kafkajs, producer) {
  const { input } = run;
  const { context, propagation, ROOT_CONTEXT, trace } = api();
  let appCtx = propagation.setBaggage(ROOT_CONTEXT, propagation.createBaggage({ parity: { value: '1' } }));
  if ((input.parent ?? 'app') !== 'none') {
    run.parent = trace.getTracer('parity.app').startSpan('parity-parent', {}, appCtx);
    appCtx = trace.setSpan(appCtx, run.parent);
  }
  const links = kafkaExtraLinks(input);
  const inScopes = (fn) => {
    const send = links.length > 0 ? () => kafka.withSendLinks(links, fn) : fn;
    const outboxed = input.scenario === 'outbox_relay' ? () => kafka.withOutbox(kafkaStoredMap(input), send) : send;
    return context.with(appCtx, outboxed);
  };
  // A null value with `tombstone` (MX14: kafka.message.tombstone).
  const payload = () => (input.tombstone === true ? null : input.sentinels === true ? 'parity-secret-payload' : 'parity-message');
  // acks=0 with `no_ack` (MX14): the broker sends no answer, so kafkajs returns no record metadata.
  const request = (topic, value) => ({ topic, acks: input.no_ack === true ? 0 : -1, compression: kafkajs.CompressionTypes.None, messages: [kafkaMessage(input, value)] });
  const endParent = () => run.parent?.end();
  switch (input.scenario) {
    case 'send_then_process':
    case 'handler_failure':
    case 'outbox_relay': {
      let result;
      try {
        if (input.duplicate_traceparent === true) {
          const carrier = {};
          propagation.inject(appCtx, carrier);
          const message = kafkaMessage(input, payload());
          message.headers.traceparent = [KF_DECOY_TP, carrier.traceparent];
          result = await context.with(ROOT_CONTEXT.setValue(KF_SUPPRESS_KEY, true), () => producer.send({ topic: KF_TOPIC, acks: -1, messages: [message] }));
        } else {
          result = await inScopes(() => producer.send(request(KF_TOPIC, payload())));
        }
      } catch (err) {
        endParent();
        throw new AdapterError(`send: ${err?.name ?? 'Error'}: ${err?.message ?? String(err)}`);
      }
      endParent();
      const [meta] = result ?? [];
      if (meta === undefined) throw new AdapterError('send: no record metadata');
      await kafkaProcess(run, kafka, { topic: KF_TOPIC, partition: meta.partition, offset: String(meta.baseOffset) }, links);
      return;
    }
    case 'send_fire_and_forget': {
      const oversize = input.oversize === true;
      const pending = inScopes(() => producer.send(request(oversize ? KF_SMALL : KF_TOPIC, oversize ? require('node:crypto').randomBytes(2048) : payload())));
      endParent();
      // Not awaited by the "application": wait here until the span ended (the promise settled).
      await pending.catch(() => undefined);
      return;
    }
    case 'broker_failure':
      await inScopes(() => producer.send(request(KF_SMALL, require('node:crypto').randomBytes(2048)))).catch(() => undefined);
      endParent();
      return;
    default:
      endParent();
      throw new AdapterError(`unsupported scenario ${JSON.stringify(input.scenario)}`);
  }
}

/** The process step: the sent message, received by a group consumer, handed to withProcessSpan. */
async function kafkaProcess(run, kafka, sent, links) {
  const { input } = run;
  const { context, propagation, ROOT_CONTEXT, trace } = api();
  await kafkaReceive(run, sent, async (message, consumer) => {
    run.headers = kafkaHeaderNames(message.headers);
    let procCtx = ROOT_CONTEXT;
    if (input.process_parent === 'consumer') {
      run.consumerSpan = trace.getTracer('parity.app').startSpan('parity-consumer', {}, ROOT_CONTEXT);
      procCtx = trace.setSpan(ROOT_CONTEXT, run.consumerSpan);
    }
    const options = { consumer, ...(input.link_only === true ? { linkOnly: true } : {}), ...(links.length > 0 ? { links } : {}) };
    try {
      await context.with(procCtx, () => kafka.withProcessSpan({ topic: sent.topic, partition: sent.partition, message }, async () => {
        const value = propagation.getActiveBaggage()?.getEntry('parity')?.value;
        if (value !== undefined) run.baggage = value;
        if (input.scenario !== 'handler_failure') return;
        if (input.handler_error === 'cancelled') throw Object.assign(new Error('parity cancelled'), { name: 'AbortError' });
        throw Object.assign(new Error('parity handler failure'), { [Symbol.for('otel.error_type')]: input.error_type });
      }, options));
    } catch (err) {
      if (input.scenario !== 'handler_failure') throw err;
    } finally {
      run.consumerSpan?.end();
    }
  });
}

async function kindKafkaMessage(c) {
  const snap = {};
  const input = c.input ?? {};
  const addr = process.env.PARITY_KAFKA_BOOTSTRAP;
  const address = kafkaAddress(addr);
  let kafka;
  let kafkajs;
  let instrumentation;
  try {
    kafka = require('@staffops/otel-helper-kafka');
    // The factory before kafkajs is required: setup() then patches the cached entry.
    instrumentation = kafka.kafkaInstrumentation({
      recordMessageKey: input.key_option === true,
      ...(typeof input.template === 'string' ? { destinationTemplate: () => input.template } : {}),
    });
    kafkajs = require('kafkajs');
  } catch (err) {
    return { error: `kafka_message: ${err?.name ?? 'Error'}: ${err?.message ?? String(err)}` };
  }
  // (1) the broker objects, with the uninstrumented admin client.
  try {
    await kafkaSeed(kafkajs, addr);
  } catch (err) {
    throw new AdapterError(`kafka seed: ${err?.name ?? 'Error'}: ${err?.message ?? String(err)}`);
  }
  // (2) the helper with the case's environment, then the package; stdout and stderr captured for records and `console`.
  const recorder = kafkaSpanRecorder();
  const out = [];
  const errText = [];
  const write = process.stdout.write.bind(process.stdout);
  const writeErr = process.stderr.write.bind(process.stderr);
  process.stdout.write = (chunk, ...rest) => {
    out.push(String(chunk));
    return write(chunk, ...rest);
  };
  process.stderr.write = (chunk, ...rest) => {
    errText.push(String(chunk));
    return writeErr(chunk, ...rest);
  };
  let producer;
  try {
    const resolved = setupCase(c, snap, { spanProcessors: [recorder], instrumentations: [instrumentation] });
    if (resolved === undefined) return snap;
    const collector = testingApi.getProviders?.()?.meterProvider?._sharedState?.metricCollectors?.[0];
    if (collector === undefined) throw new AdapterError('meter reader: the installed MeterProvider has no metric collector (SDK internals changed?)');
    const { Kafka } = kafkajs; // the patched class: its constructor records the brokers
    producer = new Kafka({ brokers: [addr], clientId: KF_CLIENT_ID, logLevel: kafkajs.logLevel.NOTHING }).producer({ allowAutoTopicCreation: false });
    await producer.connect();
    const run = { input, addr, address, Kafka, quiet: kafkajs.logLevel.NOTHING };
    // (3) the scenario.
    await kafkaScenario(run, kafka, kafkajs, producer);
    // (4) the snapshot.
    const { resourceMetrics } = await collector.collect();
    const lines = out.join('').split('\n').filter((l) => l.startsWith('{"time":')).map((l) => {
      try {
        return JSON.parse(l);
      } catch {
        return {};
      }
    });
    Object.assign(snap, kafkaSnapshot(run, recorder.spans, lines, resourceMetrics, `${out.join('')}${errText.join('')}`));
  } catch (err) {
    if (err instanceof AdapterError) throw err;
    throw new AdapterError(`kafka_message: ${err?.name ?? 'Error'}: ${err?.message ?? String(err)}`);
  } finally {
    process.stdout.write = write;
    process.stderr.write = writeErr;
    await producer?.disconnect().catch(() => undefined);
    await shutdown();
  }
  return snap;
}

// ── amqp_message (design MQ-D21 of specs/messaging-instrumentation; MX4 fixture, MX10 runner, 2026-12-12) ──
// Order and readers of parity/README.md ("Messaging cases"). setup() runs first and amqplib is required after it,
// so its files are patched on load (`lib/connect.js` holds the configured address); step 1, the broker objects,
// then runs on its own connection in a context that suppresses tracing (`suppressTracing()`: the package records
// nothing there), so none of its calls reaches the snapshot. The process step reads the message with the raw
// `get` of a channel and hands it to withProcessSpan(). Spans through a start-order span processor passed to
// setup(); records from the helper's stdout JSON channel (no logs exporter), selected by messaging.system.name;
// metrics from the installed SDK MeterProvider's first metric collector; no exemplars in Node.js ("none").
const AM_EXCHANGE = 'parity.exchange';
const AM_QUEUE = 'parity.queue';
const AM_KEY = 'parity.key';
const AM_REJECT = 'parity.reject';
const AM_UNBOUND = 'parity.unbound'; // a direct exchange never bound (MX22)
const AM_DLQ = 'parity.dlq';
const AM_MISSING = 'parity.missing';
const AM_TEMPORARY = 'parity.temporary';
const AM_SCOPE = 'StaffOps.OtelHelper.RabbitMQ';
const AM_GAUGE = 'otelhelper.rabbitmq.queue.messages';
const AM_STORED_TP = '00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01';
const AM_STORED_SPAN = 'b7ad6b7169203331';
const AM_DECOY_TP = '00-11111111111111111111111111111111-2222222222222222-01';
const AM_EXTRA_TRACE = '0af7651916cd43dd8448eb211c8031a0';
const AM_MALFORMED_TP = '00-parity-not-a-traceparent-01';
const AM_SUPPRESS_KEY = Symbol.for('OpenTelemetry SDK Context Key SUPPRESS_TRACING');
const AM_STDOUT_RESERVED = new Set(['time', 'level', 'msg', 'logger', 'trace_id', 'span_id']);
const AM_TIMEOUT_MS = 10_000;

/** The package's spans in start order (a SpanProcessor). */
function amqpSpanRecorder() {
  const spans = [];
  return {
    spans,
    onStart(span) {
      if (span.instrumentationScope?.name === AM_SCOPE) spans.push(span);
    },
    onEnd() {},
    forceFlush: async () => {},
    shutdown: async () => {},
  };
}

/** The host and port of PARITY_RABBITMQ_URI ("configured"; amqplib's defaults: 5672, 5671 for amqps). */
function amqpAddress(uri) {
  let url;
  try {
    url = new URL(uri);
  } catch {
    throw new AdapterError('PARITY_RABBITMQ_URI must be an amqp:// URL (parity/README.md, messaging "Gate")');
  }
  return { host: url.hostname.replace(/^\[|\]$/g, ''), port: Number(url.port) || (url.protocol === 'amqps:' ? 5671 : 5672) };
}

/** The extra_links valid span contexts (extra:<i>), then one invalid one that must be dropped. */
function amqpExtraLinks(input) {
  const n = Number.isInteger(input.extra_links) ? input.extra_links : 0;
  if (n === 0) return [];
  const links = Array.from({ length: n }, (_, i) => ({ traceId: AM_EXTRA_TRACE, spanId: `e${(i + 1).toString(16).padStart(15, '0')}`, traceFlags: 1, isRemote: true }));
  return [...links, { traceId: '00000000000000000000000000000000', spanId: INVALID_SPAN_ID, traceFlags: 0 }];
}

/** The stored map of `stored_context`. */
function amqpStoredMap(input) {
  const kind = input.stored_context ?? 'valid';
  if (kind === 'missing_traceparent') return { baggage: 'parity=stored' };
  return { traceparent: kind === 'malformed_traceparent' ? AM_MALFORMED_TP : AM_STORED_TP, baggage: 'parity=stored' };
}

/** The message's headers, body and properties (sentinels, preset traceparent). */
function amqpMessage(input) {
  const headers = { 'x-parity-app': '1' };
  let body = Buffer.from('parity');
  if (input.sentinels) {
    headers['x-parity-secret'] = 'parity-secret-header';
    body = Buffer.from('parity-secret-payload');
  }
  if (input.preset_traceparent) headers.traceparent = AM_DECOY_TP;
  return { body, options: { headers, messageId: 'parity-message-id', correlationId: 'parity-correlation-id' } };
}

/**
 * Step 1: the exchange and the three queues (durable, not exclusive, not auto-delete; a passive check first,
 * declared only when missing), the binding, the purges, and the queue_depth seed, under suppressTracing().
 */
async function amqpBroker(amqplib, uri, scenario) {
  const conn = await amqplib.connect(uri);
  conn.on('error', () => undefined);
  try {
    let ch = await conn.createChannel();
    ch.on('error', () => undefined);
    const ensure = async (passive, declare) => {
      try {
        await passive(ch);
      } catch {
        // The 404 closed the channel.
        ch = await conn.createChannel();
        ch.on('error', () => undefined);
        await declare(ch);
      }
    };
    await ensure((c) => c.checkExchange(AM_EXCHANGE), (c) => c.assertExchange(AM_EXCHANGE, 'direct', { durable: true }));
    await ensure((c) => c.checkExchange(AM_UNBOUND), (c) => c.assertExchange(AM_UNBOUND, 'direct', { durable: true }));
    for (const [name, args] of [[AM_QUEUE, undefined], [AM_REJECT, { 'x-max-length': 0, 'x-overflow': 'reject-publish' }], [AM_DLQ, undefined]]) {
      await ensure((c) => c.checkQueue(name), (c) => c.assertQueue(name, { durable: true, exclusive: false, autoDelete: false, arguments: args }));
    }
    await ch.bindQueue(AM_QUEUE, AM_EXCHANGE, AM_KEY);
    for (const name of [AM_QUEUE, AM_REJECT, AM_DLQ]) await ch.purgeQueue(name);
    if (scenario === 'queue_depth') {
      const confirm = await conn.createConfirmChannel();
      for (let i = 0; i < 3; i += 1) confirm.sendToQueue(AM_DLQ, Buffer.from('parity'));
      await confirm.waitForConfirms();
    }
  } finally {
    await conn.close().catch(() => undefined);
  }
}

/** Runs `fn` (the send) in the send's scopes, in Go's order: baggage parity=1, parity-parent, send links, template, outbox. */
function amqpSendScopes(run, rabbitmq, fn) {
  const { context, propagation, trace, ROOT_CONTEXT } = api();
  let ctx = propagation.setBaggage(ROOT_CONTEXT, propagation.createBaggage({ parity: { value: '1' } }));
  if ((run.input.parent ?? 'app') !== 'none') {
    run.parent = trace.getTracer('parity.app').startSpan('parity-parent', {}, ROOT_CONTEXT);
    ctx = trace.setSpan(ctx, run.parent);
  }
  let call = fn;
  if (run.input.scenario === 'outbox_relay') {
    const inner = call;
    call = () => rabbitmq.withOutbox(amqpStoredMap(run.input), inner);
  }
  if (typeof run.input.template === 'string') {
    const inner = call;
    call = () => rabbitmq.withSendTemplate(run.input.template, inner);
  }
  if (run.extra.length > 0) {
    const inner = call;
    call = () => rabbitmq.withSendLinks(run.extra, inner);
  }
  try {
    return context.with(ctx, call);
  } finally {
    run.parent?.end();
  }
}

/** Polls `get` (the raw consumer: no span; the package records the queue and channel) until a message arrives. */
async function amqpGet(ch, queue) {
  const deadline = Date.now() + AM_TIMEOUT_MS;
  while (Date.now() < deadline) {
    const msg = await ch.get(queue, { noAck: false });
    if (msg) return msg;
    await new Promise((resolve) => setTimeout(resolve, 20));
  }
  return undefined;
}

class AmqpParityError extends Error {}

/** Step 3: the calls of the case's scenario. Returns an adapter problem, or ''. */
async function amqpScenario(run, rabbitmq, conn) {
  const { input } = run;
  const ch = await conn.createChannel();
  ch.on('error', () => undefined);
  let queue = AM_QUEUE;
  if (input.queue === 'anonymous' || input.queue === 'temporary') {
    const ok = await ch.assertQueue(input.queue === 'anonymous' ? '' : AM_TEMPORARY, { exclusive: true, autoDelete: true });
    queue = ok.queue;
    await ch.bindQueue(queue, AM_EXCHANGE, AM_KEY);
  }
  // The default exchange routes on the queue name (MX14: an anonymous queue is the RPC-reply pattern).
  const [exchange, key] = input.exchange === 'default' ? ['', queue] : [AM_EXCHANGE, AM_KEY];
  const { body, options } = amqpMessage(input);
  if (input.scenario === 'closed_channel') {
    // A publish on a channel the application closed (MX14): amqplib's IllegalOperationError, thrown by publish().
    const closed = await conn.createChannel();
    closed.on('error', () => undefined);
    await closed.close();
    try {
      amqpSendScopes(run, rabbitmq, () => closed.publish(exchange, key, body, options));
    } catch {
      await ch.close().catch(() => undefined);
      return '';
    }
    return 'closed_channel: the publish on a closed channel succeeded';
  }
  if (input.scenario === 'broker_failure') {
    const confirm = await conn.createConfirmChannel();
    confirm.on('error', () => undefined);
    const err = await amqpSendScopes(run, rabbitmq, () => new Promise((resolve) => {
      confirm.sendToQueue(AM_REJECT, body, options, (e) => resolve(e));
    }));
    return err ? '' : 'broker_failure: the publish was not nacked';
  }
  if (input.scenario === 'returned_message') {
    // A mandatory publish to an exchange with no binding (MX22): the broker returns the message (312), then acks it.
    const confirm = await conn.createConfirmChannel();
    confirm.on('error', () => undefined);
    await amqpSendScopes(run, rabbitmq, () => new Promise((resolve) => {
      confirm.publish(AM_UNBOUND, AM_KEY, body, { ...options, mandatory: true }, (e) => resolve(e));
    }));
    await ch.close().catch(() => undefined);
    return '';
  }
  amqpSendScopes(run, rabbitmq, () => ch.publish(exchange, key, body, options));
  const msg = await amqpGet(ch, queue);
  if (msg === undefined) return `no delivery within ${AM_TIMEOUT_MS / 1000} s`;
  run.headers = Object.keys(msg.properties.headers ?? {}).sort();
  const { context, propagation, trace, ROOT_CONTEXT } = api();
  const settlement = input.settlement ?? (input.scenario === 'nack' ? 'nack' : undefined);
  const handler = () => {
    const entry = propagation.getBaggage(context.active())?.getEntry('parity');
    if (entry !== undefined) run.baggage = entry.value;
    if (settlement !== undefined) {
      if (settlement === 'reject') ch.reject(msg, input.requeue === true);
      else ch.nack(msg, false, input.requeue === true);
      run.settled = true;
    }
    if (input.scenario === 'handler_failure') {
      if ((input.handler_error ?? 'exception') === 'cancelled') {
        const abort = new Error('parity cancelled');
        abort.name = 'AbortError';
        throw abort;
      }
      throw Object.assign(new AmqpParityError('parity handler failure'), { [Symbol.for('otel.error_type')]: input.error_type ?? '' });
    }
  };
  const options2 = { links: run.extra };
  if (input.link_only) options2.linkOnly = true;
  if (typeof input.template === 'string') options2.template = input.template;
  let failed;
  let consumerCtx = ROOT_CONTEXT;
  if (input.process_parent === 'consumer') {
    run.consumerSpan = trace.getTracer('parity.app').startSpan('parity-consumer', {}, ROOT_CONTEXT);
    consumerCtx = trace.setSpan(ROOT_CONTEXT, run.consumerSpan);
  }
  try {
    await context.with(consumerCtx, () => rabbitmq.withProcessSpan(msg, handler, options2));
  } catch (err) {
    failed = err;
  } finally {
    run.consumerSpan?.end();
  }
  // Settled by the runner after the wrapper returned, outside every span.
  if (!run.settled) {
    if (failed !== undefined) ch.nack(msg, false, false);
    else ch.ack(msg);
  }
  if (failed !== undefined && !(failed instanceof AmqpParityError) && failed?.name !== 'AbortError') return `handler: ${failed?.name ?? 'Error'}: ${failed?.message ?? String(failed)}`;
  await ch.close().catch(() => undefined);
  return '';
}

function amqpSnapshot(run, spans, lines, metricData, consoleText) {
  const index = new Map(spans.map((s, i) => [s.spanContext().spanId, i]));
  const extras = new Map(Array.from({ length: 16 }, (_, i) => [`e${(i + 1).toString(16).padStart(15, '0')}`, `extra:${i}`]));
  const ref = (spanId, named) => {
    if (!spanId || spanId === INVALID_SPAN_ID) return named;
    if (run.parent !== undefined && spanId === run.parent.spanContext().spanId) return 'app';
    if (run.consumerSpan !== undefined && spanId === run.consumerSpan.spanContext().spanId) return 'consumer';
    if (spanId === AM_STORED_SPAN) return 'stored';
    if (index.has(spanId)) return `span:${index.get(spanId)}`;
    return extras.get(spanId) ?? 'other';
  };
  const serverField = (attrs) => {
    if (attrs['server.address'] === undefined) return 'absent';
    return attrs['server.address'] === run.address.host && attrs['server.port'] === run.address.port ? 'configured' : 'other';
  };
  const snap = { span_names: spans.map((s) => s.name), spans: {} };
  const dumpSpans = [];
  spans.forEach((s, i) => {
    const attrs = { ...s.attributes };
    snap.spans[String(i)] = {
      name: s.name,
      kind: MG_SPAN_KINDS[s.kind] ?? String(s.kind),
      scope: s.instrumentationScope.name,
      schema_url: s.instrumentationScope.schemaUrl ?? '',
      status: STATUS_NAMES[s.status.code] ?? String(s.status.code),
      status_description: s.status.message ?? '',
      server_address: serverField(attrs),
      attributes: attrs,
      event_names: s.events.map((e) => e.name),
      links: s.links.map((l) => ref(l.context.spanId, 'other')),
      parent: ref(s.parentSpanContext?.spanId, 'root'),
    };
    dumpSpans.push({ name: s.name, attributes: attrs, status_description: s.status.message ?? '', events: s.events.map((e) => ({ name: e.name, attributes: e.attributes })) });
  });
  const records = {};
  const dumpRecords = [];
  for (const line of lines) {
    if (line['messaging.system.name'] !== 'rabbitmq') continue;
    const attributes = {};
    for (const [k, v] of Object.entries(line)) if (!AM_STDOUT_RESERVED.has(k)) attributes[k] = v;
    records[String(Object.keys(records).length)] = { severity: String(line.level ?? '').toUpperCase(), body: line.msg, attributes, context: ref(line.span_id, 'none') };
    dumpRecords.push({ body: line.msg, attributes });
  }
  snap.records = records;
  snap.record_count = Object.keys(records).length;
  const metrics = {};
  const dumpMetrics = [];
  for (const sm of metricData?.scopeMetrics ?? []) {
    if (sm.scope.name !== AM_SCOPE) continue;
    for (const m of sm.metrics) {
      const gauge = m.descriptor.name === AM_GAUGE;
      const series = m.dataPoints.map((p) => {
        const attrs = { ...p.attributes };
        dumpMetrics.push(attrs);
        const key = Object.entries(attrs).map(([k, v]) => `${k}=${v}`).sort().join('\x00');
        const count = gauge ? 1 : typeof p.value === 'number' ? p.value : p.value.count;
        const entry = { attributes: attrs, count, server_address: serverField(attrs), exemplar: p.exemplars?.[0]?.spanId ? ref(p.exemplars[0].spanId, 'none') : 'none' };
        if (gauge) entry.value = p.value;
        return [key, entry];
      }).sort((a, b) => (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0));
      if (series.length === 0) continue;
      metrics[m.descriptor.name] = {
        scope: sm.scope.name,
        schema_url: sm.scope.schemaUrl ?? '',
        unit: m.descriptor.unit,
        count: series.reduce((sum, [, v]) => sum + v.count, 0),
        series: Object.fromEntries(series.map(([, v], i) => [String(i), v])),
      };
    }
  }
  snap.metrics = metrics;
  if (run.headers !== undefined) snap.message_headers = run.headers;
  if (run.baggage !== undefined) snap.handler_baggage = run.baggage;
  snap.dump = JSON.stringify({ spans: dumpSpans, records: dumpRecords, metrics: dumpMetrics, diagnostics: captured.join('\n'), console: consoleText });
  return snap;
}

async function kindAmqpMessage(c) {
  const snap = {};
  const input = c.input ?? {};
  const uri = process.env.PARITY_RABBITMQ_URI;
  const address = amqpAddress(uri);
  let rabbitmq;
  let instrumentation;
  try {
    rabbitmq = require('@staffops/otel-helper-rabbitmq');
    instrumentation = rabbitmq.rabbitmqInstrumentation();
  } catch (err) {
    return { error: `amqp_message: ${err?.name ?? 'Error'}: ${err?.message ?? String(err)}` };
  }
  // (2) the helper with the case's environment and the package; stdout and stderr captured for records and `console`.
  const recorder = amqpSpanRecorder();
  const out = [];
  const errText = [];
  const write = process.stdout.write.bind(process.stdout);
  const writeErr = process.stderr.write.bind(process.stderr);
  process.stdout.write = (chunk, ...rest) => {
    out.push(String(chunk));
    return write(chunk, ...rest);
  };
  process.stderr.write = (chunk, ...rest) => {
    errText.push(String(chunk));
    return writeErr(chunk, ...rest);
  };
  let conn;
  let gauge;
  try {
    const resolved = setupCase(c, snap, { spanProcessors: [recorder], instrumentations: [instrumentation] });
    if (resolved === undefined) return snap;
    const collector = testingApi.getProviders?.()?.meterProvider?._sharedState?.metricCollectors?.[0];
    if (collector === undefined) throw new AdapterError('meter reader: the installed MeterProvider has no metric collector (SDK internals changed?)');
    // amqplib after setup(): its files are patched on load.
    const amqplib = require('amqplib');
    const { context, ROOT_CONTEXT } = api();
    // (1) the broker objects, on a connection whose calls the package does not record (suppressTracing()).
    try {
      await context.with(ROOT_CONTEXT.setValue(AM_SUPPRESS_KEY, true), () => amqpBroker(amqplib, uri, input.scenario));
    } catch (err) {
      throw new AdapterError(`rabbitmq broker objects: ${err?.name ?? 'Error'}: ${err?.message ?? String(err)}`);
    }
    conn = await amqplib.connect(uri);
    conn.on('error', () => undefined);
    const run = { input, address, extra: amqpExtraLinks(input) };
    // (3) the scenario.
    let problem = '';
    if (input.scenario === 'queue_depth') {
      gauge = rabbitmq.registerQueueDepth(conn, input.missing_queue ? [AM_DLQ, AM_MISSING] : [AM_DLQ]);
    } else {
      try {
        problem = await amqpScenario(run, rabbitmq, conn);
      } catch (err) {
        problem = `scenario ${input.scenario}: ${err?.name ?? 'Error'}: ${err?.message ?? String(err)}`;
      }
    }
    if (problem) throw new AdapterError(problem);
    const deadline = Date.now() + AM_TIMEOUT_MS;
    while (recorder.spans.some((s) => !s.ended) && Date.now() < deadline) await new Promise((resolve) => setTimeout(resolve, 5));
    // (4) the snapshot.
    const { resourceMetrics } = await collector.collect();
    const lines = out.join('').split('\n').filter((l) => l.startsWith('{"time":')).map((l) => {
      try {
        return JSON.parse(l);
      } catch {
        return {};
      }
    });
    Object.assign(snap, amqpSnapshot(run, recorder.spans, lines, resourceMetrics, `${out.join('')}${errText.join('')}`));
  } catch (err) {
    if (err instanceof AdapterError) throw err;
    throw new AdapterError(`amqp_message: ${err?.name ?? 'Error'}: ${err?.message ?? String(err)}`);
  } finally {
    process.stdout.write = write;
    process.stderr.write = writeErr;
    gauge?.unregister();
    await conn?.close().catch(() => undefined);
    await shutdown();
  }
  return snap;
}

const KINDS = {
  resolve: kindResolve,
  export: kindExport,
  sampler: kindSampler,
  propagation: kindPropagation,
  http_server: kindHttpServer,
  grpc_server: kindGrpcServer,
  logging: kindLogging,
  metrics_scrape: kindMetricsScrape,
  metrics_listener: kindMetricsListener,
  fork: kindFork,
  scope_filter: kindScopeFilter,
  mongo_command: kindMongoCommand,
  kafka_message: kindKafkaMessage,
  amqp_message: kindAmqpMessage,
};

async function runCase(c) {
  const kind = KINDS[c.kind];
  if (kind === undefined) return { adapter_error: `unknown kind ${JSON.stringify(c.kind)}` };
  try {
    installSink();
    const snap = await kind(c);
    snap.diagnostics = captured.join('\n');
    snap.helper_log = helperRecords.join('\n');
    return snap;
  } catch (err) {
    if (err instanceof Pending) return { adapter_pending: err.message };
    if (err instanceof AdapterError) return { adapter_error: err.message };
    throw err;
  }
}

async function main() {
  const args = process.argv.slice(2);
  if (args.length !== 2) {
    process.stderr.write('usage: node driver.cjs <case.json> <out.json> (spawned by runner.test.cjs; it is not a test file)\n');
    process.exit(2);
  }
  const [caseFile, outFile] = args;
  const c = JSON.parse(fs.readFileSync(caseFile, 'utf8'));
  if (cluster.isWorker && process.env.PARITY_FORK_WORKER === '1') {
    await forkWorker(c);
    return;
  }
  let snap;
  try {
    snap = await runCase(c);
  } catch (err) {
    // A driver crash: no out file, so the parent reports the stderr tail.
    process.stderr.write(`parity driver crashed: ${err?.stack ?? String(err)}\n`);
    process.exit(3);
  }
  fs.writeFileSync(outFile, JSON.stringify(snap));
  process.exit(0);
}

if (require.main === module) {
  main().catch((err) => {
    process.stderr.write(`parity driver crashed: ${err?.stack ?? String(err)}\n`);
    process.exit(3);
  });
}

module.exports = { CODE_KEYS, KINDS, classify, mapOptions, need, grpcTimeoutMs, signalOf, spanAttrs, DRIVER: path.resolve(__filename) };
