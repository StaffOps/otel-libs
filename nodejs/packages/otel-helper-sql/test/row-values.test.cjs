'use strict';
// A row value that cannot be converted is not a database failure, and only that
// (owner ruling of 2026-12-08, specs/semconv-v1.45 SV-D10): real pg and mysql2
// on in-process servers that can send what a database would not (a malformed
// row, a failure after a row, a lost connection). Also the addresses of Unix
// sockets and the mysql2 pool queries with several statements. No database.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const api = require('@opentelemetry/api');
const { InMemorySpanExporter, SimpleSpanProcessor } = require('@opentelemetry/sdk-trace');
for (const k of Object.keys(process.env)) if (k.startsWith('OTEL_')) delete process.env[k];
Object.assign(process.env, { OTEL_SERVICE_NAME: 'svc', OTEL_RESOURCE_ATTRIBUTES: 'deployment.environment.name=DEV', OTEL_HELPER_METRICS_PORT: '0' });
const helper = require('@staffops/otel-helper');
const testing = require('@staffops/otel-helper/testing');
const { sqlInstrumentation } = require('@staffops/otel-helper-sql');
const { childrenForTests } = require('../dist/internal/sql-instrumentation.js');
const { unreadForTests, watchPgRows } = require('../dist/internal/pg-rows.js');
const { mysql2RowValue, ROW_VALUE_MESSAGE } = require('../dist/internal/row-values.js');
const scrape = require('./fixtures/scrape.cjs');

const lines = [];
testing.setDiagnosticSink((line) => lines.push(line));
const exporter = new InMemorySpanExporter();
const instrumentation = sqlInstrumentation();
helper.setup({ instrumentations: [instrumentation], spanProcessors: [new SimpleSpanProcessor({ exporter })] });
const pg = require('pg');
const mysql = require('mysql2');
const Packet = require(path.join(path.dirname(require.resolve('mysql2')), 'lib', 'packets', 'packet.js'));

const SECRET = 'row-secret';
const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'sql-rows-'));

// ── servers ─────────────────────────────────────────────────────────────

const pgMessage = (type, ...parts) => {
  const body = Buffer.concat(parts.map((p) => Buffer.from(p)));
  const head = Buffer.alloc(5);
  head.write(type, 0);
  head.writeInt32BE(4 + body.length, 1);
  return Buffer.concat([head, body]);
};
const int16 = (n) => [n >> 8, n & 255];
const pgColumn = [...Buffer.from('v\0'), 0, 0, 0, 0, 0, 0, 0, 0, 0, 25, 255, 255, 255, 255, 255, 255, 0, 0];
const pgRow = (...values) => pgMessage('D', int16(values.length), ...values.map((v) => Buffer.concat([Buffer.from([0, 0, 0, v.length]), Buffer.from(v)])));
const READY = pgMessage('Z', 'I');
const ROW = [pgMessage('T', int16(1), pgColumn), pgRow(SECRET)];
const DONE = pgMessage('C', 'SELECT 1\0');
const PG_ERROR = pgMessage('E', 'SERROR\0C22012\0Mserver text\0\0');
/** Simple queries only, by the word in the text. */
function pgAnswer(sql) {
  if (sql.includes('LATER')) return [...ROW, DONE, PG_ERROR, READY]; // the second statement fails
  if (sql.includes('WIDE')) return [ROW[0], pgRow('a', 'b'), DONE, READY]; // more values than columns
  if (sql.includes('FAILS')) return [PG_ERROR, READY];
  return [...ROW, DONE, READY];
}
const pgServer = net.createServer((sock) => {
  let started = false;
  sock.on('error', () => undefined);
  sock.on('data', (data) => {
    if (!started) {
      started = true;
      sock.write(Buffer.concat([pgMessage('R', [0, 0, 0, 0]), READY]));
    } else if (data[0] === 0x51 /* Q */) {
      const sql = data.toString();
      if (sql.includes('HANGS')) return;
      if (sql.includes('SLOW')) {
        setTimeout(() => sock.write(Buffer.concat([PG_ERROR, READY])), 60);
        return;
      }
      if (sql.includes('DROPS')) sock.end(Buffer.concat(ROW));
      else sock.write(Buffer.concat(pgAnswer(sql)));
    } else sock.end();
  });
});

const raw = (conn, bytes) => {
  const b = Buffer.concat([Buffer.alloc(4), Buffer.from(bytes)]);
  conn.writePacket(new Packet(0, b, 0, b.length));
};
const myColumn = (name, columnType = 253) => ({ catalog: 'def', schema: 'd', table: 't', orgTable: 't', name, orgName: name, characterSet: 33, columnLength: 255, columnType, flags: 0, decimals: 0 });
const text = (value) => [value.length, ...Buffer.from(value)];
const MORE = [0, 1, 0, 8, 0, 0, 0]; // an OK packet with SERVER_MORE_RESULTS_EXISTS
const mysqlServer = mysql.createServer();
mysqlServer.on('connection', (conn) => {
  conn.on('error', () => undefined);
  conn.serverHandshake({ protocolVersion: 10, serverVersion: '8.0.0-stub', connectionId: 1, statusFlags: 2, characterSet: 8, capabilityFlags: 0xffffff });
  conn.on('query', (sql) => {
    if (sql.includes('MALFORMED')) {
      conn.writeColumns([myColumn('v'), myColumn('w')]);
      raw(conn, [...text(SECRET), 0xff]); // 0xff is no length
      conn.writeEof();
    } else if (sql.includes('HANGS')) {
      // No answer: the query times out.
    } else if (sql.includes('JSON')) {
      conn.writeColumns([myColumn('v', 245)]);
      raw(conn, text(`{${SECRET}`));
      conn.writeEof();
    } else if (sql.includes('ROW')) {
      conn.writeColumns([myColumn('v')]);
      raw(conn, text(SECRET));
      conn.writeEof();
    } else if (sql.includes('LATER')) {
      raw(conn, MORE);
      conn.writeError({ code: 1064, message: 'second statement' });
    } else if (sql.includes('BOTH')) {
      raw(conn, MORE);
      setTimeout(() => conn.writeOk(), 30);
    } else conn.writeOk();
  });
});

const listen = (server, ...args) => new Promise((resolve) => server.listen(...args, resolve));
let pgPort;
let myPort;
test.before(async () => {
  await listen(pgServer, 0, '127.0.0.1');
  await listen(mysqlServer, 0, '127.0.0.1');
  pgPort = pgServer.address().port;
  myPort = mysqlServer._server.address().port;
});
test.after(async () => {
  pgServer.close();
  mysqlServer.close();
  await helper.shutdown();
  fs.rmSync(dir, { recursive: true, force: true });
});

// ── what one call exports ───────────────────────────────────────────────

const records = [];
const write = process.stdout.write.bind(process.stdout);
process.stdout.write = (chunk, ...rest) => {
  if (typeof chunk !== 'string' || !chunk.startsWith('{"time":')) return write(chunk, ...rest);
  records.push(JSON.parse(chunk));
  return true;
};

async function points() {
  const out = new Map();
  for (const m of (await scrape(helper)).matchAll(/^db_client_operation_duration_seconds_count\{(.*)\} (\d+)/gm)) {
    const type = /error_type="([^"]*)"/.exec(m[1])?.[1] ?? '';
    out.set(type, (out.get(type) ?? 0) + Number(m[2]));
  }
  return out;
}

/** Runs `call` (resolves to the application's error); its error, the query span's and the point's error.type, the records. */
async function exported(call) {
  const before = await points();
  exporter.reset();
  records.length = 0;
  const err = await call();
  await new Promise((resolve) => setImmediate(resolve));
  const spans = exporter.getFinishedSpans().filter((s) => !s.name.includes('connect'));
  const added = [];
  for (const [type, count] of await points()) for (let i = before.get(type) ?? 0; i < count; i++) added.push(type);
  for (const s of spans) {
    const failed = s.attributes['error.type'] !== undefined;
    assert.equal(s.status.code, failed ? api.SpanStatusCode.ERROR : api.SpanStatusCode.UNSET);
    if (!failed) assert.deepEqual(s.events, []);
    assert.ok(!JSON.stringify([s.name, s.status, s.attributes, s.events.map((e) => e.attributes)]).includes(SECRET));
  }
  return { err: err?.message ?? err, spans: spans.map((s) => s.attributes['error.type'] ?? ''), points: added, records: records.map((r) => r.msg) };
}
const CONVERTED = { spans: [''], points: [''], records: [] };
const failed = (type, body) => ({ spans: [type], points: [type], records: [body] });

const callback = (fn) => new Promise((resolve) => fn((err) => resolve(err)));
const settled = (promise) => promise.then(() => undefined, (err) => err);
const rejecting = (make) => ({ getTypeParser: () => (value) => { throw make(value); } });
const valueError = (value) => new Error(`cannot convert ${value}`);

// ── pg ──────────────────────────────────────────────────────────────────

const pgConfig = (port = pgPort, host = '127.0.0.1') => ({ host, port, user: 'u', password: 'p', database: 'd' });
async function pgCall(run) {
  const client = new pg.Client(pgConfig());
  client.on('error', () => undefined);
  await client.connect();
  try {
    return await exported(() => run(client));
  } finally {
    await client.end().catch(() => undefined);
  }
}
const pgForms = [
  ['callback', (c, query) => callback((cb) => c.query(query, cb))],
  ['callback in the config', (c, query) => callback((cb) => c.query({ ...query, callback: cb }))],
  ['promise', (c, query) => settled(c.query(query))],
];

test('pg: a row value a type parser rejects is no failure: Unset span, successful point, no record, and the application gets its error', async () => {
  const types = rejecting(valueError);
  for (const [name, form] of pgForms) {
    assert.deepEqual(await pgCall((c) => form(c, { text: 'SELECT 1', types })), { err: `cannot convert ${SECRET}`, ...CONVERTED }, name);
    assert.deepEqual(await pgCall((c) => form(c, { text: 'SELECT 1', types, rowMode: 'array' })), { err: `cannot convert ${SECRET}`, ...CONVERTED }, `${name}, arrays`);
  }
  const pool = new pg.Pool({ ...pgConfig(), types });
  assert.deepEqual(await exported(() => settled(pool.query('SELECT 1'))), { err: `cannot convert ${SECRET}`, ...CONVERTED }, 'pool');
  await pool.end();
  // Any thrown object, a SQLSTATE-like code included.
  const coded = rejecting(() => Object.assign(new Error('x'), { code: '23505' }));
  assert.deepEqual(await pgCall((c) => settled(c.query({ text: 'SELECT 1', types: coded }))), { err: 'x', ...CONVERTED });
  assert.deepEqual(lines.filter((l) => l.includes('type parser')), []);
});

test('pg: a rejected value does not hide a failure of the server or the connection after it; the record has no exception text', async () => {
  const types = rejecting((value) => Object.assign(new TypeError(`cannot convert ${value}`), { code: '23505' }));
  for (const sql of ['LATER', 'DROPS']) {
    for (const [name, form] of pgForms) {
      const got = await pgCall((c) => form(c, { text: sql, types }));
      assert.deepEqual(got, { err: `cannot convert ${SECRET}`, ...failed('_OTHER', ROW_VALUE_MESSAGE) }, `${sql} ${name}`);
      assert.equal(records[0]['exception.type'], 'TypeError');
      assert.ok(!JSON.stringify(records).includes(SECRET));
    }
  }
});

test('pg: other errors are reported as before, next to a type parser that works', async () => {
  for (const types of [undefined, { getTypeParser: () => (value) => value }]) {
    assert.deepEqual(await pgCall((c) => settled(c.query({ text: 'FAILS', types }))), { err: 'server text', ...failed('22012', 'server text') });
    assert.deepEqual(await pgCall((c) => settled(c.query({ text: 'DROPS', types }))), { err: 'Connection terminated unexpectedly', ...failed('_OTHER', 'Connection terminated unexpectedly') });
  }
  // A row with more values than columns: an error of the same pg function, not of a type parser.
  const wide = await pgCall((c) => settled(c.query({ text: 'WIDE' })));
  assert.deepEqual(wide, { err: wide.err, ...failed('_OTHER', wide.err) });
  assert.match(wide.err, /undefined/);
});

test('pg: a failed query\'s record carries the stack of pg\'s error in every form; after a rejected row value, the stack without its text (SM10 follow-up)', async () => {
  // instrumentation-pg records only a sanitized text: without the query seam's error object the record has no stack.
  for (const [name, form] of pgForms) {
    assert.deepEqual(await pgCall((c) => form(c, { text: 'FAILS' })), { err: 'server text', ...failed('22012', 'server text') }, name);
    assert.equal(records[0]['exception.type'], 'DatabaseError', name);
    assert.match(records[0]['exception.stacktrace'], /^\w+: server text\n {4}at /, name);
  }
  const types = rejecting((value) => new TypeError(`cannot convert ${value}`));
  for (const [name, form] of pgForms) {
    assert.deepEqual(await pgCall((c) => form(c, { text: 'LATER', types })), { err: `cannot convert ${SECRET}`, ...failed('_OTHER', ROW_VALUE_MESSAGE) }, name);
    const stack = records[0]['exception.stacktrace'];
    assert.ok(typeof stack === 'string' && stack.startsWith(`TypeError: ${ROW_VALUE_MESSAGE}\n`), `${name}: ${stack}`);
    assert.match(stack, /\n {4}at /, name);
    assert.ok(!stack.includes(SECRET), name);
  }
});

test('pg: a verdict belongs to one query: one error object in two clients at once', async () => {
  const shared = new Error(`cannot convert ${SECRET}`);
  const types = rejecting(() => shared);
  const texts = ['SELECT 1', 'LATER'];
  const type = { 'SELECT 1': undefined, LATER: '_OTHER' };
  for (const form of [(c, text) => settled(c.query({ text, types })), (c, text) => callback((cb) => c.query({ text, types }, cb))]) {
    const clients = await Promise.all(texts.map(async () => {
      const c = new pg.Client(pgConfig());
      await c.connect();
      return c;
    }));
    exporter.reset();
    // Both answers are read in one step of the event loop: the second verdict exists before the first promise handler ran.
    const [first, second] = clients;
    const chunks = clients.map((c) => c.connection.stream).map((s) => new Promise((resolve) => {
      const [onData] = s.listeners('data');
      s.removeListener('data', onData);
      s.once('data', (chunk) => resolve(() => onData.call(s, chunk)));
    }));
    const pending = [form(first, texts[0]), form(second, texts[1])];
    const deliver = await Promise.all(chunks);
    for (const run of deliver) run();
    await Promise.all(pending);
    await new Promise((resolve) => setImmediate(resolve));
    assert.deepEqual(exporter.getFinishedSpans().map((s) => [s.attributes['db.query.text'], s.attributes['error.type']]), texts.map((t) => [t, type[t]]));
    for (const c of clients) c.connection.stream.destroy();
    for (const c of clients) c.on('error', () => undefined);
  }
});

test('pg: a config object with a callback, used again: the object keeps the application\'s function and each query has its own span', async () => {
  let reply;
  const config = { text: 'SELECT 1', callback: (err) => reply(err) };
  const own = config.callback;
  const use = (c, changes = {}) => callback((cb) => {
    reply = cb;
    c.query(Object.assign(config, changes));
    assert.equal(config.callback, own);
  });
  // A success, then a rejected value with the same object: nothing of it reaches the first query's span.
  const value = rejecting(valueError);
  assert.deepEqual(await pgCall((c) => use(c)), { err: null, ...CONVERTED });
  assert.deepEqual(await pgCall((c) => use(c, { types: value })), { err: `cannot convert ${SECRET}`, ...CONVERTED });
  assert.deepEqual(await pgCall((c) => use(c, { types: undefined, text: 'FAILS' })), { err: 'server text', ...failed('22012', 'server text') });
  // A Query object is the query itself: its callback stays wrapped, or its span would not end.
  assert.deepEqual(await pgCall((c) => callback((cb) => c.query(new pg.Query({ text: 'SELECT 1', callback: cb })))), { err: null, ...CONVERTED });
  // query() throws: restored too.
  const client = new pg.Client(pgConfig());
  const broken = { callback: own, get text() { return 'SELECT 1'; }, get values() { if (broken.callback === own) return undefined; throw new Error('values'); } };
  assert.throws(() => client.query(broken), /values/);
  assert.equal(broken.callback, own);
  // Two clients share it at the same time; the second one succeeds first.
  const [slow, fast] = await Promise.all([0, 1].map(async () => {
    const c = new pg.Client(pgConfig());
    await c.connect();
    return c;
  }));
  const shared = await exported(async () => {
    const replies = [];
    const both = new Promise((resolve) => {
      reply = (err) => replies.push(err?.message) === 2 && resolve();
    });
    slow.query(Object.assign(config, { text: 'SLOW' }));
    fast.query(Object.assign(config, { text: 'SELECT 1' }));
    await both;
    return new Error(replies.map(String).join());
  });
  assert.deepEqual(exporter.getFinishedSpans().map((s) => [s.attributes['db.query.text'], s.attributes['error.type']]), [['SELECT 1', undefined], ['SLOW', '22012']]);
  assert.deepEqual({ ...shared, points: shared.points.sort() }, { err: 'undefined,server text', spans: ['', '22012'], points: ['', '22012'], records: ['server text'] });
  await slow.end();
  // Thousands of uses.
  for (let i = 0; i < 5000; i++) assert.equal(await use(fast), null);
  await fast.end();
});

test('a span that ended takes no exception and no failure: no record, no second point', () => {
  for (const child of childrenForTests(instrumentation)) {
    records.length = 0;
    const span = child.tracer.startSpan('pg.query:SELECT d', { attributes: { 'db.system.name': 'x' } });
    span.end();
    span.recordException("PostgreSQL error of type 'Error' occurred (code: 22012)");
    assert.equal(span.setStatus({ code: api.SpanStatusCode.ERROR, message: SECRET }), span);
    assert.deepEqual(records, []);
  }
});

test('pg: one error object for several queries, and a query that fails inside the callback of a converted one', async () => {
  const shared = new Error(`cannot convert ${SECRET}`);
  const types = rejecting(() => shared);
  // While another promise query is open, so that nothing is cleaned up by the last one.
  const busy = new pg.Client(pgConfig());
  busy.on('error', () => undefined);
  await busy.connect();
  const open = settled(busy.query('HANGS'));
  const sequence = [['SELECT 1', CONVERTED], ['LATER', failed('_OTHER', ROW_VALUE_MESSAGE)], ['SELECT 1', CONVERTED]];
  for (const [, first] of pgForms) {
    for (const [, second] of pgForms) {
      for (const [i, [sql, want]] of sequence.entries()) {
        assert.deepEqual(await pgCall((c) => (i % 2 === 0 ? first : second)(c, { text: sql, types })), { err: shared.message, ...want }, sql);
        assert.equal(unreadForTests(), 0);
      }
    }
  }
  // pg puts a new stack on the error of a promise query; on a frozen one that throws, and pg's own TypeError arrives instead.
  const frozen = rejecting(() => Object.freeze(new Error('frozen')));
  for (let i = 0; i < 20; i++) {
    const got = await pgCall((c) => settled(c.query({ text: 'SELECT 1', types: frozen })));
    assert.deepEqual([got.spans, got.points], [['_OTHER'], ['_OTHER']], got.err);
    assert.notEqual(got.err, 'frozen');
    assert.ok(unreadForTests() <= 1, 'never more than the open queries');
  }
  // Disabled: pg's methods stay patched, the queries have no span, and nobody reads their verdicts.
  instrumentation.disable();
  for (let i = 0; i < 5; i++) {
    const got = await pgCall((c) => settled(c.query({ text: 'SELECT 1', types })));
    assert.deepEqual(got, { err: shared.message, spans: [], points: [], records: [] });
  }
  assert.ok(unreadForTests() <= 1);
  instrumentation.enable();
  busy.connection.stream.destroy();
  await open;
  assert.equal(unreadForTests(), 0);
  const nested = await pgCall((c) =>
    callback((cb) =>
      c.query({ text: 'SELECT 1', types }, () => {
        try {
          c.query(undefined);
        } catch (err) {
          cb(err);
        }
      }),
    ),
  );
  assert.deepEqual(nested, { err: nested.err, spans: ['', '_OTHER'], points: ['', '_OTHER'], records: [nested.err] });
});

// ── mysql2 ──────────────────────────────────────────────────────────────

const myConfig = (extra) => ({ host: '127.0.0.1', port: myPort, user: 'u', password: 'p', database: 'd', multipleStatements: true, ...extra });
async function myCall(query, create = mysql.createConnection, config = undefined) {
  const client = create(myConfig(config));
  client.on('error', () => undefined);
  // mysql2 prints a warning for the packets that are left after a rejected value.
  const { error } = console;
  console.error = () => undefined;
  try {
    return await exported(() => callback((cb) => client.query(query, cb)));
  } finally {
    console.error = error;
    if (create === mysql.createPool) client.end();
    else client.destroy();
  }
}

test('mysql2: only an error of the conversion is no failure; a packet that cannot be read is one, also through typeCast', async () => {
  const made = new Error(`cannot convert ${SECRET}`);
  const throwing = (make) => (field) => {
    throw make(field.string());
  };
  const READER = 'Should not reach here: 255';
  /** A typeCast that replaces the driver's error. */
  const replaced = (make) => (field, next) => {
    try {
      return next();
    } catch (cause) {
      throw make(cause);
    }
  };
  const nested = (cause, depth) => (depth === 0 ? cause : new Error(`level ${SECRET}`, { cause: nested(cause, depth - 1) }));
  /** V8 writes the message into the stack when the stack is read first. */
  const renamed = (err) => (err.stack === '' ? err : Object.assign(err, { message: 'changed' }));
  const cyclic = () => {
    const err = valueError(SECRET);
    err.cause = new Error('y', { cause: err });
    return err;
  };
  const chained = (cause, stack) => {
    const err = new Error(`cannot read ${SECRET}`);
    err.stack = stack(err.stack, cause.stack);
    return err;
  };
  const cases = [
    ['typeCast throws', { sql: 'ROW', typeCast: throwing(valueError) }, CONVERTED],
    ['typeCast throws a text that looks like frames', { sql: 'ROW', typeCast: throwing(() => new Error('x\n    at y (/node_modules/mysql2/lib/packets/packet.js:1:1)')) }, CONVERTED],
    ['typeCast parses JSON', { sql: 'ROW', typeCast: (field) => JSON.parse(field.string()) }, CONVERTED],
    ['the driver parses JSON', { sql: 'JSON' }, CONVERTED],
    ['the driver parses JSON for typeCast', { sql: 'JSON', typeCast: (field, next) => next() }, CONVERTED],
    ['malformed row', { sql: 'MALFORMED' }, failed('_OTHER', READER)],
    ['malformed row, field.string()', { sql: 'MALFORMED', typeCast: (field) => field.string() }, failed('_OTHER', READER)],
    ['malformed row, field.buffer()', { sql: 'MALFORMED', typeCast: (field) => field.buffer() }, failed('_OTHER', READER)],
    ['malformed row, next()', { sql: 'MALFORMED', typeCast: (field, next) => next() }, failed('_OTHER', READER)],
    // No evidence: a failure, without the text.
    ['malformed row, wrapped', { sql: 'MALFORMED', typeCast: replaced((cause) => nested(cause, 1)) }, failed('_OTHER', ROW_VALUE_MESSAGE)],
    ['malformed row, two levels down', { sql: 'MALFORMED', typeCast: replaced((cause) => nested(cause, 2)) }, failed('_OTHER', ROW_VALUE_MESSAGE)],
    ['malformed row, too deep to read', { sql: 'MALFORMED', typeCast: replaced((cause) => nested(cause, 40)) }, failed('_OTHER', ROW_VALUE_MESSAGE)],
    ['malformed row, a SyntaxError with the cause', { sql: 'MALFORMED', typeCast: replaced((cause) => new SyntaxError(SECRET, { cause })) }, failed('_OTHER', ROW_VALUE_MESSAGE)],
    ['malformed row, the message of the cause changed', { sql: 'MALFORMED', typeCast: replaced((cause) => new Error(SECRET, { cause: renamed(cause) })) }, failed('_OTHER', ROW_VALUE_MESSAGE)],
    ['a cause that is no error', { sql: 'ROW', typeCast: throwing((value) => new Error('x', { cause: { value } })) }, failed('_OTHER', ROW_VALUE_MESSAGE)],
    ['a cause of the application', { sql: 'ROW', typeCast: throwing((value) => new Error('x', { cause: new RangeError(value) })) }, CONVERTED],
    ['a cause that is a text', { sql: 'ROW', typeCast: throwing((value) => new Error('x', { cause: value })) }, CONVERTED],
    ['malformed row, its stack appended', { sql: 'MALFORMED', typeCast: replaced((cause) => chained(cause, (own, inner) => `${own}\nCaused by: ${inner}`)) }, failed('_OTHER', ROW_VALUE_MESSAGE)],
    ['malformed row, its stack first', { sql: 'MALFORMED', typeCast: replaced((cause) => chained(cause, (own, inner) => `${inner}\n${own}`)) }, failed('_OTHER', ROW_VALUE_MESSAGE)],
    ['malformed row, its stack under another header', { sql: 'MALFORMED', typeCast: replaced((cause) => chained(cause, (own, inner) => `${own.split('\n')[0]}\n${inner}`)) }, failed('_OTHER', ROW_VALUE_MESSAGE)],
    ['malformed row, only its frames appended', { sql: 'MALFORMED', typeCast: replaced((cause) => chained(cause, (own, inner) => `${own}\n${inner.split('\n').slice(1).join('\n')}`)) }, failed('_OTHER', ROW_VALUE_MESSAGE)],
    // The documented limit: nothing is left of the driver's error.
    ['malformed row, replaced without a trace', { sql: 'MALFORMED', typeCast: replaced(() => new Error('cannot read')) }, CONVERTED],
    ['a cycle of causes', { sql: 'ROW', typeCast: throwing(cyclic) }, CONVERTED],
    ['JSON, wrapped', { sql: 'JSON', typeCast: replaced((cause) => nested(cause, 1)) }, CONVERTED],
    ['an error made in advance', { sql: 'ROW', typeCast: throwing(() => made) }, failed('_OTHER', ROW_VALUE_MESSAGE)],
    ['not an error', { sql: 'ROW', typeCast: throwing((value) => value) }, failed('_OTHER', ROW_VALUE_MESSAGE)],
  ];
  for (const create of [mysql.createConnection, mysql.createPool]) {
    for (const [name, query, want] of cases) {
      const { err, ...got } = await myCall(query, create);
      assert.ok(err, name);
      assert.deepEqual(got, want, name);
      assert.ok(!JSON.stringify(records).includes(SECRET), name);
    }
  }
  assert.deepEqual((await myCall('ROW', mysql.createConnection, { typeCast: throwing(valueError) })).spans, [''], 'the typeCast of the connection');
  await myCall({ sql: 'ROW', typeCast: throwing(() => Object.assign(new TypeError(SECRET), { stack: 'none' })) });
  assert.deepEqual([records[0]['exception.type'], records[0]['exception.stacktrace']], ['TypeError', `TypeError: ${ROW_VALUE_MESSAGE}`]);
});

test('mysql2: a query timeout next to a typeCast function keeps its text, and is no unmarked version', async () => {
  const before = lines.length;
  const got = await myCall({ sql: 'HANGS', timeout: 40, typeCast: (field, next) => next() });
  assert.deepEqual(got, { err: 'Query inactivity timeout', ...failed('_OTHER', 'Query inactivity timeout') });
  assert.deepEqual(lines.slice(before), []);
});

test('mysql2: after a rejected value the connection is out of step: the query that was waiting is a failure', async () => {
  const conn = mysql.createConnection(myConfig());
  conn.on('error', () => undefined);
  const { error } = console;
  console.error = () => undefined;
  const typeCast = (field) => {
    throw valueError(field.string());
  };
  const got = await exported(async () => {
    const first = callback((cb) => conn.query({ sql: 'ROW', typeCast }, cb));
    const second = callback((cb) => conn.query({ sql: 'ROW', typeCast }, cb));
    await first;
    return second;
  });
  console.error = error;
  conn.destroy();
  assert.equal(got.spans[0], '');
  assert.equal(got.spans[1], '_OTHER', got.err);
  assert.deepEqual(got.points.sort(), ['', '_OTHER']);
  // The same when the waiting query gets as far as its own row values.
  const connection = { config: { typeCast } };
  const make = (extra) => {
    const err = new Error('x');
    err.stack = 'Error: x\n    at Query.row (/a/node_modules/mysql2/lib/commands/query.js:1:1)';
    return { _localStreamError: Object.assign(err, extra), _fieldCount: 1, _connection: connection };
  };
  const verdict = (command) => mysql2RowValue(command, command._localStreamError);
  assert.deepEqual([verdict(make()), verdict(make()), verdict(make({ name: 'SyntaxError' }))], ['converted', 'incomplete', 'incomplete']);
  // mysql2 since 3.25.0: another mark, and the connection stays in step (the last result may have no columns).
  const newer = () => {
    const { _localStreamError: err } = make();
    return { _rowError: err, _fieldCount: 0, _connection: connection };
  };
  assert.deepEqual([newer(), newer()].map((c) => mysql2RowValue(c, c._rowError)), ['converted', 'converted']);
  // A version with neither: a failure without the text, and one warning.
  const unmarked = () => mysql2RowValue({ _fieldCount: 1, _connection: connection }, make()._localStreamError);
  const before = lines.length;
  assert.deepEqual([unmarked(), unmarked()], ['incomplete', 'incomplete']);
  assert.equal(lines.length, before + 1);
  assert.match(lines.at(-1), /does not mark the errors of a typeCast function/);
  // LOCAL INFILE keeps its stream's error in the same place: its result has no columns.
  assert.equal(verdict({ ...make(), _connection: { config: { typeCast } }, _fieldCount: null }), undefined);
  assert.equal(mysql2RowValue(make(), new Error('of the server')), undefined);
  assert.equal(verdict({ ...make(), _connection: { config: {} } }), undefined, 'the driver\'s own parser: no conversion of the application');
});

test('mysql2: a pool query of several statements ends with its callback, not with the first OK packet', async () => {
  const cluster = (config) => {
    const c = mysql.createPoolCluster();
    c.add('A', config);
    return Object.assign(c.of('*'), { on: () => undefined, destroy: () => c.end() });
  };
  for (const create of [mysql.createConnection, mysql.createPool, cluster]) {
    assert.deepEqual(await myCall('UPDATE LATER; SELEC 1', create), { err: 'second statement', ...failed('1064', 'second statement') }, create.name);
    const got = await myCall('UPDATE BOTH; UPDATE t', create);
    assert.deepEqual(got, { err: null, ...CONVERTED }, create.name);
    const [span] = exporter.getFinishedSpans();
    assert.ok(span.duration[0] * 1000 + span.duration[1] / 1e6 >= 25, `${create.name}: until the last result`);
  }
});

// ── Unix sockets ────────────────────────────────────────────────────────

test('a Unix socket is its path, without a port, on the spans and the points of both drivers', async () => {
  const myPath = path.join(dir, 'mysqld.sock');
  const relay = (port) => net.createServer((s) => {
    const up = net.connect(port, '127.0.0.1');
    s.on('error', () => undefined);
    up.on('error', () => undefined);
    s.pipe(up).pipe(s);
  });
  const [a, b] = [relay(myPort), relay(pgPort)];
  await listen(a, myPath);
  await listen(b, path.join(dir, '.s.PGSQL.6543'));
  const seen = (s) => [s.attributes['server.address'], s.attributes['server.port']];
  for (const create of [mysql.createConnection, mysql.createPool]) {
    exporter.reset();
    const client = create({ socketPath: myPath, user: 'u', password: 'p' });
    await callback((cb) => client.query('SELECT 1', cb));
    await new Promise((resolve) => client.end(resolve));
    assert.deepEqual(exporter.getFinishedSpans().map(seen), [[myPath, undefined]]);
  }
  exporter.reset();
  const client = new pg.Client(pgConfig(6543, dir));
  await client.connect();
  await client.query('SELECT 1');
  await client.end();
  const pgPath = path.join(dir, '.s.PGSQL.6543');
  // The query only: a connect that succeeded has no span (specs/semconv-v1.45 SV12, SM15).
  assert.deepEqual(exporter.getFinishedSpans().map(seen), [[pgPath, undefined]], 'the query');
  // A connection over TCP opened meanwhile keeps its host and port.
  await myCall('SELECT 1');
  assert.deepEqual(exporter.getFinishedSpans().map(seen), [['127.0.0.1', myPort]]);
  // Nothing is kept between queries.
  const [, mysqlChild] = childrenForTests(instrumentation);
  const last = mysql.createConnection({ socketPath: myPath, user: 'u', password: 'p' });
  await callback((cb) => last.query('SELECT 1', cb));
  last.destroy();
  const span = mysqlChild.tracer.startSpan('SELECT', { attributes: { 'server.address': 'h', 'server.port': 1 } });
  assert.deepEqual(seen(span), ['h', 1]);
  const text = await scrape(helper);
  for (const p of [myPath, pgPath]) {
    const series = text.split('\n').filter((l) => l.startsWith('db_client_operation_duration_seconds_count{') && l.includes(`server_address="${p}"`));
    assert.equal(series.length, 1, p);
    assert.ok(!series[0].includes('server_port='), series[0]);
  }
  a.close();
  b.close();
});

// ── the check of pg's internals (last: it resets the helper) ─────────────

test('pg: an unknown Query (another version, the native client) is left as it is, with one warning; so is an unknown instrumentation-pg', () => {
  const warnings = () => lines.filter((l) => l.includes('type parser')).length;
  const api2 = require('../dist/internal/calls.js');
  const calls = [];
  const instance = { _getClientQueryPatch: () => (original) => original };
  assert.equal(watchPgRows(instance), true);
  const run = (Query) => {
    const query = instance._getClientQueryPatch()(function original(...args) { calls.push(args); return 'result'; });
    api2.startedCall({});
    assert.equal(query.call(new (class Client { static Query = Query; })(), 'SELECT 1'), 'result');
  };
  class Base {
    constructor(config, values, cb) { Object.assign(this, { cb, config }); }
    handleRowDescription() { this._result = { _parsers: [this.config.types.getTypeParser()] }; }
    handleDataRow(m) { try { this._result._parsers[0](m.fields[0]); } catch (err) { this._canceledDueToError = err; } }
    handleError(err) { this.cb(this._canceledDueToError ?? err); }
    handleReadyForQuery() { this.handleError(); }
  }
  run(Base);
  assert.equal(warnings(), 0, 'the behaviour counts, not the version');
  const unknown = [
    undefined,
    () => undefined,
    class NoMethods {},
    class OwnRows extends Base { handleDataRow() { this._canceledDueToError = new Error('not a parser'); } },
    class Renamed extends Base { handleDataRow(m) { try { this._result._parsers[0](m.fields[0]); } catch (err) { this._rejected = err; } } handleError() { this.cb(this._rejected); } },
    Object.freeze((class Frozen { handleRowDescription() {} handleReadyForQuery() {} handleError() {} }).prototype).constructor,
    class Throws extends Base { constructor(...args) { super(...args); throw new Error('shape'); } },
  ];
  for (const Query of unknown) {
    testing.reset();
    testing.setDiagnosticSink((line) => lines.push(line));
    const before = warnings();
    const methods = Query?.prototype && ['handleRowDescription', 'handleReadyForQuery', 'handleError'].map((m) => Query.prototype[m]);
    run(Query);
    assert.equal(warnings(), before + 1, String(Query));
    if (methods) assert.deepEqual(['handleRowDescription', 'handleReadyForQuery', 'handleError'].map((m) => Query.prototype[m]), methods);
    run(Query);
    assert.equal(warnings(), before + 1, 'once');
  }
  testing.reset();
  testing.setDiagnosticSink((line) => lines.push(line));
  const before = warnings();
  assert.equal(watchPgRows({}), false);
  assert.equal(warnings(), before + 1);
  assert.equal(calls.length, 1 + 2 * unknown.length, 'every query ran');
});
