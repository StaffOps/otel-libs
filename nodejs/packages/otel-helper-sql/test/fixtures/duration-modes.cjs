'use strict';
// duration.test.cjs fixture: CALLS queries of pg and of mysql2 under the
// environment the test sets; prints how many returned a row, how many query
// spans were exported and how many duration points each system has.
// NOOP_PROVIDER=1: the application registered a TracerProvider that returns one
// shared no-op span for every call.
const api = require('@opentelemetry/api');
const { InMemorySpanExporter, SimpleSpanProcessor } = require('@opentelemetry/sdk-trace');
const helper = require('@staffops/otel-helper');
const { sqlInstrumentation } = require('@staffops/otel-helper-sql');
const scrape = require('./scrape.cjs');

const shared = api.trace.wrapSpanContext(api.INVALID_SPAN_CONTEXT);
const members = () => Object.getOwnPropertyNames(shared).join();
const before = members();
if (process.env.NOOP_PROVIDER === '1') api.trace.setGlobalTracerProvider({ getTracer: () => ({ startSpan: () => shared, startActiveSpan: (...args) => args.at(-1)(shared) }) });
const exporter = new InMemorySpanExporter();
helper.setup({ instrumentations: [sqlInstrumentation()], spanProcessors: [new SimpleSpanProcessor({ exporter })] });
const pg = require('pg');
const mysql = require('mysql2/promise');
const CALLS = Number(process.env.CALLS);

(async () => {
  const client = new pg.Client({ connectionString: process.env.SQL_TEST_POSTGRES });
  await client.connect();
  const conn = await mysql.createConnection(process.env.SQL_TEST_MYSQL);
  const rows = { mysql: 0, postgresql: 0 };
  for (let i = 0; i < CALLS; i++) {
    rows.postgresql += (await client.query('SELECT 1 AS n')).rows[0].n;
    rows.mysql += (await conn.query('SELECT 1 AS n'))[0][0].n;
  }
  const failed = [await client.query('SELEC 1').then(() => undefined, (err) => err.code), await conn.query('SELEC 1').then(() => undefined, (err) => err.errno)];
  await client.end();
  await conn.end();
  const text = await scrape(helper);
  const points = { mysql: 0, postgresql: 0 };
  const errors = [];
  for (const m of text.matchAll(/^db_client_operation_duration_seconds_count\{(.*)\} (\d+)/gm)) {
    const error = /error_type="([^"]*)"/.exec(m[1])?.[1];
    if (error === undefined) points[/db_system_name="([^"]*)"/.exec(m[1])[1]] += Number(m[2]);
    else errors.push(`${error}:${m[2]}`);
  }
  const spans = exporter.getFinishedSpans().filter((s) => s.attributes['db.query.text'] === 'SELECT 1 AS n').length;
  await helper.shutdown();
  console.log(`RESULT ${JSON.stringify({ rows, failed, spans, points, errors, sharedUnchanged: members() === before })}`);
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
