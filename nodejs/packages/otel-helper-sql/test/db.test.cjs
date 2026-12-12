'use strict';
// @staffops/otel-helper-sql against real PostgreSQL and MySQL (task B10a,
// spec JS8): spans and measurements carry db.system.name and the legacy
// db.system (contract R10, design D-JS9), bound values and credentials are
// never recorded, pool metrics, a library loaded before setup(), and the ESM
// custom preload (design D-JS11, moved here from B9).
//
// Databases: SQL_TEST_POSTGRES / SQL_TEST_MYSQL connection URLs (throwaway
// credentials; testing/docker-compose.yml services sql-postgres, sql-mysql).
// Unset: these tests are skipped, loudly; with SQL_TEST_REQUIRE=1 (compose)
// a missing URL fails the suite instead.
const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const { InMemorySpanExporter, SimpleSpanProcessor } = require('@opentelemetry/sdk-trace');
const helper = require('@staffops/otel-helper');
const testing = require('@staffops/otel-helper/testing');
const { sqlInstrumentation } = require('@staffops/otel-helper-sql');

const PG_URL = process.env.SQL_TEST_POSTGRES;
const MYSQL_URL = process.env.SQL_TEST_MYSQL;
/** Expected `db.namespace` / `server.address` from a connection URL (dev L8). */
const target = (url) => (url === undefined ? {} : { db: new URL(url).pathname.slice(1), host: new URL(url).hostname });
const PG = target(PG_URL);
const MYSQL = target(MYSQL_URL);
const REQUIRE = process.env.SQL_TEST_REQUIRE === '1';
const PKG_DIR = path.resolve(__dirname, '..');
const FIXTURES = path.join(__dirname, 'fixtures');

// Failed queries write A36 records (logger otel-helper) on the stdout fallback;
// keep them out of the runner's output (captureRecords below still sees them).
const stdoutWrite = process.stdout.write.bind(process.stdout);
process.stdout.write = (chunk, ...rest) =>
  typeof chunk === 'string' && chunk.startsWith('{"time":') && chunk.includes('"logger":"otel-helper"') ? true : stdoutWrite(chunk, ...rest);

test('database URLs are configured (SQL_TEST_REQUIRE=1 makes them mandatory)', (t) => {
  if (!REQUIRE && (PG_URL === undefined || MYSQL_URL === undefined)) {
    t.skip('SQL_TEST_POSTGRES / SQL_TEST_MYSQL unset: database tests skipped (run node-tests in testing/docker-compose.yml)');
    return;
  }
  assert.ok(PG_URL, 'SQL_TEST_POSTGRES');
  assert.ok(MYSQL_URL, 'SQL_TEST_MYSQL');
});

// Pinned by the obs M1 test: instrumentation-pg 0.77 with two connectionString
// pools (max 3 and 2) after one query each — one series per pool name, the max
// summed, the connection counts shared across pools (one counter state).
const TWO_POOLS = [
  'db_client_connection_limit{db_client_connection_pool_name="unknown_host:unknown_port/unknown_database"} 5',
  'db_client_connection_count{db_client_connection_pool_name="unknown_host:unknown_port/unknown_database",db_client_connection_state="used"} 1',
  'db_client_connection_count{db_client_connection_pool_name="unknown_host:unknown_port/unknown_database",db_client_connection_state="idle"} 0',
  'db_client_connection_pending_requests{db_client_connection_pool_name="unknown_host:unknown_port/unknown_database"} 0',
];

// The D16 (A44) tests below also need these two URLs; nothing else (no OTLP endpoint: spans go to an in-memory exporter).
const pgOpts = { skip: PG_URL === undefined && !REQUIRE ? 'SQL_TEST_POSTGRES unset' : false };
const mysqlOpts = { skip: MYSQL_URL === undefined && !REQUIRE ? 'SQL_TEST_MYSQL unset' : false };

/** The password of a connection URL: asserted absent from every attribute value. */
function password(url) {
  return decodeURIComponent(new URL(url).password);
}

// One instance for the whole file: created before pg and mysql2 are loaded,
// as an app does (the contrib instrumentations are shared per process anyway).
const instrumentation = sqlInstrumentation();
const pg = require('pg');
const mysql = require('mysql2');
const mysqlPromise = require('mysql2/promise');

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

/** Calls the mounted /metrics handler (the Prometheus fallback: no OTLP endpoint). */
function scrape() {
  const handler = helper.metricsHandler();
  return new Promise((resolve) => {
    const chunks = [];
    const res = {
      statusCode: 200,
      headersSent: false,
      setHeader() {},
      getHeader() {},
      removeHeader() {},
      writeHead(status) {
        this.statusCode = status;
        return this;
      },
      write(chunk) {
        chunks.push(String(chunk));
        return true;
      },
      end(chunk) {
        if (chunk !== undefined && typeof chunk !== 'function') chunks.push(String(chunk));
        resolve(chunks.join(''));
        return this;
      },
    };
    handler({ method: 'GET', url: '/metrics', headers: {} }, res);
  });
}

/** Every attribute value, event attribute and status message of every finished span, as text. */
function allValues(spans) {
  return spans.flatMap((s) => [s.name, s.status.message ?? '', ...Object.values(s.attributes).map(String), ...s.events.flatMap((e) => Object.values(e.attributes ?? {}).map(String))]);
}

function assertNoSecrets(spans, url, values) {
  const text = allValues(spans);
  const secret = password(url);
  assert.ok(secret.length > 0);
  for (const v of text) {
    assert.ok(!v.includes(secret), `password in ${v}`);
    for (const bound of values) assert.ok(!v.includes(bound), `bound value ${bound} in ${v}`);
  }
}

test('pg: query spans carry db.system.name and db.system, the statement as written, no bound value or credential', pgOpts, async () => {
  const pool = new pg.Pool({ connectionString: PG_URL, max: 2 });
  try {
    await pool.query('SELECT $1::text AS v', ['bound-secret-1']);
    await pool.query({ text: 'SELECT $1::int + 1 AS n', values: [41] });
    const client = new pg.Client({ connectionString: PG_URL });
    await client.connect();
    await client.query('SELECT 2 AS two');
    await client.end();
  } finally {
    await pool.end();
  }
  const spans = exporter.getFinishedSpans();
  const queries = spans.filter((s) => s.attributes['db.query.text'] !== undefined);
  assert.deepEqual(
    queries.map((s) => s.attributes['db.query.text']),
    ['SELECT $1::text AS v', 'SELECT $1::int + 1 AS n', 'SELECT 2 AS two'],
  );
  // A57 (2026-12-01): named by db.query.summary (upstream: pg.query:SELECT <db>).
  assert.deepEqual(queries.map((s) => [s.name, s.attributes['db.query.summary']]), [['SELECT', 'SELECT'], ['SELECT', 'SELECT'], ['SELECT', 'SELECT']]);
  for (const s of spans) {
    assert.equal(s.attributes['db.system.name'], 'postgresql', s.name);
    assert.equal(s.attributes['db.system'], 'postgresql', s.name);
    // A30 (Q5, 2026-11-06): the legacy db.statement = db.query.text in the legacy-keys mode (pg sets it after start).
    assert.equal(s.attributes['db.statement'], s.attributes['db.query.text'], s.name);
    assert.equal(s.attributes['db.postgresql.values'], undefined, 'enhancedDatabaseReporting stays off');
  }
  assert.equal(queries[0].kind, 2 /* CLIENT */);
  assert.equal(queries[0].attributes['db.namespace'], PG.db);
  assert.equal(queries[0].attributes['server.address'], PG.host);
  assert.equal(queries[0].attributes['db.operation.name'], undefined, 'span attributes as upstream (operation on the metric only)');
  // SV12 (SM15): the pool's connect span is exported only when it fails.
  assert.ok(!spans.some((s) => s.name === 'pg-pool.connect' || s.name === 'pg.connect'), JSON.stringify(spans.map((s) => s.name)));
  assertNoSecrets(spans, PG_URL, ['bound-secret-1']);
});

test('pg: db.client.operation.duration and the pool metrics; the duration carries db.system too and no db.operation.name', pgOpts, async () => {
  const pool = new pg.Pool({ connectionString: PG_URL, max: 3 });
  try {
    await pool.query('SELECT 1');
    const text = await scrape();
    const duration = text.split('\n').find((l) => l.startsWith('db_client_operation_duration_seconds_count{'));
    assert.ok(duration, text);
    for (const label of ['db_system_name="postgresql"', 'db_system="postgresql"', `db_namespace="${PG.db}"`, `server_address="${PG.host}"`, 'server_port=']) {
      assert.ok(duration.includes(label), `${label} in ${duration}`);
    }
    // Owner ruling R1 (2026-12-01): no db.operation.name (instrumentation-pg's first word) on the metric.
    assert.ok(!duration.includes('db_operation_name='), duration);
    // Pool metrics (current semconv `db.client.connection.*`; Go: db.sql.connection.*, design D-JS14).
    for (const name of ['db_client_connection_count', 'db_client_connection_limit', 'db_client_connection_pending_requests']) {
      assert.match(text, new RegExp(`^${name}[_a-z]*\\{`, 'm'), name);
    }
    // Pool name from host:port/database in the Pool options; a connectionString
    // gives `unknown_host:unknown_port/unknown_database` (upstream getPoolName, D-JS14).
    assert.match(text, /^db_client_connection_limit\{[^}]*db_client_connection_pool_name="unknown_host:unknown_port\/unknown_database"[^}]*\} 3$/m);
    assert.match(text, /^db_client_connection_count\{[^}]*db_client_connection_state="used"/m);
  } finally {
    await pool.end();
  }
});

test('SV4 pg: the pool maximum is db.client.connection.limit; a disabled-metrics pattern on either name drops it', pgOpts, async () => {
  for (const [pattern, exported] of [['db.client.connection.none', true], ['db.client.connection.max', false], ['db.client.connection.limit', false]]) {
    await helper.shutdown();
    process.env.OTEL_HELPER_DISABLED_METRICS = pattern;
    helper.setup({ instrumentations: [instrumentation] });
    const pool = new pg.Pool({ connectionString: PG_URL, max: 4 });
    try {
      await pool.query('SELECT 1');
      const text = await scrape();
      assert.equal(/^db_client_connection_limit\{[^}]*\} 4$/m.test(text), exported, pattern);
      assert.ok(!text.includes('db_client_connection_max'), pattern);
      assert.match(text, /^db_client_connection_count\{/m, `the other pool metrics stay: ${pattern}`);
    } finally {
      await pool.end();
    }
  }
});

test('SV5 pg: db.client.operation.duration is in seconds with the v1.45 boundaries', pgOpts, async () => {
  const pool = new pg.Pool({ connectionString: PG_URL });
  try {
    await pool.query('SELECT 1');
    const bounds = [...(await scrape()).matchAll(/^db_client_operation_duration_seconds_bucket\{[^}]*le="([^"]+)"/gm)].map((m) => m[1]);
    assert.deepEqual(bounds, ['0.001', '0.005', '0.01', '0.05', '0.1', '0.5', '1', '5', '10', '+Inf']);
  } finally {
    await pool.end();
  }
});

test('pg: a failed query is an ERROR span with no bound value; error.type and db.response.status_code (SQLSTATE) on the metric', pgOpts, async () => {
  const pool = new pg.Pool({ connectionString: PG_URL });
  const client = new pg.Client({ connectionString: PG_URL });
  await client.connect();
  try {
    // pool.query uses the callback form internally; client.query without a callback the promise form.
    await assert.rejects(pool.query('SELECT * FROM no_such_table WHERE v = $1', ['bound-secret-2']));
    await assert.rejects(client.query('SELECT * FROM no_such_table WHERE w = $1', ['bound-secret-8']));
  } finally {
    await client.end();
    await pool.end();
  }
  const failed = exporter.getFinishedSpans().filter((s) => s.attributes['db.query.text'] !== undefined);
  assert.equal(failed.length, 2);
  for (const span of failed) assert.equal(span.status.code, 2 /* ERROR */);
  assertNoSecrets(exporter.getFinishedSpans(), PG_URL, ['bound-secret-2', 'bound-secret-8']);
  const counts = (await scrape()).split('\n').filter((l) => l.startsWith('db_client_operation_duration_seconds_count{'));
  // One series for both forms: the helper's points (instrumentation-pg had no error.type for the promise form).
  assert.equal(counts.length, 1, counts.join('\n'));
  assert.match(counts[0], /db_response_status_code="42P01".*error_type="42P01".*\} 2$/);
});

test('mysql2: callback, promise and prepared statements; the statement as written, never formatted with its values', mysqlOpts, async () => {
  const conn = mysql.createConnection(MYSQL_URL);
  await new Promise((resolve, reject) => conn.query('SELECT ? AS v', ['bound-secret-3'], (err) => (err ? reject(err) : resolve())));
  await new Promise((resolve) => conn.end(resolve));
  const promiseConn = await mysqlPromise.createConnection(MYSQL_URL);
  try {
    await promiseConn.query('SELECT ? AS v, ? AS w', ['bound-secret-4', 9]);
    await promiseConn.execute('SELECT ? AS m', ['bound-secret-5']);
    await promiseConn.query({ sql: 'SELECT ? AS o', values: ['bound-secret-6'] });
    await assert.rejects(promiseConn.query('SELECT * FROM no_such_table WHERE v = ?', ['bound-secret-7']));
  } finally {
    await promiseConn.end();
  }
  const spans = exporter.getFinishedSpans();
  assert.deepEqual(spans.map((s) => s.attributes['db.query.text']), [
    'SELECT ? AS v',
    'SELECT ? AS v, ? AS w',
    'SELECT ? AS m',
    'SELECT ? AS o',
    'SELECT * FROM no_such_table WHERE v = ?',
  ]);
  for (const s of spans) {
    assert.equal(s.attributes['db.system.name'], 'mysql');
    assert.equal(s.attributes['db.system'], 'mysql');
    assert.equal(s.attributes['db.statement'], s.attributes['db.query.text'], 'A30: legacy db.statement (Q5)');
    assert.equal(s.attributes['db.namespace'], MYSQL.db);
    assert.equal(s.attributes['server.address'], MYSQL.host);
  }
  assert.equal(spans[4].status.code, 2 /* ERROR */);
  assertNoSecrets(spans, MYSQL_URL, ['bound-secret-3', 'bound-secret-4', 'bound-secret-5', 'bound-secret-6', 'bound-secret-7']);
  // The duration is the helper's (duration.test.cjs); mysql2 has no pool metric. A pg pool
  // of an earlier test can still report its last connection here: since SM14 it shares the
  // package scope, so it is told apart by pg's pool-name label: `unknown_host:unknown_port/unknown_database`
  // for the connectionString pools of this file, or `host:port/database` of PG_URL. mysql2 has no pool label.
  const text = await scrape();
  assert.match(text, /^db_client_operation_duration_seconds_count\{(?=[^}]*db_system_name="mysql")(?=[^}]*otel_scope_name="StaffOps\.OtelHelper\.Sql")/m);
  const pgPoolNames = ['unknown_host:unknown_port/unknown_database'];
  if (PG_URL !== undefined) {
    const pgUrl = new URL(PG_URL);
    pgPoolNames.push(`${pgUrl.hostname}:${pgUrl.port || 5432}/${PG.db}`);
  }
  for (const line of text.split('\n').filter((l) => l.startsWith('db_client_connection'))) {
    assert.ok(pgPoolNames.some((name) => line.includes(`db_client_connection_pool_name="${name}"`)), `a pool metric that is not pg's: ${line}`);
  }
});

test('R1 (A25): ERROR spans keep the code and drop the database error text (pg invalid input, mysql2 duplicate key and parse error)', { skip: pgOpts.skip || mysqlOpts.skip }, async () => {
  const client = new pg.Client({ connectionString: PG_URL });
  await client.connect();
  try {
    // PostgreSQL: invalid input syntax for type integer: "bound-secret-x"
    await assert.rejects(client.query('SELECT $1::int', ['bound-secret-x']), /bound-secret-x/);
  } finally {
    await client.end();
  }
  const conn = await mysqlPromise.createConnection(MYSQL_URL);
  try {
    await conn.query('CREATE TABLE IF NOT EXISTS r1_uniq (v VARCHAR(64), UNIQUE KEY uv (v))');
    await conn.query('DELETE FROM r1_uniq');
    await conn.execute('INSERT INTO r1_uniq (v) VALUES (?)', ['bound-secret-y']);
    // MySQL: Duplicate entry 'bound-secret-y' for key 'r1_uniq.uv'
    await assert.rejects(conn.execute('INSERT INTO r1_uniq (v) VALUES (?)', ['bound-secret-y']), /bound-secret-y/);
    // mysql2 query() escapes the values client-side: the server's parse error quotes them.
    await assert.rejects(conn.query('SELECT * FROM r1_uniq WHERE v == ?', ['bound-secret-z']), /bound-secret-z/);
  } finally {
    await conn.end();
  }
  const failed = exporter.getFinishedSpans().filter((s) => s.status.code === 2 /* ERROR */);
  assert.deepEqual(failed.map((s) => s.attributes['db.system.name']), ['postgresql', 'mysql', 'mysql']);
  // D16 (A44): the SQLSTATE / MySQL server error number on both attributes.
  assert.deepEqual(failed.map((s) => [s.attributes['db.response.status_code'], s.attributes['error.type']]), [['22P02', '22P02'], ['1062', '1062'], ['1064', '1064']]);
  for (const span of failed) assert.deepEqual(span.status, { code: 2 }, span.name);
  assertNoSecrets(exporter.getFinishedSpans(), PG_URL, ['bound-secret-x', 'bound-secret-y', 'bound-secret-z']);
  // pg's exception event keeps only exception.type (A36: upstream's sanitized text gives the name); mysql2 records none.
  const pgFailed = failed[0];
  assert.deepEqual(pgFailed.events.map((e) => [e.name, e.attributes]), [['exception', { 'exception.type': 'DatabaseError' }]]);
  assert.equal(failed[1].events.length, 0);
});

/** Runs fn (async) with process.stdout.write captured; resolves to the helper's A36 records (logger otel-helper). */
async function captureRecords(fn) {
  const chunks = [];
  const original = process.stdout.write;
  process.stdout.write = (chunk) => {
    chunks.push(String(chunk));
    return true;
  };
  try {
    await fn();
  } finally {
    process.stdout.write = original;
  }
  return chunks.flatMap((c) => c.split('\n')).filter((l) => l.startsWith('{"time":')).map((l) => JSON.parse(l)).filter((l) => l.logger === 'otel-helper');
}

test('A36 (ADR-014): a failed query quoting a value keeps no message or stack on the span; one correlated ERROR record per failed span carries them (stdout fallback)', { skip: pgOpts.skip || mysqlOpts.skip }, async () => {
  const lines = await captureRecords(async () => {
    const client = new pg.Client({ connectionString: PG_URL });
    await client.connect();
    try {
      // PostgreSQL: invalid input syntax for type integer: "bound-secret-a36"
      await assert.rejects(client.query('SELECT $1::int', ['bound-secret-a36']), /bound-secret-a36/);
    } finally {
      await client.end();
    }
    const conn = mysql.createConnection(MYSQL_URL);
    const query = (sql, values) => new Promise((resolve) => conn.query(sql, values, (err) => resolve(err)));
    try {
      await query('CREATE TABLE IF NOT EXISTS a36_uniq (v VARCHAR(64), UNIQUE KEY uv (v))');
      await query('DELETE FROM a36_uniq');
      await query('INSERT INTO a36_uniq (v) VALUES (?)', ['bound-secret-m36']);
      // MySQL: Duplicate entry 'bound-secret-m36' for key 'a36_uniq.uv' (callback form, then the promise form)
      assert.equal((await query('INSERT INTO a36_uniq (v) VALUES (?)', ['bound-secret-m36'])).errno, 1062);
      await assert.rejects(conn.promise().execute('INSERT INTO a36_uniq (v) VALUES (?)', ['bound-secret-m36']), (e) => e.errno === 1062);
    } finally {
      await new Promise((resolve) => conn.end(resolve));
    }
  });
  const failed = exporter.getFinishedSpans().filter((s) => s.status.code === 2 /* ERROR */);
  assert.deepEqual(failed.map((s) => s.attributes['db.system.name']), ['postgresql', 'mysql', 'mysql']);
  for (const span of failed) {
    assert.deepEqual(span.status, { code: 2 }, span.name);
    for (const e of span.events) assert.deepEqual(Object.keys(e.attributes), ['exception.type'], `${span.name} ${e.name}`);
  }
  assertNoSecrets(exporter.getFinishedSpans(), PG_URL, ['bound-secret-a36', 'bound-secret-m36']);
  for (const v of allValues(failed)) assert.ok(!/invalid input syntax|Duplicate entry|\n {4}at /.test(v), v);

  assert.equal(lines.length, 3, JSON.stringify(lines));
  for (const [i, line] of lines.entries()) {
    const ctx = failed[i].spanContext();
    assert.deepEqual([line.level, line.trace_id, line.span_id], ['ERROR', ctx.traceId, ctx.spanId], `record ${i} in its span's context`);
    assert.equal(line['exception.message'], line.msg);
    // Key order: trace ids right after logger (A23 amendment).
    assert.deepEqual(Object.keys(line).slice(0, 6), ['time', 'level', 'msg', 'logger', 'trace_id', 'span_id']);
  }
  const [pgLine, cbLine, promiseLine] = lines;
  assert.equal(pgLine.msg, 'invalid input syntax for type integer: "bound-secret-a36"');
  assert.equal(pgLine['exception.type'], 'DatabaseError', 'the event type (pg-protocol names it error)');
  // instrumentation-pg hands the span no error object; the query seam keeps pg's (SM10 follow-up, 2026-12-10).
  assert.match(pgLine['exception.stacktrace'], /^\w+: invalid input syntax for type integer: "bound-secret-a36"\n {4}at /);
  for (const line of [cbLine, promiseLine]) {
    assert.match(line.msg, /^Duplicate entry 'bound-secret-m36' for key '(a36_uniq\.)?uv'$/);
    assert.equal(line['exception.type'], 'Error');
    assert.match(line['exception.stacktrace'], /^Error: Duplicate entry[\s\S]*\n {4}at /);
    // mysql2 builds the error in its packet parser, on a socket event: no application frame (documented).
    assert.ok(!line['exception.stacktrace'].includes('db.test.cjs'), 'no caller frame in a mysql2 stack');
  }
  // The record names its database and code (A36 review), so DB records can be told apart.
  assert.deepEqual([pgLine['db.system.name'], pgLine['db.response.status_code'], pgLine['error.type']], ['postgresql', '22P02', '22P02']);
  for (const line of [cbLine, promiseLine]) assert.deepEqual([line['db.system.name'], line['db.response.status_code'], line['error.type']], ['mysql', '1062', '1062']);
});

test('M1: the pool max survives a re-setup (shutdown then setup on the same forwarding providers)', pgOpts, async () => {
  const pool = new pg.Pool({ connectionString: PG_URL, max: 3 });
  try {
    await pool.query('SELECT 1');
    const maxLine = (text) => text.split('\n').find((l) => l.startsWith('db_client_connection_limit{'));
    assert.match(maxLine(await scrape()) ?? '', / 3$/);
    await helper.shutdown(); // also shuts the exporter down: a new one for the next setup
    const next = new InMemorySpanExporter();
    helper.setup({ instrumentations: [instrumentation], spanProcessors: [new SimpleSpanProcessor({ exporter: next })] });
    assert.match(maxLine(await scrape()) ?? '', / 3$/, 'not reset to 0 by the re-bind');
    await pool.query('SELECT 1');
    assert.ok(next.getFinishedSpans().some((s) => s.attributes['db.query.text'] !== undefined), 'spans after the re-setup');
  } finally {
    await pool.end();
  }
});

test('obs M1: two pools from connection strings share one pool name; the upstream numbers are pinned', pgOpts, async () => {
  const a = new pg.Pool({ connectionString: PG_URL, max: 3 });
  const b = new pg.Pool({ connectionString: PG_URL, max: 2 });
  try {
    await Promise.all([a.query('SELECT 1'), b.query('SELECT 1')]);
    const text = await scrape();
    const series = text.split('\n').filter((l) => /^db_client_connection_(limit|count|pending_requests)\{/.test(l)).map((l) => l.replace(/,otel_scope_[^}]*/, ''));
    assert.deepEqual(series, TWO_POOLS, text);
  } finally {
    await a.end();
    await b.end();
  }
});

test('shutdown() disables it: queries after shutdown produce no span', pgOpts, async () => {
  assert.equal(pg.Client.prototype.query.__wrapped, true, 'patched while set up');
  await helper.shutdown();
  assert.equal(pg.Client.prototype.query.__wrapped, undefined, 'unpatched by shutdown (M4)');
  const client = new pg.Client({ connectionString: PG_URL });
  await client.connect();
  await client.query('SELECT 1');
  await client.end();
  assert.equal(exporter.getFinishedSpans().length, 0);
});

/** Runs a fixture with the package's environment; returns the JSON it prints last. */
function runFixture(args, env) {
  const res = spawnSync(process.execPath, args, {
    cwd: PKG_DIR,
    encoding: 'utf8',
    timeout: 60_000,
    env: { ...process.env, OTEL_SERVICE_NAME: 'svc', OTEL_RESOURCE_ATTRIBUTES: 'deployment.environment.name=DEV', OTEL_HELPER_METRICS_PORT: '0', ...env },
  });
  const last = res.stdout.trim().split('\n').pop();
  try {
    return { ...JSON.parse(last), stderr: res.stderr, status: res.status };
  } catch {
    throw new Error(`fixture status=${res.status}\nstdout:\n${res.stdout}\nstderr:\n${res.stderr}`);
  }
}

test('OTEL_SEMCONV_STABILITY_OPT_IN=database: only db.system.name, on spans and on the duration metric', pgOpts, () => {
  const out = runFixture([path.join(FIXTURES, 'pg-query.cjs')], { OTEL_SEMCONV_STABILITY_OPT_IN: 'http,database' });
  assert.equal(out.status, 0, out.stderr);
  assert.ok(out.spans.length > 0);
  for (const s of out.spans) {
    assert.equal(s.attributes['db.system.name'], 'postgresql');
    assert.equal(s.attributes['db.system'], undefined, s.name);
    assert.equal(s.attributes['db.statement'], undefined, `${s.name}: no legacy db.statement in the stable mode (A30)`);
  }
  assert.match(out.metrics, /db_system_name="postgresql"/);
  assert.doesNotMatch(out.metrics, /db_system="/);
});

test('pg loaded before sqlInstrumentation() and setup() is still instrumented, also a client built before (L12)', pgOpts, () => {
  const out = runFixture([path.join(FIXTURES, 'pg-query.cjs')], { FIXTURE_PRELOAD_PG: '1' });
  assert.equal(out.status, 0, out.stderr);
  assert.ok(out.preloaded, 'pg was in require.cache first');
  const queries = out.spans.filter((s) => s.attributes['db.query.text'] !== undefined && s.attributes['db.system'] === 'postgresql');
  assert.equal(queries.length, 2, JSON.stringify(out.spans));
});

test('mysql2 loaded before sqlInstrumentation() (lib/connection.js re-required) is still instrumented (L12)', mysqlOpts, () => {
  const out = runFixture([path.join(FIXTURES, 'mysql2-query.cjs')], {});
  assert.equal(out.status, 0, out.stderr);
  assert.ok(out.preloaded);
  assert.deepEqual(out.spans.map((s) => [s.name, s.attributes['db.query.text']]), [['SELECT', 'SELECT ? AS n']]);
});

test('D-JS11: an ESM app with a custom preload (hooks + setup({ instrumentations })) gets pg spans', pgOpts, () => {
  const out = runFixture(['--import', path.join(FIXTURES, 'esm-preload.mjs'), path.join(FIXTURES, 'esm-app.mjs')], {});
  assert.equal(out.status, 0, out.stderr);
  assert.ok(out.hooks === 'sync' || out.hooks === 'async', `hooks mode ${out.hooks}`);
  const query = out.spans.find((s) => s.attributes['db.query.text'] !== undefined);
  assert.ok(query, JSON.stringify(out.spans));
  assert.equal(query.attributes['db.query.text'], 'SELECT $1::int AS n');
  assert.equal(query.attributes['db.system'], 'postgresql');
  assert.doesNotMatch(out.stderr, /without the module hooks/);
});

test('D-JS11 control: without the hooks the JS5 warning is printed, yet pg (CommonJS) is still instrumented (dev L4)', pgOpts, () => {
  const out = runFixture(['--import', path.join(FIXTURES, 'esm-preload.mjs'), path.join(FIXTURES, 'esm-app.mjs')], { FIXTURE_NO_HOOKS: '1' });
  assert.equal(out.status, 0, out.stderr);
  assert.equal(out.hooks, null);
  assert.match(out.stderr, /without the module hooks/);
  // An ES module import of a CommonJS package goes through require-in-the-middle.
  assert.ok(out.spans.some((s) => s.attributes['db.query.text'] !== undefined), JSON.stringify(out.spans));
});

test('D16 (A44): pg failures carry the SQLSTATE as db.response.status_code and error.type (42P01 promise, 23505 callback, connect)', pgOpts, async () => {
  const client = new pg.Client({ connectionString: PG_URL });
  await client.connect();
  try {
    await client.query('CREATE TABLE IF NOT EXISTS d16_uniq (v TEXT UNIQUE)');
    await client.query('DELETE FROM d16_uniq');
    await client.query('INSERT INTO d16_uniq (v) VALUES ($1)', ['bound-secret-d16']);
    await assert.rejects(client.query('SELECT * FROM d16_no_such_table'));
    await new Promise((resolve) => client.query('INSERT INTO d16_uniq (v) VALUES ($1)', ['bound-secret-d16'], () => resolve()));
  } finally {
    await client.end();
  }
  const bad = new URL(PG_URL);
  bad.pathname = '/d16_no_such_database';
  await assert.rejects(new pg.Client({ connectionString: bad.toString() }).connect());
  const failed = exporter.getFinishedSpans().filter((s) => s.status.code === 2 /* ERROR */);
  assert.deepEqual(
    failed.map((s) => [s.name.split(' ')[0], s.attributes['db.response.status_code'], s.attributes['error.type']]),
    [
      ['SELECT', '42P01', '42P01'],
      ['INSERT', '23505', '23505'],
      ['pg.connect', '3D000', '3D000'],
    ],
  );
  assertNoSecrets(exporter.getFinishedSpans(), PG_URL, ['bound-secret-d16']);
});

test('D16 (A44): mysql2 failures carry the server error number (1062 callback, 1146 promise, 1064 execute); the streaming form stays _OTHER', mysqlOpts, async () => {
  const conn = mysql.createConnection(MYSQL_URL);
  const query = (sql, values) => new Promise((resolve) => conn.query(sql, values, (err) => resolve(err)));
  try {
    await query('CREATE TABLE IF NOT EXISTS d16_uniq (v VARCHAR(64), UNIQUE KEY uv (v))');
    await query('DELETE FROM d16_uniq');
    await query('INSERT INTO d16_uniq (v) VALUES (?)', ['bound-secret-m16']);
    assert.equal((await query('INSERT INTO d16_uniq (v) VALUES (?)', ['bound-secret-m16'])).errno, 1062);
    await assert.rejects(conn.promise().query('SELECT * FROM d16_no_such_table'), (e) => e.errno === 1146);
    await assert.rejects(conn.promise().execute('SELEC ?', [1]), (e) => e.errno === 1064);
    const streamed = await new Promise((resolve) => conn.query('SELECT * FROM d16_no_such_table').on('error', resolve));
    assert.equal(streamed.errno, 1146);
  } finally {
    await new Promise((resolve) => conn.end(resolve));
  }
  const failed = exporter.getFinishedSpans().filter((s) => s.status.code === 2 /* ERROR */);
  assert.deepEqual(
    failed.map((s) => [s.attributes['db.response.status_code'], s.attributes['error.type']]),
    [
      ['1062', '1062'],
      ['1146', '1146'],
      ['1064', '1064'],
      [undefined, '_OTHER'], // streaming: ended from the error event, not through _patchCallbackQuery (documented)
    ],
  );
  assertNoSecrets(exporter.getFinishedSpans(), MYSQL_URL, ['bound-secret-m16']);
});
