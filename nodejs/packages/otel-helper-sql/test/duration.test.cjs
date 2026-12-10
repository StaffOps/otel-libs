'use strict';
// db.client.operation.duration of pg and mysql2 (specs/semconv-v1.45 SV8, SV-D10): the
// helper's instrument, against a fake meter (no database) and against real
// MySQL and PostgreSQL (the same URLs as db.test.cjs).
const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const api = require('@opentelemetry/api');
const { AlwaysOffSampler, InMemorySpanExporter, SimpleSpanProcessor, TracerProvider } = require('@opentelemetry/sdk-trace');
const helper = require('@staffops/otel-helper');
const testing = require('@staffops/otel-helper/testing');
const { sqlInstrumentation, VERSION } = require('@staffops/otel-helper-sql');
const { childrenForTests } = require('../dist/internal/sql-instrumentation.js');
const { holdMysql2Errors } = require('../dist/internal/status-codes.js');
const scrape = require('./fixtures/scrape.cjs');

const METRIC = 'db.client.operation.duration';
const PG_URL = process.env.SQL_TEST_POSTGRES;
const MYSQL_URL = process.env.SQL_TEST_MYSQL;
const dbOpts = { skip: (PG_URL === undefined || MYSQL_URL === undefined) && process.env.SQL_TEST_REQUIRE !== '1' ? 'SQL_TEST_POSTGRES / SQL_TEST_MYSQL unset' : false };

const instrumentation = sqlInstrumentation();
const [pgChild, mysqlChild] = childrenForTests(instrumentation);
const { PgInstrumentation } = require('@opentelemetry/instrumentation-pg');
const pg = require('pg');
const mysql = require('mysql2');

// Failed queries write A36 records on the stdout fallback; keep them out of the runner's output.
const stdoutWrite = process.stdout.write.bind(process.stdout);
process.stdout.write = (chunk, ...rest) =>
  typeof chunk === 'string' && chunk.startsWith('{"time":') && chunk.includes('"logger":"otel-helper"') ? true : stdoutWrite(chunk, ...rest);

let saved;
let lines;
test.beforeEach(() => {
  saved = { ...process.env };
  for (const k of Object.keys(process.env)) if (k.startsWith('OTEL_')) delete process.env[k];
  Object.assign(process.env, { OTEL_SERVICE_NAME: 'svc', OTEL_RESOURCE_ATTRIBUTES: 'deployment.environment.name=DEV', OTEL_HELPER_METRICS_PORT: '0' });
  testing.reset();
  lines = [];
  testing.setDiagnosticSink((line) => lines.push(line));
});
test.afterEach(async () => {
  await helper.shutdown().catch(() => undefined);
  testing.reset();
  for (const k of Object.keys(process.env)) if (!(k in saved)) delete process.env[k];
  Object.assign(process.env, saved);
});

/** A MeterProvider that keeps every instrument and point: `{ scope, name, options }`, `{ scope, name, value, attributes, context }`. */
function fakeMeters(onRecord = () => undefined) {
  const instruments = [];
  const points = [];
  const getMeter = (scope, version, options) => {
    const create = (name, instrumentOptions) => {
      instruments.push({ scope, version, schemaUrl: options?.schemaUrl, name, options: instrumentOptions });
      const record = (value, attributes, context) => {
        onRecord();
        points.push({ scope, name, value, attributes, context });
      };
      return { record, add: record };
    };
    return { createHistogram: create, createUpDownCounter: create, createCounter: create };
  };
  return { instruments, points, provider: { getMeter } };
}

const SYSTEMS = { mysql2: 'mysql', pg: 'postgresql' };
/** Binds both instrumentations and starts query spans of `library` as upstream does (through the instance's own tracer). */
const bound = (tracerProvider, meters, library = 'mysql2') => {
  instrumentation.setTracerProvider(tracerProvider);
  instrumentation.setMeterProvider(meters.provider);
  const attributes = { 'db.system.name': SYSTEMS[library], 'db.namespace': 'd', 'server.address': 'h', 'server.port': 1234 };
  return library === 'pg'
    ? () => pgChild.tracer.startSpan('pg.query:SELECT d', { kind: api.SpanKind.CLIENT, attributes }).setAttribute('db.query.text', 'SELECT 1')
    : () => mysqlChild.tracer.startSpan('SELECT', { kind: api.SpanKind.CLIENT, attributes: { ...attributes, 'db.query.text': 'SELECT 1' } });
};

// ── the instrument (no database) ──────────────────────────────────────

test('SV8: one instrument per driver in the package scope, as instrumentation-pg creates its own, which is muted; its pool metrics are not', () => {
  const upstream = fakeMeters();
  const raw = new PgInstrumentation({ enabled: false });
  raw.setMeterProvider(upstream.provider);
  const meters = fakeMeters();
  instrumentation.setMeterProvider(meters.provider);
  const own = meters.instruments.filter((i) => i.name === METRIC);
  const expected = { scope: 'StaffOps.OtelHelper.Sql', version: VERSION, schemaUrl: 'https://opentelemetry.io/schemas/1.45.0', name: METRIC, options: upstream.instruments.find((i) => i.name === METRIC).options };
  assert.deepEqual(own, [expected, expected]);
  // The other instruments of instrumentation-pg, under the package scope since SM14 (RENAMED_SCOPES in the
  // core's metrics-endpoint.ts), with the package version and schema URL 1.45.0 (SV-D11).
  const pool = (list, scope) => list.filter((i) => i.scope === scope && i.name !== METRIC).map((i) => i.name.replace('connection.max', 'connection.limit'));
  assert.deepEqual(pool(meters.instruments, 'StaffOps.OtelHelper.Sql'), pool(upstream.instruments, '@opentelemetry/instrumentation-pg'));
  assert.equal(pool(meters.instruments, 'StaffOps.OtelHelper.Sql').length, 3);
  assert.deepEqual(meters.instruments.filter((i) => i.scope !== 'StaffOps.OtelHelper.Sql'), [], 'no instrument keeps an upstream scope');
  for (const i of meters.instruments) assert.deepEqual([i.version, i.schemaUrl], [VERSION, 'https://opentelemetry.io/schemas/1.45.0']);
  // A bump where instrumentation-mysql2 gets instruments of its own shows here as more than pg's three:
  // read design SV-D10 (reversal action).
});

test('SV8: a duration instrument of a later instrumentation-mysql2 records nothing; its other instruments do', () => {
  const original = mysqlChild._updateMetricInstruments;
  let upstream;
  mysqlChild._updateMetricInstruments = function update() {
    upstream = { duration: this.meter.createHistogram(METRIC, {}), other: this.meter.createHistogram('db.client.response.returned_rows', {}) };
  };
  const meters = fakeMeters();
  try {
    const start = bound(new TracerProvider(), meters);
    const span = start();
    upstream.duration.record(1, {});
    upstream.other.record(1, {});
    span.end();
  } finally {
    mysqlChild._updateMetricInstruments = original;
  }
  assert.deepEqual(meters.points.map((p) => [p.scope, p.name]), [
    ['StaffOps.OtelHelper.Sql', 'db.client.response.returned_rows'],
    ['StaffOps.OtelHelper.Sql', METRIC],
  ]);
});

test('SV8: one point per span, in that span\'s context, sampled or not, with a duration in seconds', async () => {
  for (const [library, sampler] of [['mysql2'], ['mysql2', new AlwaysOffSampler()], ['pg'], ['pg', new AlwaysOffSampler()]]) {
    const meters = fakeMeters();
    const start = bound(new TracerProvider(sampler === undefined ? {} : { sampler }), meters, library);
    const t0 = performance.now();
    const span = start();
    await new Promise((resolve) => setTimeout(resolve, 20));
    assert.equal(meters.points.length, 0, 'not before the end');
    span.end();
    const elapsed = (performance.now() - t0) / 1000;
    span.end();
    assert.equal(meters.points.length, 1);
    const [point] = meters.points;
    assert.ok(point.value >= 0.015 && point.value <= elapsed, `${point.value} of ${elapsed}`);
    assert.deepEqual(api.trace.getSpanContext(point.context), span.spanContext());
    assert.deepEqual(point.attributes, { 'db.system.name': SYSTEMS[library], 'db.system': SYSTEMS[library], 'db.namespace': 'd', 'server.address': 'h', 'server.port': 1234 });
  }
});

test('SV8: nothing reaches a query span after its end', () => {
  for (const library of ['mysql2', 'pg']) {
    const calls = [];
    const method = (name) => function called() {
      calls.push(name);
      return this;
    };
    const makeSpan = () => ({ spanContext: () => api.INVALID_SPAN_CONTEXT, isRecording: () => true, ...Object.fromEntries(['setAttribute', 'setAttributes', 'setStatus', 'updateName', 'addEvent', 'recordException', 'end'].map((m) => [m, method(m)])) });
    const span = bound({ getTracer: () => ({ startSpan: makeSpan }) }, fakeMeters(), library)();
    span.end();
    calls.length = 0;
    span.recordException('x');
    span.setStatus({ code: api.SpanStatusCode.ERROR, message: 'x' });
    assert.deepEqual(calls, [], library);
  }
});

test('SV8: the connect spans of pg have no point', () => {
  const meters = fakeMeters();
  bound(new TracerProvider(), meters, 'pg');
  for (const name of ['pg.connect', 'pg-pool.connect']) pgChild.tracer.startSpan(name, { attributes: { 'db.system.name': 'postgresql' } }).end();
  assert.deepEqual(meters.points, []);
});

test('SV8: labels without a value are left out', () => {
  const meters = fakeMeters();
  bound(new TracerProvider(), meters);
  mysqlChild.tracer.startSpan('SELECT', { attributes: { 'db.system.name': 'mysql', 'db.namespace': undefined, 'server.address': undefined } }).end();
  assert.deepEqual(meters.points[0].attributes, { 'db.system.name': 'mysql', 'db.system': 'mysql' });
});

test('SV8: the error labels come from the driver\'s error, not from what a span processor writes on the span', () => {
  const processor = {
    onStart(span) {
      span.setAttributes({ 'error.type': 'app', 'db.response.status_code': 'app', 'db.namespace': 'app' });
      this.span = span;
    },
    onEnd() {},
    forceFlush: async () => undefined,
    shutdown: async () => undefined,
  };
  const meters = fakeMeters();
  const start = bound(new TracerProvider({ spanProcessors: [processor] }), meters);
  // A query that worked, on a span the application marked failed and ended itself.
  const ok = start();
  processor.span.setStatus({ code: api.SpanStatusCode.ERROR });
  processor.span.end();
  assert.equal(meters.points.length, 0, 'the query is still running');
  ok.end();
  // Failed ones, as upstream ends them: with the held error, and the event form without it.
  const seam = { _patchCallbackQuery: (endSpan) => endSpan };
  holdMysql2Errors(seam);
  for (const err of [{ errno: 1062, sqlState: '23000', message: 'x' }, { errno: -111, syscall: 'connect', message: 'x' }]) {
    const span = start();
    seam._patchCallbackQuery(() => {
      span.setStatus({ code: api.SpanStatusCode.ERROR, message: err.message });
      span.end();
    })(err);
  }
  const events = start();
  events.setStatus({ code: api.SpanStatusCode.ERROR, message: 'x' });
  events.end();
  assert.deepEqual(meters.points.map((p) => [p.attributes['db.namespace'], p.attributes['error.type'], p.attributes['db.response.status_code']]), [
    ['d', undefined, undefined],
    ['d', '1062', '1062'],
    ['d', '_OTHER', undefined],
    ['d', '_OTHER', undefined],
  ]);
});

test('SV8: a no-op span the application\'s provider shares collects nothing; every call has its point (20 000 calls)', () => {
  for (const library of ['mysql2', 'pg']) {
    const shared = api.trace.wrapSpanContext(api.INVALID_SPAN_CONTEXT);
    const before = Object.getOwnPropertyNames(shared);
    const meters = fakeMeters();
    const start = bound({ getTracer: () => ({ startSpan: () => shared }) }, meters, library);
    for (let i = 0; i < 20_000; i++) {
      const span = start();
      span.setStatus({ code: api.SpanStatusCode.ERROR, message: 'x' });
      span.end();
    }
    assert.equal(meters.points.length, 20_000);
    assert.deepEqual(Object.getOwnPropertyNames(shared), before);
  }
});

test('SV8: a point that cannot be recorded never reaches the query; each error type is reported once, a bounded number of them', () => {
  let failure = new TypeError('bound-secret');
  const meters = fakeMeters(() => {
    throw failure;
  });
  const exporter = new InMemorySpanExporter();
  const start = bound(new TracerProvider({ spanProcessors: [new SimpleSpanProcessor({ exporter })] }), meters);
  const run = () => {
    start().end();
    return lines.filter((l) => l.includes(METRIC)).length;
  };
  assert.equal(run(), 1);
  assert.equal(run(), 1, 'once per type');
  failure = new RangeError('bound-secret');
  assert.equal(run(), 2, 'another loss is not hidden by the first');
  assert.match(lines[0], /mysql2 query could not be recorded.*reason=TypeError/);
  assert.ok(!lines.join().includes('bound-secret'));
  for (let i = 0; i < 200; i++) {
    failure = Object.assign(new Error('x'), { name: `E${i}` });
    start().end();
  }
  assert.equal(run(), 65, '64 types, then one line for the rest');
  assert.equal(exporter.getFinishedSpans().length, 204, 'every span still ended');
});

test('SV8: a meter bind that throws keeps the previous instrument', () => {
  const meters = fakeMeters();
  const start = bound(new TracerProvider(), meters);
  for (const broken of [{ getMeter: () => { throw new Error('bind boom'); } }, { getMeter: (scope) => (scope === 'StaffOps.OtelHelper.Sql' ? { createHistogram() { throw new Error('bind boom'); } } : meters.provider.getMeter(scope)) }]) {
    assert.throws(() => sqlInstrumentation({ pg: false }).setMeterProvider(broken), /bind boom/);
  }
  start().end();
  assert.equal(meters.points.length, 1);
});

test('SV8: spans and context of a second copy of @opentelemetry/api', () => {
  const file = require.resolve('@opentelemetry/api');
  const dir = `${path.sep}@opentelemetry${path.sep}api${path.sep}`;
  const cached = Object.fromEntries(Object.entries(require.cache).filter(([k]) => k.includes(dir)));
  for (const k of Object.keys(cached)) delete require.cache[k];
  let second;
  try {
    second = require(file);
  } finally {
    for (const k of Object.keys(require.cache)) if (k.includes(dir)) delete require.cache[k];
    Object.assign(require.cache, cached);
  }
  assert.notEqual(second.trace.wrapSpanContext, api.trace.wrapSpanContext);
  const spanContext = { traceId: '1'.repeat(32), spanId: '2'.repeat(16), traceFlags: 0 };
  const meters = fakeMeters();
  const start = bound({ getTracer: () => ({ startSpan: () => second.trace.wrapSpanContext(spanContext) }) }, meters);
  start().end();
  assert.deepEqual(second.trace.getSpanContext(meters.points[0].context), spanContext);
  assert.deepEqual(api.trace.getSpanContext(meters.points[0].context), spanContext);
});

// ── real MySQL and PostgreSQL ─────────────────────────────────────────

/** The duration series of a scrape: label text without the scope → count. */
async function series() {
  const out = new Map();
  for (const m of (await scrape(helper)).matchAll(/^db_client_operation_duration_seconds_count\{(.*)\} (\d+)/gm)) out.set(m[1].replace(/,otel_scope_.*$/, ''), Number(m[2]));
  return out;
}
const labels = (text) => Object.fromEntries([...text.matchAll(/(\w+)="([^"]*)"/g)].map((m) => [m[1], m[2]]));

/** Runs fn; the new points and the query spans ended by it, each as its error.type ('' without one). */
async function measure(exporter, fn) {
  const before = await series();
  exporter.reset();
  await fn();
  // The event forms end their span on the first row, a promise query before its callback.
  await new Promise((resolve) => setImmediate(resolve));
  const points = [];
  for (const [text, count] of await series()) for (let i = before.get(text) ?? 0; i < count; i++) points.push(labels(text).error_type ?? '');
  const spans = exporter.getFinishedSpans().filter((s) => !s.name.includes('connect'));
  return { points, spans: spans.map((s) => s.attributes['error.type'] ?? '') };
}

const callback = (fn) => new Promise((resolve) => fn((err) => resolve(err)));
const settled = (promise) => promise.then(() => undefined, (err) => err);
const events = (command) => new Promise((resolve) => command.on('error', () => undefined).on('end', resolve));

test('SV8: one point per ended mysql2 query span, with the span\'s error.type, for every call form', dbOpts, async () => {
  const exporter = new InMemorySpanExporter();
  helper.setup({ instrumentations: [instrumentation], spanProcessors: [new SimpleSpanProcessor({ exporter })] });
  const conn = mysql.createConnection(MYSQL_URL);
  const pool = mysql.createPool(MYSQL_URL);
  const cluster = mysql.createPoolCluster();
  const multi = mysql.createPool({ uri: MYSQL_URL, multipleStatements: true });
  cluster.add('A', MYSQL_URL);
  const refused = { host: '127.0.0.1', port: 1, user: 'u', database: 'd' };
  const dead = mysql.createConnection(refused);
  dead.on('error', () => undefined);
  const deadPool = mysql.createPool(refused);
  const failsLate = 'SELECT v, IF(v = 2, (SELECT 1 UNION SELECT 2), 0) AS x FROM (SELECT 1 AS v UNION ALL SELECT 2) AS t';
  const cases = [
    ['callback query', () => callback((cb) => conn.query('SELECT 1', cb)), ['']],
    ['callback query with values', () => callback((cb) => conn.query('SELECT ?', [1], cb)), ['']],
    ['callback execute', () => callback((cb) => conn.execute('SELECT ?', [1], cb)), ['']],
    ['promise query', () => conn.promise().query('SELECT 1 UNION SELECT 2'), ['']],
    ['promise execute', () => conn.promise().execute('SELECT ?', [1]), ['']],
    ['pool query', () => callback((cb) => pool.query('SELECT 1', cb)), ['']],
    ['pool execute', () => callback((cb) => pool.execute('SELECT ?', [1], cb)), ['']],
    ['promise pool query', () => pool.promise().query('SELECT 1'), ['']],
    ['promise pool execute', () => pool.promise().execute('SELECT ?', [1]), ['']],
    ['cluster query', () => callback((cb) => cluster.of('*').query('SELECT 1', cb)), ['']],
    ['cluster execute', () => callback((cb) => cluster.of('*').execute('SELECT ?', [1], cb)), ['']],
    ['event form, rows', () => events(conn.query('SELECT 1 UNION SELECT 2')), ['']],
    ['event form, execute', () => events(conn.execute('SELECT 1')), ['']],
    ['event form, pool', () => events(pool.query('SELECT 1')), ['']],
    ['stream()', () => events(conn.query('SELECT 1 UNION SELECT 2').stream().resume()), ['']],
    ['callback query fails', () => callback((cb) => conn.query('SELEC 1', cb)), ['1064']],
    ['promise query fails', () => settled(conn.promise().query('SELECT * FROM no_such_table')), ['1146']],
    ['execute fails', () => callback((cb) => conn.execute('SELEC ?', [1], cb)), ['1064']],
    ['pool query fails', () => settled(pool.promise().query('SELEC 1')), ['1064']],
    ['callback query fails after a row', () => callback((cb) => conn.query(failsLate, cb)), ['1242']],
    ['pool query, a later statement fails', () => settled(multi.promise().query('DO 1; SELEC 1')), ['1064']],
    ['event form fails', () => events(conn.query('SELEC 1')), ['_OTHER']],
    ['refused connection', () => callback((cb) => dead.query('SELECT 1', cb)), ['_OTHER']],
    // Upstream's gaps, documented in HOW-TO: no query span (so no point), or a span ended as a success.
    // No query is sent; the helper's span and point (specs/semconv-v1.45 SV12, Q17), was none.
    ['refused pool: no query is sent', () => callback((cb) => deadPool.query('SELECT 1', cb)), ['_OTHER']],
    ['event form, no row: the span never ends', () => events(conn.query('SELECT 1 FROM DUAL WHERE 1 = 0')), []],
    ['event form with values: the span never ends', () => events(conn.query('SELECT ?', [1])), []],
    ['execute throws before sending: the span never ends', () => assert.throws(() => conn.execute('SELECT ?', [undefined], () => undefined)), []],
    ['event form, failure after the first row', () => events(conn.query(failsLate)), ['']],
  ];
  const got = [];
  try {
    for (const [name, run] of cases) got.push([name, await measure(exporter, run)]);
  } finally {
    conn.destroy();
    pool.end();
    cluster.end();
    deadPool.end();
    multi.end();
  }
  assert.deepEqual(got, cases.map(([name, , types]) => [name, { points: types, spans: types }]));
});

test('SV8: one point per ended pg query span, with the span\'s error.type, for every call form', dbOpts, async () => {
  const exporter = new InMemorySpanExporter();
  helper.setup({ instrumentations: [instrumentation], spanProcessors: [new SimpleSpanProcessor({ exporter })] });
  const client = new pg.Client({ connectionString: PG_URL });
  const ended = new pg.Client({ connectionString: PG_URL });
  const slow = new pg.Client({ connectionString: PG_URL, query_timeout: 50 });
  const pool = new pg.Pool({ connectionString: PG_URL });
  const deadPool = new pg.Pool({ host: '127.0.0.1', port: 1 });
  for (const c of [client, ended, slow]) await c.connect();
  await ended.end();
  const rejecting = { getTypeParser: () => (value) => { throw new Error(`cannot convert ${value}`); } };
  const cases = [
    ['callback', () => callback((cb) => client.query('SELECT 1', cb)), ['']],
    ['callback with values', () => callback((cb) => client.query('SELECT $1::int', [1], cb)), ['']],
    ['callback in the config', () => callback((cb) => client.query({ text: 'SELECT 1', callback: cb })), ['']],
    ['promise', () => client.query('SELECT $1::int', [1]), ['']],
    ['prepared', () => client.query({ name: 'p', text: 'SELECT $1::int', values: [1] }), ['']],
    ['pool callback', () => callback((cb) => pool.query('SELECT 1', cb)), ['']],
    ['pool promise', () => pool.query('SELECT 1'), ['']],
    ['callback fails', () => callback((cb) => client.query('SELEC 1', cb)), ['42601']],
    ['promise fails', () => settled(client.query('SELEC 1')), ['42601']],
    ['pool promise fails', () => settled(pool.query('SELECT * FROM no_such_table')), ['42P01']],
    ['callback after end()', () => callback((cb) => ended.query('SELECT 1', cb)), ['_OTHER']],
    ['promise after end()', () => settled(ended.query('SELECT 1')), ['_OTHER']],
    ['query() throws', () => assert.throws(() => client.query(undefined)), ['_OTHER']],
    ['query_timeout', () => settled(slow.query('SELECT pg_sleep(0.2)')), ['_OTHER']],
    ['a type parser throws, callback', () => callback((cb) => client.query({ text: 'SELECT 1', types: rejecting }, cb)), ['']],
    ['a type parser throws, promise', () => settled(client.query({ text: 'SELECT $1::int', values: [1], types: rejecting })), ['']],
    ['a type parser throws, a later statement fails', () => settled(client.query({ text: 'SELECT 1; SELECT 1/0', types: rejecting })), ['_OTHER']],
    // Upstream's gaps, documented in HOW-TO: no query span ends, so there is no point.
    ['refused pool: no query is sent', () => settled(deadPool.query('SELECT 1')), []],
    ['event form: the span never ends', () => new Promise((resolve) => client.query(new pg.Query('SELECT 1')).on('end', resolve)), []],
  ];
  const got = [];
  try {
    for (const [name, run] of cases) got.push([name, await measure(exporter, run)]);
  } finally {
    await client.end();
    await slow.end().catch(() => undefined);
    await pool.end();
  }
  assert.deepEqual(got, cases.map(([name, , types]) => [name, { points: types, spans: types }]));
});

test('SV8: pg\'s points have the labels instrumentation-pg gives a successful query, and both drivers the same labels and buckets', dbOpts, async () => {
  helper.setup({ instrumentations: [instrumentation] });
  // What instrumentation-pg records on its muted instrument.
  const muted = pgChild._operationDuration;
  const upstream = [];
  pgChild._operationDuration = { record: (_value, attributes) => upstream.push(attributes) };
  const client = new pg.Client({ connectionString: PG_URL });
  await client.connect();
  const conn = mysql.createConnection(MYSQL_URL);
  try {
    for (const c of [client, conn]) {
      await callback((cb) => c.query('SELECT 1', cb));
      await callback((cb) => c.query('SELEC 1', cb));
    }
  } finally {
    pgChild._operationDuration = muted;
    await client.end();
    conn.destroy();
  }
  const all = [...(await series()).keys()].map(labels);
  const of = (system, failed) => all.filter((l) => l.db_system_name === system && (l.error_type !== undefined) === failed);
  for (const system of ['postgresql', 'mysql']) for (const failed of [false, true]) assert.equal(of(system, failed).length, 1, `${system} ${failed}`);
  // db.operation.name (the first word of the text) is not a label (owner ruling R1, 2026-12-01).
  const asLabels = Object.fromEntries(Object.entries({ ...upstream[0], 'db.system': 'postgresql' }).filter(([k]) => k !== 'db.operation.name').map(([k, v]) => [k.replaceAll('.', '_'), String(v)]));
  assert.deepEqual(of('postgresql', false)[0], asLabels);
  for (const [system, rawUrl, port, code] of [['postgresql', PG_URL, '5432', '42601'], ['mysql', MYSQL_URL, '3306', '1064']]) {
    const url = new URL(rawUrl);
    const common = { db_namespace: url.pathname.slice(1), db_system: system, db_system_name: system, server_address: url.hostname, server_port: url.port || port };
    assert.deepEqual(of(system, false)[0], common);
    assert.deepEqual(of(system, true)[0], { ...common, db_response_status_code: code, error_type: code });
  }
  const text = await scrape(helper);
  const bounds = (system) => [...text.matchAll(/^db_client_operation_duration_seconds_bucket\{(.*),le="([^"]+)"\}/gm)].filter((m) => m[1].includes(`db_system_name="${system}"`) && !m[1].includes('error_type')).map((m) => m[2]);
  for (const system of ['postgresql', 'mysql']) assert.deepEqual(bounds(system), ['0.001', '0.005', '0.01', '0.05', '0.1', '0.5', '1', '5', '10', '+Inf']);
});

test('SV8: a disabled-metrics pattern drops the points of both drivers', dbOpts, async () => {
  for (const [pattern, exported] of [['db.client.connection.*', true], [METRIC, false], ['db.client.*', false]]) {
    process.env.OTEL_HELPER_DISABLED_METRICS = pattern;
    helper.setup({ instrumentations: [instrumentation] });
    const conn = mysql.createConnection(MYSQL_URL);
    await callback((cb) => conn.query('SELECT 1', cb));
    conn.destroy();
    const client = new pg.Client({ connectionString: PG_URL });
    await client.connect();
    await client.query('SELECT 1');
    await client.end();
    assert.equal((await series()).size, exported ? 2 : 0, pattern);
    await helper.shutdown();
  }
});

test('SV8: what happens to the points when traces, the provider, metrics or the SDK are off, for both drivers; every query works', dbOpts, () => {
  const CALLS = 3000;
  const modes = [
    ['default', {}, { spans: 2 * CALLS, points: CALLS }],
    ['unsampled', { OTEL_TRACES_SAMPLER: 'always_off' }, { spans: 0, points: CALLS }],
    ['traces off', { OTEL_TRACES_EXPORTER: 'none' }, { points: CALLS }],
    ['the application\'s no-op provider', { NOOP_PROVIDER: '1' }, { spans: 0, points: CALLS }],
    ['metrics off', { OTEL_METRICS_EXPORTER: 'none' }, { spans: 2 * CALLS, points: 0 }],
    ['SDK disabled', { OTEL_SDK_DISABLED: 'true' }, { spans: 0, points: 0 }],
  ];
  for (const [name, env, expected] of modes) {
    const run = spawnSync(process.execPath, [path.join(__dirname, 'fixtures', 'duration-modes.cjs')], { env: { ...process.env, ...env, CALLS: String(CALLS) }, encoding: 'utf8', timeout: 120_000 });
    assert.equal(run.status, 0, `${name}: ${run.stderr}`);
    const out = JSON.parse(/^RESULT (.*)$/m.exec(run.stdout)[1]);
    assert.deepEqual(out.rows, { mysql: CALLS, postgresql: CALLS }, name);
    assert.deepEqual(out.failed, ['42601', 1064], name);
    assert.deepEqual(out.points, { mysql: expected.points, postgresql: expected.points }, name);
    assert.deepEqual(out.errors.sort(), expected.points === 0 ? [] : ['1064:1', '42601:1'], name);
    if (expected.spans !== undefined) assert.equal(out.spans, expected.spans, name);
    assert.equal(out.sharedUnchanged, true, name);
  }
});

test('owner ruling 2026-12-08: a row value typeCast rejects is no database failure (mysql2 callback, promise, execute, pool)', dbOpts, async () => {
  const exporter = new InMemorySpanExporter();
  helper.setup({ instrumentations: [instrumentation], spanProcessors: [new SimpleSpanProcessor({ exporter })] });
  const written = [];
  const write = process.stdout.write;
  // Only the records: the test runner reports on the same stream.
  process.stdout.write = (chunk, ...rest) => (typeof chunk === 'string' && chunk.startsWith('{"time":') ? written.push(chunk) > 0 : write(chunk, ...rest));
  const sql = "SELECT 'row-secret' AS v UNION ALL SELECT 'b'";
  const rejected = (field) => {
    throw new Error(`cannot convert ${field.string()}`);
  };
  const calls = [
    (c) => callback((cb) => c.query({ sql, typeCast: rejected }, cb)),
    (c) => callback((cb) => c.execute({ sql, typeCast: rejected }, cb)),
    (c) => settled(c.promise().query({ sql, typeCast: rejected })),
    (c) => settled(c.promise().execute({ sql, typeCast: rejected })),
  ];
  const got = [];
  const errors = [];
  try {
    for (const create of [mysql.createConnection, mysql.createPool]) {
      for (const call of calls) {
        // mysql2 closes the connection after such an error: one for each call.
        const client = create(MYSQL_URL);
        client.on('error', () => undefined);
        got.push(await measure(exporter, async () => errors.push((await call(client)).message)));
        if (create === mysql.createPool) client.end();
        else client.destroy();
        assert.equal(exporter.getFinishedSpans()[0].status.code, api.SpanStatusCode.UNSET);
      }
    }
  } finally {
    process.stdout.write = write;
  }
  assert.deepEqual(errors, Array.from({ length: 8 }, () => 'cannot convert row-secret'), 'the application gets its error');
  assert.deepEqual(got, Array.from({ length: 8 }, () => ({ points: [''], spans: [''] })));
  assert.deepEqual(written, [], 'no failure record');
});
