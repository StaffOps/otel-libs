'use strict';
// The command matrix redis.test.cjs runs against the RESP fake and
// server.test.cjs against a real Redis (task B10b): every command form of
// node-redis 6 and ioredis 6 — promise and callback, MULTI and pipeline,
// pub/sub, explicit AUTH, and the failures WRONGTYPE, an unknown command,
// NOAUTH, WRONGPASS and connection refused. Values are `secret-*` strings and
// the password; `assertScenario` checks none reaches a span.
const assert = require('node:assert/strict');

/** Values the commands send: never in a span attribute, name or status. */
const SECRETS = ['secret-value', 'secret-key', 'secret-multi', 'secret-pipe', 'secret-msg', 'secret-io', 'secret-io-cb', 'secret-io-pipe', 'secret-io-multi', 'secret-io-msg', 'wrong-secret'];
/** Quoted back by the Lua error_reply (server text: in the failure record only, records.test.cjs). */
const EVAL_ARG = 'secret-eval-arg';
const SCRIPT = `return redis.error_reply('MYCODE ${EVAL_ARG}')`;
/** A Lua reply whose first word is data (R1, 2026-11-03): never an attribute, error.type _OTHER. */
const ARGV_SCRIPT = "return redis.error_reply(ARGV[1] .. ' bad')";
const LUA_WORD = 'SECRET_TOKEN42';
/** The argument the unknown command sends: the server quotes it in its error. */
const QUOTED = 'secret-quoted-arg';

/**
 * Span id -> the contrib instrumentation that started the span. Since SM14 node-redis and
 * ioredis spans share the scope `StaffOps.OtelHelper.Redis` (specs/semconv-v1.45 SV11), so
 * the tests tell them apart through this test-only tag, set by {@link tagLibraries}.
 */
const LIBRARY_OF_SPAN = new Map();

/** A proxy over `target` with `own` members (methods of `target` bound to it). */
function over(target, own) {
  return new Proxy(target, {
    get(t, prop) {
      if (Object.prototype.hasOwnProperty.call(own, prop)) return own[prop];
      const value = Reflect.get(t, prop, t);
      return typeof value === 'function' ? value.bind(t) : value;
    },
  });
}

/** Tags every span the contrib `children` start from now on with their instrumentation name (once per child). */
function tagLibraries(children) {
  for (const child of children) {
    if (child.__sm14Tagged) continue;
    child.__sm14Tagged = true;
    const name = child.instrumentationName;
    const tag = (span) => {
      LIBRARY_OF_SPAN.set(span.spanContext().spanId, name);
      // A connection span held until a command decides (SV12, Q16) gets its id when it is exported.
      if (typeof span.export === 'function') {
        const exportSpan = span.export.bind(span);
        span.export = () => {
          exportSpan();
          LIBRARY_OF_SPAN.set(span.spanContext().spanId, name);
        };
      }
      return span;
    };
    const bind = child.setTracerProvider.bind(child);
    child.setTracerProvider = (provider) => bind(over(provider, {
      getTracer: (...args) => {
        const tracer = provider.getTracer(...args);
        return over(tracer, {
          startSpan: (...a) => tag(tracer.startSpan(...a)),
          startActiveSpan: (...a) => {
            const fn = a.pop();
            return tracer.startActiveSpan(...a, (span) => fn(tag(span)));
          },
        });
      },
    }));
  }
}

/** The contrib instrumentation name of `span` (see {@link tagLibraries}). */
const libraryOf = (span) => LIBRARY_OF_SPAN.get(span.spanContext().spanId);

/** Errors ignored; the client is added to `opened` (closed by {@link closeAll}). */
const quiet = (opened) => (client) => (client.on('error', () => undefined), opened.push(client), client);

/**
 * Closes every client still open: a failed assertion must not leave sockets
 * that keep the test file's process alive (Node 24 and 26 do not kill it on
 * --test-timeout; nodejs/TESTS.md).
 */
function closeAll(opened) {
  for (const client of opened) {
    if (typeof client.status === 'string') client.disconnect(); // ioredis
    else if (client.isOpen) client.destroy(); // node-redis
  }
}

/**
 * Runs the matrix against `url` (`redis://default:<password>@host:port`).
 * `refusedUrl`: an address nobody listens on.
 */
async function runScenario({ url, refusedUrl }) {
  const { createClient } = require('redis');
  const IORedis = require('ioredis');
  const { host } = new URL(url);
  const password = decodeURIComponent(new URL(url).password);

  const opened = [];
  const q = quiet(opened);
  try {
    // node-redis: promise API, MULTI, pipeline, pub/sub, explicit AUTH, errors.
    const c = q(createClient({ url }));
    await c.connect();
    await c.set('secret-key', 'secret-value');
    assert.equal(await c.get('secret-key'), 'secret-value');
    await assert.rejects(c.lPush('secret-key', 'secret-value'), /WRONGTYPE/);
    await assert.rejects(c.sendCommand(['NOSUCHCMD', QUOTED]), /unknown command/);
    await assert.rejects(c.sendCommand(['EVAL', SCRIPT, '0']), /MYCODE/);
    await assert.rejects(c.sendCommand(['EVAL', ARGV_SCRIPT, '0', LUA_WORD]), new RegExp(LUA_WORD));
    await c.multi().set('secret-key', 'secret-multi').get('secret-key').exec();
    await c.multi().set('secret-key', 'secret-pipe').get('secret-key').execAsPipeline();
    await c.auth({ username: 'default', password });
    const sub = q(c.duplicate());
    await sub.connect();
    // Await the subscription before publishing: PUBLISH goes over another
    // connection and can reach the server first, which drops the message, and
    // `received` never settles (measured on a real Redis: 19 of 500 lost; the
    // open sockets then kept server.test.cjs alive until the CI job timeout).
    let onMessage;
    const received = new Promise((resolve) => (onMessage = resolve));
    await sub.subscribe('chan', onMessage);
    assert.equal(await c.publish('chan', 'secret-msg'), 1, 'PUBLISH reached the subscriber');
    assert.equal(await received, 'secret-msg');
    await sub.unsubscribe('chan');
    await sub.quit();
    await c.quit();

    // ioredis: promise and callback API, pipeline, MULTI, pub/sub, AUTH, errors.
    const r = q(new IORedis(url, { lazyConnect: true }));
    await r.connect();
    await r.set('io-key', 'secret-io');
    assert.equal(await r.get('io-key'), 'secret-io');
    await new Promise((resolve, reject) => r.set('io-key', 'secret-io-cb', (err) => (err ? reject(err) : resolve())));
    await assert.rejects(r.lpush('io-key', 'secret-io'), /WRONGTYPE/);
    await assert.rejects(r.eval(SCRIPT, 0), /MYCODE/);
    await assert.rejects(r.eval(ARGV_SCRIPT, 0, LUA_WORD), new RegExp(LUA_WORD));
    await r.pipeline().set('io-key', 'secret-io-pipe').get('io-key').exec();
    await r.multi().set('io-key', 'secret-io-multi').exec();
    await r.auth(password);
    const rs = q(new IORedis(url, { lazyConnect: true }));
    await rs.connect();
    const got = new Promise((resolve) => rs.on('message', (_ch, m) => resolve(m)));
    await rs.subscribe('io-chan');
    await r.publish('io-chan', 'secret-io-msg');
    assert.equal(await got, 'secret-io-msg');
    rs.disconnect();
    await r.quit();

    // Failures: no password (NOAUTH), a wrong password (WRONGPASS), nobody listening.
    const noAuth = q(createClient({ url: `redis://${host}`, socket: { reconnectStrategy: false } }));
    await assert.rejects(noAuth.connect(), /NOAUTH/);
    const wrong = q(createClient({ url: `redis://default:wrong-secret@${host}`, socket: { reconnectStrategy: false } }));
    await assert.rejects(wrong.connect(), /WRONGPASS/);
    const refused = q(createClient({ url: refusedUrl, socket: { reconnectStrategy: false } }));
    await assert.rejects(refused.connect(), /ECONNREFUSED/);
    const ioNoAuth = q(new IORedis(`redis://${host}`, { lazyConnect: true, maxRetriesPerRequest: 0, retryStrategy: () => null }));
    await assert.rejects(ioNoAuth.connect().then(() => ioNoAuth.get('io-key')));
    ioNoAuth.disconnect();
    const ioRefused = q(new IORedis(refusedUrl, { lazyConnect: true, maxRetriesPerRequest: 0, retryStrategy: () => null }));
    await assert.rejects(ioRefused.connect());
    ioRefused.disconnect();
  } finally {
    closeAll(opened);
  }
}

/** Every attribute value, event attribute, name and status message of `spans`, as text (exception events apart). */
function spanText(spans) {
  return spans.flatMap((s) => [s.name, s.status.message ?? '', ...Object.values(s.attributes).map(String)]);
}

/** The assertions both suites make on the spans of {@link runScenario}. */
function assertScenario(spans, { url, refusedUrl }) {
  const { hostname, port } = new URL(url);
  const password = decodeURIComponent(new URL(url).password);
  const REDIS = '@opentelemetry/instrumentation-redis';
  const IOREDIS = '@opentelemetry/instrumentation-ioredis';
  // One scope for both libraries since SM14, with the package version; the library from the test tag.
  for (const s of spans) assert.deepEqual([s.instrumentationScope.name, s.instrumentationScope.version], ['StaffOps.OtelHelper.Redis', require('@staffops/otel-helper-redis').VERSION], s.name);
  const of = (scope) => (name, text) => spans.filter((s) => libraryOf(s) === scope && s.name === name && (text === undefined || s.attributes['db.query.text'] === text));
  const pick = of(REDIS);
  const io = of(IOREDIS);
  // Span names: the command uppercased (ruling 2026-11-03, Q3), connection spans `connect`.
  for (const s of spans) assert.match(s.name, /^(connect|[A-Z]+)$/, s.name);

  for (const s of spans) {
    assert.equal(s.kind, 2 /* CLIENT */, s.name);
    assert.equal(s.attributes['db.system.name'], 'redis', s.name);
    assert.equal(s.attributes['db.system'], 'redis', `${s.name}: legacy key by default (database/dup)`);
    // A30: the legacy db.statement is db.query.text in dup mode (as Python contrib redis).
    assert.equal(s.attributes['db.statement'], s.attributes['db.query.text'], `${s.name}: legacy db.statement by default`);
    assert.equal(typeof s.attributes['server.address'], 'string', s.name);
  }
  // No value, key, password or connection string anywhere.
  for (const text of spanText(spans)) {
    for (const secret of [...SECRETS, QUOTED, EVAL_ARG, LUA_WORD, password, url]) assert.ok(!text.includes(secret), `${secret} in ${text}`);
  }
  // ADR-014 (A52): a failed span has one exception event with the type only, any other none.
  for (const s of spans) assert.deepEqual(s.events.map((e) => [e.name, Object.keys(e.attributes)]), s.status.code === 2 ? [['exception', ['exception.type']]] : [], s.name);
  // Every ERROR span: no description; error.type the reply's code, also as
  // db.response.status_code, or _OTHER without one (A26 fix round, 2026-11-03).
  const failed = spans.filter((s) => s.status.code === 2);
  assert.ok(failed.length >= 10, `failed spans: ${failed.map((s) => s.name)}`);
  for (const s of failed) {
    assert.deepEqual(s.status, { code: 2 }, s.name);
    const type = s.attributes['error.type'];
    assert.match(String(type), /^([A-Z][A-Z0-9_]*|_OTHER)$/, s.name);
    assert.equal(s.attributes['db.response.status_code'], type === '_OTHER' ? undefined : type, s.name);
  }
  const typeOf = (list) => list.map((s) => s.attributes['error.type']).sort();

  // node-redis: db.operation.name the command, the statement sanitized.
  const set = pick('SET', 'SET ? ?')[0];
  assert.ok(set, 'node-redis SET');
  assert.equal(set.attributes['db.operation.name'], 'SET');
  assert.equal(set.attributes['server.address'], hostname);
  assert.equal(set.attributes['server.port'], Number(port));
  assert.equal(pick('GET', 'GET ?')[0].attributes['db.operation.name'], 'GET');
  assert.deepEqual(typeOf(pick('LPUSH', 'LPUSH ? ?')), ['WRONGTYPE']);
  assert.deepEqual(typeOf(pick('EVAL', 'EVAL ? ?')), ['_OTHER'], 'a Lua error_reply word is not a reply code (R1)');
  assert.deepEqual(typeOf(pick('EVAL', 'EVAL ? ? ?')), ['_OTHER'], 'ARGV[1] as the first word: _OTHER, never the word');
  const unknown = pick('NOSUCHCMD', 'NOSUCHCMD ?')[0];
  assert.equal(unknown.attributes['error.type'], 'ERR');
  assert.deepEqual(pick('SET', 'SET ? ?').map((s) => s.attributes['db.operation.name']).sort(), ['MULTI', 'PIPELINE', 'SET']);
  assert.deepEqual(pick('AUTH').map((s) => s.attributes['db.query.text']), ['AUTH ? ?'], 'AUTH: never the password');
  assert.equal(pick('PUBLISH', 'PUBLISH ? ?').length, 1);
  const connects = pick('connect');
  assert.deepEqual(connects.map((s) => s.status.code).sort(), [0, 0, 2, 2, 2], 'two clients connected; NOAUTH, WRONGPASS and refused failed');
  assert.deepEqual(typeOf(connects.filter((s) => s.status.code === 2)), ['NOAUTH', 'WRONGPASS', '_OTHER']);
  assert.ok(connects.some((s) => s.attributes['server.address'] === new URL(refusedUrl).hostname && s.status.code === 2), 'refused');

  // ioredis: db.operation.name the lower-case command, MULTI/PIPELINE prefixed.
  const ioSets = io('SET', 'SET ? ?');
  assert.deepEqual(ioSets.map((s) => s.attributes['db.operation.name']).sort(), ['MULTI set', 'PIPELINE set', 'set', 'set'], 'promise, callback, pipeline, MULTI');
  assert.equal(io('GET', 'GET ?')[0].attributes['db.operation.name'], 'get');
  assert.deepEqual(typeOf(io('LPUSH', 'LPUSH ? ?')), ['WRONGTYPE']);
  assert.deepEqual(typeOf(io('EVAL', 'EVAL ? ?')), ['_OTHER']);
  assert.deepEqual(typeOf(io('EVAL', 'EVAL ? ? ?')), ['_OTHER']);
  assert.ok(io('AUTH', 'AUTH ?').length >= 1, 'AUTH: never the password');
  assert.equal(io('SUBSCRIBE', 'SUBSCRIBE ?').length, 1);
  assert.equal(io('PUBLISH', 'PUBLISH ? ?').length, 1);
  assert.ok(io('HELLO').some((s) => s.status.code === 2), 'NOAUTH on the HELLO of a client without a password');
  assert.ok(io('connect', 'connect').length >= 3, 'connect spans (ioredis records them without a parent too)');
}

module.exports = { runScenario, assertScenario, tagLibraries, libraryOf, SECRETS, QUOTED, EVAL_ARG };
