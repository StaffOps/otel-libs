'use strict';
// specs/semconv-v1.45 SM15 (design SV-D12): database spans, duration points and
// failure records per API call of pg and mysql2, against the databases of
// testing/docker-compose.yml (SQL_TEST_POSTGRES / SQL_TEST_MYSQL; skipped, or
// failed with SQL_TEST_REQUIRE=1, when unset). Measured 2026-12-09.
const test = require('node:test');
const assert = require('node:assert/strict');
const net = require('node:net');
const { trace, SpanKind } = require('@opentelemetry/api');
const { InMemorySpanExporter, SimpleSpanProcessor } = require('@opentelemetry/sdk-trace');
const helper = require('@staffops/otel-helper');
const testing = require('@staffops/otel-helper/testing');
const { sqlInstrumentation } = require('@staffops/otel-helper-sql');

const PG_URL = process.env.SQL_TEST_POSTGRES;
const MYSQL_URL = process.env.SQL_TEST_MYSQL;
const REQUIRE = process.env.SQL_TEST_REQUIRE === '1';
const pgOpts = { skip: PG_URL === undefined && !REQUIRE ? 'SQL_TEST_POSTGRES unset' : false };
const mysqlOpts = { skip: MYSQL_URL === undefined && !REQUIRE ? 'SQL_TEST_MYSQL unset' : false };

const instrumentation = sqlInstrumentation();
const pg = require('pg');
const mysql = require('mysql2');

let exporter;
let saved;
test.beforeEach(() => {
  saved = { ...process.env };
  for (const k of Object.keys(process.env)) if (k.startsWith('OTEL_')) delete process.env[k];
  process.env.OTEL_SERVICE_NAME = 'svc';
  process.env.OTEL_RESOURCE_ATTRIBUTES = 'deployment.environment.name=DEV';
  process.env.OTEL_HELPER_METRICS_PORT = '0';
  testing.reset();
  testing.setDiagnosticSink(() => undefined);
  exporter = new InMemorySpanExporter();
  helper.setup({ instrumentations: [instrumentation], spanProcessors: [new SimpleSpanProcessor({ exporter })] });
});
test.afterEach(async () => {
  await helper.shutdown().catch(() => undefined);
  testing.reset();
  for (const k of Object.keys(process.env)) if (!(k in saved)) delete process.env[k];
  Object.assign(process.env, saved);
});

/** A local port nothing listens on. */
async function refusedPort() {
  const server = net.createServer();
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  const { port } = server.address();
  await new Promise((resolve) => server.close(resolve));
  return port;
}

function withPort(url, port) {
  const u = new URL(url);
  u.hostname = '127.0.0.1';
  u.port = String(port);
  return u.toString();
}

/** The duration points so far (sum of every series' count), from the Prometheus fallback. */
function points() {
  const handler = helper.metricsHandler();
  return new Promise((resolve) => {
    const chunks = [];
    const res = {
      statusCode: 200, headersSent: false, setHeader() {}, getHeader() {}, removeHeader() {},
      writeHead(status) { this.statusCode = status; return this; },
      write(chunk) { chunks.push(String(chunk)); return true; },
      end(chunk) {
        if (chunk !== undefined && typeof chunk !== 'function') chunks.push(String(chunk));
        const lines = chunks.join('').split('\n').filter((l) => l.startsWith('db_client_operation_duration_seconds_count{'));
        resolve(lines.reduce((n, l) => n + Number(l.split(' ').pop()), 0));
        return this;
      },
    };
    handler({ method: 'GET', url: '/metrics', headers: {} }, res);
  });
}

/** Runs one call inside a parent span with stdout captured: its CLIENT spans, records and points. */
async function measure(label, call) {
  const chunks = [];
  const original = process.stdout.write;
  const before = await points();
  exporter.reset();
  let parent;
  let error;
  // Only the helper's records: the test runner's own output (its events) still goes through.
  process.stdout.write = (chunk, ...rest) => {
    if (typeof chunk === 'string' && chunk.startsWith('{"time":')) {
      chunks.push(chunk);
      return true;
    }
    return original.call(process.stdout, chunk, ...rest);
  };
  try {
    await trace.getTracer('app').startActiveSpan('parent', async (span) => {
      parent = span;
      try {
        await call();
      } catch (err) {
        error = err;
      } finally {
        span.end();
      }
    });
  } finally {
    process.stdout.write = original;
  }
  const records = chunks.flatMap((c) => c.split('\n')).filter((l) => l.startsWith('{"time":')).map((l) => JSON.parse(l)).filter((l) => l.logger === 'otel-helper');
  const spans = exporter.getFinishedSpans().filter((s) => s.kind === SpanKind.CLIENT);
  const result = {
    names: spans.map((s) => s.name.split(' ')[0]),
    failed: spans.filter((s) => s.status.code === 2).length,
    records: records.length,
    points: (await points()) - before,
    error,
    spans,
    recordList: records,
    parent: parent.spanContext(),
  };
  process.stderr.write(`SV12TABLE|${label}|spans=${result.names.length} ${JSON.stringify(result.names)}|failed=${result.failed}|records=${result.records}|points=${result.points}\n`);
  return result;
}

/** Assertions that run to the end of a test, so one run measures every case (thrown together at the end). */
function soft() {
  const failures = [];
  const check = (fn) => {
    try {
      fn();
    } catch (err) {
      failures.push(err);
    }
  };
  check.done = () => {
    if (failures.length > 0) throw new AggregateError(failures, failures.map((e) => e.message).join('\n'));
  };
  return check;
}

function sameCall(result) {
  for (const s of result.spans) assert.equal(s.parentSpanContext?.spanId ?? s.parentSpanId, result.parent.spanId, `${s.name}: a child of the caller`);
  for (const r of result.recordList) {
    assert.equal(r.trace_id, result.parent.traceId);
    assert.ok(result.spans.some((s) => s.spanContext().spanId === r.span_id), 'the record names an exported span');
  }
}

test('SV12 pg: a successful connect, pool checkout or query exports only the query span', pgOpts, async () => {
  const check = soft();
  const client = new pg.Client({ connectionString: PG_URL });
  let r = await measure('node pg|client.connect()', () => client.connect());
  check(() => assert.deepEqual([r.names, r.failed, r.records, r.points], [[], 0, 0, 0]));
  r = await measure('node pg|client.query() success', () => client.query('SELECT 1'));
  check(() => assert.deepEqual([r.names, r.failed, r.records, r.points], [['SELECT'], 0, 0, 1]));
  check(() => sameCall(r));
  await client.end();
  const pool = new pg.Pool({ connectionString: PG_URL, max: 1 });
  try {
    r = await measure('node pg|pool.query() first (new client)', () => pool.query('SELECT 1'));
    check(() => assert.deepEqual([r.names, r.failed, r.records, r.points], [['SELECT'], 0, 0, 1]));
    check(() => sameCall(r));
    r = await measure('node pg|pool.query() warm', () => pool.query('SELECT 1'));
    check(() => assert.deepEqual([r.names, r.failed, r.records, r.points], [['SELECT'], 0, 0, 1]));
    r = await measure('node pg|pool.connect() + query + release', async () => {
      const c = await pool.connect();
      try {
        await c.query('SELECT 1');
      } finally {
        c.release();
      }
    });
    check(() => assert.deepEqual([r.names, r.failed, r.records, r.points], [['SELECT'], 0, 0, 1]));
    r = await measure('node pg|pool.query() failed statement', () => pool.query('SELECT * FROM sm15_no_such_table'));
    check(() => assert.ok(r.error));
    check(() => assert.deepEqual([r.names, r.failed, r.records, r.points], [['SELECT'], 1, 1, 1]));
    check(() => sameCall(r));
  } finally {
    await pool.end();
  }
  check.done();
});

test('SV12 pg: a failed connect keeps one ERROR span and one record (never hidden), client, pool promise and pool callback', pgOpts, async () => {
  const check = soft();
  const refused = withPort(PG_URL, await refusedPort());
  const cases = [
    ['client.connect() refused', () => new pg.Client({ connectionString: refused }).connect()],
    ['pool.query() refused', async () => {
      const pool = new pg.Pool({ connectionString: refused });
      try {
        await pool.query('SELECT 1');
      } finally {
        await pool.end();
      }
    }],
    ['pool.connect(callback) refused', async () => {
      const pool = new pg.Pool({ connectionString: refused });
      try {
        await new Promise((resolve, reject) => pool.connect((err, client, release) => {
          if (client) release();
          if (err) reject(err);
          else resolve();
        }));
      } finally {
        await pool.end();
      }
    }],
  ];
  for (const [label, call] of cases) {
    const r = await measure(`node pg|${label}`, call);
    check(() => assert.ok(r.error, label));
    check(() => assert.equal(r.names.length, 1, `${label}: ${r.names}`));
    check(() => assert.match(r.names[0], /^pg(-pool)?\.connect$/));
    check(() => assert.deepEqual([r.failed, r.records, r.points], [1, 1, 0], label));
    const [span] = r.spans;
    check(() => assert.ok(span.attributes['error.type'], `${label}: error.type`));
    check(() => assert.equal(span.attributes['db.system.name'], 'postgresql'));
    check(() => assert.deepEqual(span.events.map((e) => [e.name, Object.keys(e.attributes)]), [['exception', ['exception.type']]]));
    check(() => sameCall(r));
  }
  // A database the server refuses after the connection is made: the server's code.
  const bad = new URL(PG_URL);
  bad.pathname = '/sm15_no_such_database';
  const r = await measure('node pg|client.connect() unknown database', () => new pg.Client({ connectionString: bad.toString() }).connect());
  check(() => assert.deepEqual([r.names, r.failed, r.records], [['pg.connect'], 1, 1]));
  check(() => assert.equal(r.spans[0].attributes['error.type'], '3D000'));
  check.done();
});

test('SV12 pg: the rule is keyed on the helper\'s pg tracer, not on a span name', pgOpts, async () => {
  const r = await measure('node app|own pg.connect span', async () => {
    trace.getTracer('app').startSpan('pg.connect', { kind: SpanKind.CLIENT, attributes: { 'db.system.name': 'postgresql' } }).end();
  });
  assert.deepEqual(r.names, ['pg.connect']);
});

test('SV12 mysql2: one span per query; connect, failed statement and refused connection', mysqlOpts, async () => {
  const connection = mysql.createConnection(MYSQL_URL);
  let r = await measure('node mysql2|connection.query() first (connects)', () => connection.promise().query('SELECT 1'));
  assert.deepEqual([r.names, r.failed, r.records, r.points], [['SELECT'], 0, 0, 1]);
  sameCall(r);
  r = await measure('node mysql2|connection.query() failed statement', () => connection.promise().query('SELECT * FROM sm15_no_such_table'));
  assert.deepEqual([r.names, r.failed, r.records, r.points], [['SELECT'], 1, 1, 1]);
  sameCall(r);
  r = await measure('node mysql2|connection.execute() (prepare + execute)', () => connection.promise().execute('SELECT ?', [1]));
  assert.deepEqual([r.names, r.failed, r.records, r.points], [['SELECT'], 0, 0, 1]);
  await connection.promise().end();
  const pool = mysql.createPool({ uri: MYSQL_URL, connectionLimit: 1 });
  r = await measure('node mysql2|pool.query() first', () => pool.promise().query('SELECT 1'));
  assert.deepEqual([r.names, r.failed, r.records, r.points], [['SELECT'], 0, 0, 1]);
  r = await measure('node mysql2|pool.query() warm', () => pool.promise().query('SELECT 1'));
  assert.deepEqual([r.names, r.failed, r.records, r.points], [['SELECT'], 0, 0, 1]);
  await pool.promise().end();

  const refused = withPort(MYSQL_URL, await refusedPort());
  const lone = mysql.createConnection(refused);
  lone.on('error', () => undefined);
  r = await measure('node mysql2|connection.query() refused', () => lone.promise().query('SELECT 1'));
  lone.destroy();
  assert.ok(r.error);
  process.stderr.write(`SV12NOTE|mysql2 connection refused|${JSON.stringify(r.spans.map((s) => [s.name, s.status.code, s.attributes['error.type']]))}\n`);
  const refusedPool = mysql.createPool({ uri: refused, connectionLimit: 1 });
  r = await measure('node mysql2|pool.query() refused', () => refusedPool.promise().query('SELECT 1'));
  assert.ok(r.error);
  await refusedPool.promise().end().catch(() => undefined);
});

async function resetup(env) {
  await helper.shutdown().catch(() => undefined);
  testing.reset();
  testing.setDiagnosticSink(() => undefined);
  Object.assign(process.env, env);
  exporter = new InMemorySpanExporter();
  helper.setup({ instrumentations: [instrumentation], spanProcessors: [new SimpleSpanProcessor({ exporter })] });
}

test('SV12 mysql2 (Q17): a pool query that gets no connection has one helper ERROR span, one record and one point; sampled and unsampled', mysqlOpts, async () => {
  const refused = withPort(MYSQL_URL, await refusedPort());
  const forms = [
    ['pool.query() promise', (pool) => pool.promise().query('SELECT * FROM sm15_orders WHERE id = ?', [1])],
    ['pool.query() callback', (pool) => new Promise((resolve, reject) => pool.query('SELECT * FROM sm15_orders WHERE id = ?', [1], (err) => (err ? reject(err) : resolve())))],
    ['pool.execute() promise', (pool) => pool.promise().execute('SELECT * FROM sm15_orders WHERE id = ?', [1])],
  ];
  for (const sampled of [true, false]) {
    if (!sampled) await resetup({ OTEL_TRACES_SAMPLER: 'always_off' });
    for (const [label, call] of forms) {
      const pool = mysql.createPool({ uri: refused, connectionLimit: 1 });
      const r = await measure(`node mysql2|${label} refused sampled=${sampled}`, () => call(pool));
      await pool.promise().end().catch(() => undefined);
      assert.ok(r.error, label);
      // Before (SM15 round 1): 0 spans, 0 records, 0 points.
      assert.deepEqual([r.names, r.failed, r.records, r.points], sampled ? [['SELECT'], 1, 1, 1] : [[], 0, 1, 1], label);
      assert.equal(r.recordList[0]['db.system.name'], 'mysql', label);
      if (!sampled) continue;
      const [span] = r.spans;
      assert.equal(span.name, 'SELECT sm15_orders');
      assert.equal(span.attributes['db.system.name'], 'mysql');
      assert.equal(span.attributes['error.type'], '_OTHER');
      assert.equal(span.attributes['server.address'], '127.0.0.1');
      assert.equal(typeof span.attributes['server.port'], 'number');
      assert.equal(span.attributes['db.query.text'], 'SELECT * FROM sm15_orders WHERE id = ?');
      assert.deepEqual(span.events.map((e) => [e.name, Object.keys(e.attributes)]), [['exception', ['exception.type']]]);
      sameCall(r);
    }
  }
});

test('SV12 mysql2 (Q17): a pool that gets a connection keeps the one upstream span; getConnection of the application is not traced', mysqlOpts, async () => {
  const pool = mysql.createPool({ uri: MYSQL_URL, connectionLimit: 1 });
  try {
    let r = await measure('node mysql2|pool.query() failed statement', () => pool.promise().query('SELECT * FROM sm15_no_such_table'));
    assert.deepEqual([r.names, r.failed, r.records, r.points], [['SELECT'], 1, 1, 1]);
    r = await measure('node mysql2|pool.execute() success', () => pool.promise().execute('SELECT ?', [1]));
    assert.deepEqual([r.names, r.failed, r.records, r.points], [['SELECT'], 0, 0, 1]);
  } finally {
    await pool.promise().end();
  }
  const refusedPool = mysql.createPool({ uri: withPort(MYSQL_URL, await refusedPort()), connectionLimit: 1 });
  const r = await measure('node mysql2|pool.getConnection() refused (application)', () => refusedPool.promise().getConnection());
  await refusedPool.promise().end().catch(() => undefined);
  assert.ok(r.error);
  // Not a query: no span and no record (documented; the application gets the error).
  assert.deepEqual([r.names, r.records, r.points], [[], 0, 0]);
});

test('SV12 pg (review L2): a refused pool.query() unsampled has no span and one record with db.system.name', pgOpts, async () => {
  await resetup({ OTEL_TRACES_SAMPLER: 'always_off' });
  const pool = new pg.Pool({ connectionString: withPort(PG_URL, await refusedPort()) });
  const r = await measure('node pg|pool.query() refused unsampled', () => pool.query('SELECT 1'));
  await pool.end();
  assert.ok(r.error);
  assert.deepEqual([r.names, r.records, r.points], [[], 1, 0]);
  assert.equal(r.recordList[0]['db.system.name'], 'postgresql');
});

// The pending connect span itself (connect-spans.ts), on a recording fake tracer.
const { connectOnErrorTracerProvider, CONNECT_SPANS } = require('../dist/internal/connect-spans.js');
const { context: apiContext, SpanStatusCode, INVALID_SPAN_CONTEXT } = require('@opentelemetry/api');

function fakeProvider() {
  const started = [];
  const tracer = {
    startSpan(name, options, ctx) {
      const calls = [];
      const span = {
        name, options, parent: trace.getSpan(ctx)?.spanContext(), calls, // the parent as the SDK reads it, at start
        spanContext: () => ({ traceId: '1'.repeat(32), spanId: String(started.length + 1).padStart(16, '0'), traceFlags: 1 }),
        setAttribute: (...a) => (calls.push(['setAttribute', ...a]), span),
        setAttributes: (...a) => (calls.push(['setAttributes', ...a]), span),
        addEvent: (...a) => (calls.push(['addEvent', ...a]), span),
        addLink: (...a) => (calls.push(['addLink', ...a]), span),
        addLinks: (...a) => (calls.push(['addLinks', ...a]), span),
        setStatus: (...a) => (calls.push(['setStatus', ...a]), span),
        updateName: (...a) => (calls.push(['updateName', ...a]), span),
        recordException: (...a) => calls.push(['recordException', ...a]),
        end: (...a) => calls.push(['end', ...a]),
        isRecording: () => true,
      };
      started.push(span);
      return span;
    },
  };
  return { provider: connectOnErrorTracerProvider({ getTracer: () => tracer }), started };
}

test('SV12 pg connect spans: success starts nothing; a failure starts the real span with its start time, parent and attributes', () => {
  const { provider, started } = fakeProvider();
  const tracer = provider.getTracer('pg');
  const parent = trace.wrapSpanContext({ traceId: 'a'.repeat(32), spanId: 'b'.repeat(16), traceFlags: 1 });
  const ctx = trace.setSpan(apiContext.active(), parent);
  assert.deepEqual([...CONNECT_SPANS].sort(), ['pg-pool.connect', 'pg.connect']);

  const ok = tracer.startSpan('pg.connect', { kind: SpanKind.CLIENT, attributes: { 'db.system.name': 'postgresql' } }, ctx);
  assert.equal(ok.spanContext().spanId, 'b'.repeat(16), 'a span started inside has the caller as parent');
  assert.equal(ok.isRecording(), true);
  ok.setAttribute('k', 'v').setAttributes({ k2: 'v2' }).addEvent('e').addLink({ context: parent.spanContext() }).addLinks([]).updateName('x');
  ok.setStatus({ code: SpanStatusCode.OK });
  ok.end();
  assert.equal(ok.isRecording(), false);
  assert.equal(started.length, 0, 'SV12: no span for a connect that succeeded');

  const failed = tracer.startSpan('pg-pool.connect', { kind: SpanKind.CLIENT, attributes: { 'db.system.name': 'postgresql' } }, ctx);
  failed.setAttribute('server.port', 5432);
  failed.recordException('PostgreSQL error of type \'Error\' occurred (code: ECONNREFUSED)', 7);
  failed.setStatus({ code: SpanStatusCode.ERROR, message: 'connect ECONNREFUSED' });
  failed.setAttributes({ late: 1 });
  failed.addEvent('e2').updateName('renamed').addLink({ context: parent.spanContext() }).addLinks([]);
  failed.end(9);
  assert.equal(started.length, 1, 'SV12: the failure keeps its span');
  const [real] = started;
  assert.equal(real.name, 'pg-pool.connect');
  assert.deepEqual(real.parent, parent.spanContext());
  assert.equal(typeof real.options.startTime, 'number');
  assert.deepEqual(real.options.attributes, { 'db.system.name': 'postgresql', 'server.port': 5432 });
  assert.deepEqual(real.calls.map((c) => c[0]), ['recordException', 'setStatus', 'setAttributes', 'addEvent', 'updateName', 'addLink', 'addLinks', 'end']);
  assert.deepEqual(real.calls.at(-1), ['end', 9]);
  assert.equal(failed.spanContext().spanId, real.spanContext().spanId);
  assert.equal(failed.isRecording(), true);
  assert.equal(tracer.startSpan('pg.query:SELECT db', {}, ctx), started[1], 'other spans are started as they are');
});

test('SV12 pg connect spans: one failure, one span; another failure of the pool connect is still exported', () => {
  for (const [outerText, want] of [['same', 1], ['other', 2]]) {
    const { provider, started } = fakeProvider();
    const tracer = provider.getTracer('pg');
    const outer = tracer.startSpan('pg-pool.connect', { kind: SpanKind.CLIENT });
    assert.equal(outer.spanContext(), INVALID_SPAN_CONTEXT, 'no caller: no parent');
    const inner = tracer.startSpan('pg.connect', { kind: SpanKind.CLIENT }, trace.setSpan(apiContext.active(), outer));
    inner.recordException('same');
    inner.setStatus({ code: SpanStatusCode.ERROR });
    inner.end();
    outer.recordException(outerText);
    outer.setStatus({ code: SpanStatusCode.ERROR });
    outer.end();
    assert.deepEqual(started.map((s) => s.name), want === 1 ? ['pg.connect'] : ['pg.connect', 'pg-pool.connect'], outerText);
    // The pool span is pending: the inner span's parent context is the caller's (here none).
    assert.equal(started[0].parent, INVALID_SPAN_CONTEXT, outerText);
  }
  // An ERROR status without a recorded exception (a thrown non-Error) is exported.
  const { provider, started } = fakeProvider();
  const span = provider.getTracer('pg').startSpan('pg.connect', {});
  span.setStatus({ code: SpanStatusCode.ERROR });
  span.recordException(new Error('later'));
  span.end();
  assert.deepEqual(started[0].calls.map((c) => c[0]), ['setStatus', 'recordException', 'end']);
});

test('SV12 pg connect spans: a tracer that throws never reaches the call; the loss is reported once', () => {
  const lines = [];
  testing.reset();
  testing.setDiagnosticSink((line) => lines.push(line));
  const provider = connectOnErrorTracerProvider({ getTracer: () => ({ startSpan() { throw new TypeError('sm15-broken'); } }) });
  const span = provider.getTracer('pg').startSpan('pg.connect', {});
  assert.doesNotThrow(() => {
    span.recordException('x');
    span.setStatus({ code: SpanStatusCode.ERROR });
    span.end();
  });
  assert.equal(lines.filter((l) => l.includes('a failed pg connect has no span')).length, 1, lines.join('\n'));
  assert.ok(!lines.some((l) => l.includes('sm15-broken')), 'never the error text');
  testing.reset();
});

test('SV12 pg connect spans (review L3): a failure after the span ended is reported once, never a span', () => {
  const lines = [];
  testing.reset();
  testing.setDiagnosticSink((line) => lines.push(line));
  const { provider, started } = fakeProvider();
  const span = provider.getTracer('pg').startSpan('pg.connect', {});
  span.end();
  span.recordException('late');
  span.setStatus({ code: SpanStatusCode.ERROR });
  assert.equal(started.length, 0);
  assert.equal(lines.filter((l) => l.includes('reported a failure after it ended')).length, 1, lines.join('\n'));
  testing.reset();
});

test('SV12 pg connect spans (review L1): a child whose span could not be started does not stand for the pool connect', () => {
  testing.reset();
  testing.setDiagnosticSink(() => undefined);
  let calls = 0;
  const provider = connectOnErrorTracerProvider({
    getTracer: () => ({
      startSpan(name) {
        calls += 1;
        if (name === 'pg.connect') throw new TypeError('broken');
        return { name, setStatus() {}, recordException() {}, end() {}, spanContext: () => INVALID_SPAN_CONTEXT, isRecording: () => true };
      },
    }),
  });
  const tracer = provider.getTracer('pg');
  const outer = tracer.startSpan('pg-pool.connect', {});
  const inner = tracer.startSpan('pg.connect', {}, trace.setSpan(apiContext.active(), outer));
  inner.recordException('same');
  inner.end();
  outer.recordException('same');
  outer.setStatus({ code: SpanStatusCode.ERROR });
  outer.end();
  assert.equal(calls, 2, 'the pool connect is exported: its child exported nothing');
  testing.reset();
});
