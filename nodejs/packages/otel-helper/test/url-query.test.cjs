'use strict';
// The bound on exported URL queries (contract task A69, design D1 amendment 2026-12-09): at most 2048 bytes, cut
// between two parameters only, the same text as before for a query that fits, and no quadratic work.

const test = require('node:test');
const assert = require('node:assert/strict');
const http = require('node:http');
const net = require('node:net');
const api = require('@opentelemetry/api');
const { InMemorySpanExporter, SimpleSpanProcessor } = require('@opentelemetry/sdk-trace');
const helper = require('@staffops/otel-helper');
const testing = require('@staffops/otel-helper/testing');
const { boundTracerProvider, closedAttributes, closedUrl, MAX_QUERY, redactQuery, REDACTED_QUERY_PARAMS, takeLongQuery } = require('../dist/internal/url-query.js');

const { SERVER, CLIENT } = api.SpanKind;

/** The rule before the bound (and instrumentation-http's when `always`). */
function before(query, always = false) {
  const params = new URLSearchParams(query);
  if (!always && !REDACTED_QUERY_PARAMS.some((name) => params.has(name))) return query;
  for (const name of REDACTED_QUERY_PARAMS) if (params.has(name)) params.set(name, 'REDACTED');
  return params.toString();
}

const seconds = (fn) => {
  const start = process.cpuUsage();
  fn();
  const { user, system } = process.cpuUsage(start);
  return (user + system) / 1e6;
};

test('A69 a result that fits is the text of before: every short query of these tokens', () => {
  const tokens = ['sig', '=', '&', 'a', '%73ig', '+', '?', '%', 'é', "'"];
  let queries = [''];
  for (let length = 0; length < 5; length++) {
    for (const q of queries) assert.equal(redactQuery(q), before(q), JSON.stringify(q));
    queries = queries.flatMap((q) => tokens.map((t) => q + t));
  }
  for (const q of ['access_token=t&x=%20&flag', 'X%2DAmz%2DSignature=abc&a=b;c', 'SIG=1&a=1&a=2', '??sig=1', 'a=1&?sig=2']) assert.equal(redactQuery(q), before(q), q);
});

test('A69 whole parameters only, at most 2048 bytes, stable on a second pass', () => {
  for (const part of ['a', 'a=1', '', 'é=ü€', `a=${'%20'.repeat(300)}`, "q='", 'b=%41%42']) {
    for (const listed of ['', 'sig=s3cr3t&']) {
      const want = listed === '' ? part : new URLSearchParams(part).toString();
      for (const repeat of [1, 2, 150, 157, 158, 227, 228, 400, Math.floor(1e6 / (part.length + 1))]) {
        const query = listed + `${part}&`.repeat(repeat);
        let got;
        const cpu = seconds(() => { got = redactQuery(query); });
        assert.ok(cpu < 2, `${part} x ${repeat}: ${cpu} s`);
        const label = `${listed}${part} x ${repeat}`;
        assert.ok(Buffer.byteLength(got) <= MAX_QUERY, label);
        assert.ok(!got.includes('s3cr3t'), label);
        if (repeat <= 400 && Buffer.byteLength(before(query)) <= MAX_QUERY) assert.equal(got, before(query), label);
        else {
          const kept = got.split('&');
          assert.equal(kept.pop(), 'REDACTED', label);
          if (listed !== '') assert.equal(kept.shift(), 'sig=REDACTED', label);
          for (const p of kept) assert.equal(p, want, label);
        }
        assert.equal(redactQuery(got), listed === '' ? got : redactQuery(redactQuery(got)), label);
      }
    }
  }
});

test('A69 around the limit; a redacted value costs nothing; repeats are read up to the limit only', () => {
  for (let n = MAX_QUERY - 30; n <= MAX_QUERY + 10; n++) {
    const query = `page=2&v=${'x'.repeat(n - 9)}`;
    assert.equal(redactQuery(query), n <= MAX_QUERY ? query : 'page=2&REDACTED', String(n));
    const more = redactQuery(`${query}&sig=s3cr3t`);
    assert.ok(Buffer.byteLength(more) <= MAX_QUERY && !more.includes('s3cr3t'), String(n));
  }
  assert.equal(redactQuery(`sig=${'s'.repeat(1e6)}&a=1`), 'sig=REDACTED&a=1');
  assert.equal(redactQuery('sig=&'.repeat(2e5)), 'sig=REDACTED&REDACTED');
  assert.equal(redactQuery('sig=&'.repeat(1000)), 'sig=REDACTED');
  assert.equal(redactQuery('é'.repeat(1024)), 'é'.repeat(1024), 'bytes, not characters');
  assert.equal(redactQuery('é'.repeat(1025)), 'REDACTED');
});

test('A69 takeLongQuery: only a long query, and the next span start puts it back before anything else', () => {
  const started = [];
  let holder;
  const provider = boundTracerProvider({ getTracer: () => ({ startSpan: (name, options) => started.push([name, options, holder?.path]), startActiveSpan: (...args) => started.push([...args, holder?.path]) }) });
  const tracer = provider.getTracer('t');
  for (const path of ['/p', `/p?${'a'.repeat(MAX_QUERY)}`, `/${'p'.repeat(5000)}?a=1`, `/p#?${'a'.repeat(5000)}`, undefined, null, 5]) {
    holder = { path };
    takeLongQuery(holder, 'path');
    assert.equal(holder.path, path);
    tracer.startSpan('s', { attributes: { 'url.full': 'http://h/p?a=1' } });
    assert.equal(started.pop()[1].attributes['url.full'], 'http://h/p?a=1');
  }
  const long = `/p?a=1&sig=s&v=${'x'.repeat(5000)}#f`;
  for (const start of [
    (attributes) => { tracer.startSpan('s', { attributes }); return started.at(-1)[1].attributes; },
    (attributes) => { tracer.startActiveSpan('s', { attributes }, () => undefined); return started.at(-1)[1].attributes; },
  ]) {
    holder = { path: long };
    takeLongQuery(holder, 'path');
    assert.equal(holder.path, '/p?');
    assert.deepEqual(start({ 'url.full': 'http://h/p?', n: 1 }), { 'url.full': 'http://h/p?a=1&sig=REDACTED&REDACTED', n: 1 });
    assert.equal(started.at(-1).at(-1), long, 'back before the tracer runs');
    assert.deepEqual(start({ 'url.full': 'http://h/q?b=1' }), { 'url.full': 'http://h/q?b=1' }, 'and only for that span');
  }
  // No attributes, no options: still put back. A request whose span never started: put back by the next one.
  for (const go of [() => tracer.startSpan('s'), () => tracer.startActiveSpan('s', () => undefined), () => takeLongQuery({ path: '/' }, 'path')]) {
    holder = { path: long };
    takeLongQuery(holder, 'path');
    go();
    assert.equal(holder.path, long);
  }
});

// ── real requests ───────────────────────────────────────────────────────

let saved;
let exporter;

test.beforeEach(() => {
  saved = { ...process.env };
  for (const k of Object.keys(process.env)) if (k.startsWith('OTEL_') || k === 'SERVICE_NAME' || k === 'ENVIRONMENT') delete process.env[k];
  Object.assign(process.env, { OTEL_SERVICE_NAME: 'svc', OTEL_RESOURCE_ATTRIBUTES: 'deployment.environment.name=DEV', OTEL_HELPER_METRICS_PORT: '0', OTEL_METRICS_EXPORTER: 'none', OTEL_LOGS_EXPORTER: 'none' });
  testing.reset();
  testing.setDiagnosticSink(() => undefined);
});

test.afterEach(async () => {
  await helper.shutdown().catch(() => undefined);
  testing.reset();
  for (const k of Object.keys(process.env)) if (!(k in saved)) delete process.env[k];
  Object.assign(process.env, saved);
});

/** One server that records what its handler got, with a 2 MB header limit. */
async function listen() {
  const got = [];
  const server = http.createServer({ maxHeaderSize: 2e6 }, (req, res) => {
    got.push(req.url);
    res.end('ok');
  });
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  return { server, got, port: server.address().port };
}

const close = (server) => new Promise((resolve) => { server.closeAllConnections(); server.close(resolve); });
const raw = (port, target) => new Promise((resolve, reject) => {
  const socket = net.connect(port, '127.0.0.1', () => socket.write(`GET ${target} HTTP/1.1\r\nHost: h\r\nConnection: close\r\n\r\n`));
  let text = '';
  socket.on('data', (d) => (text += d)).on('end', () => resolve(text)).on('error', reject);
});
const get = (url) => new Promise((resolve, reject) => http.get(...(typeof url === 'string' || url instanceof URL ? [url, { agent: false }] : [{ ...url, agent: false }]), (res) => res.resume().on('end', () => resolve(res.statusCode))).on('error', reject));

test('A69 real server: 1 MB of query is bounded on the span, whole for the handler, and takes little time', async () => {
  exporter = new InMemorySpanExporter();
  const order = [];
  helper.setup({ spanProcessors: [{ onStart: () => order.push('started'), onEnd: () => undefined, forceFlush: async () => undefined, shutdown: async () => undefined }, new SimpleSpanProcessor({ exporter })] });
  const { server, got, port } = await listen();
  try {
    for (const unit of ['sig=&a&a&', 'a&', 'sig=&', 'a=1&', "'", '&', '?']) {
      const target = `/o?sig=s3cr3t&${unit.repeat(1e6 / unit.length)}`;
      const start = process.cpuUsage();
      assert.match(await raw(port, target), /^HTTP\/1\.1 200/);
      const { user, system } = process.cpuUsage(start);
      assert.ok((user + system) / 1e6 < 2, `${unit}: ${(user + system) / 1e6} s`);
      assert.ok(got.at(-1) === target, `${unit}: the handler gets the whole URL`);
      for (let i = 0; i < 100 && exporter.getFinishedSpans().length < got.length; i++) await new Promise((resolve) => setTimeout(resolve, 10));
      const span = exporter.getFinishedSpans().at(-1);
      const query = span.attributes['url.query'];
      assert.ok(Buffer.byteLength(query) <= MAX_QUERY && query.startsWith('sig=REDACTED') && query.endsWith('&REDACTED'), `${unit}: ${query.length}`);
      assert.ok(!JSON.stringify(span.attributes).includes('s3cr3t') && JSON.stringify(span.attributes).length < 2 * MAX_QUERY, unit);
      assert.equal(span.attributes['url.path'], '/o');
    }
  } finally {
    await close(server);
  }
  assert.equal(order.length, got.length);
});

test('A69 real server: a query around 2048 bytes and a growing one; ordinary queries as before', async () => {
  exporter = new InMemorySpanExporter();
  helper.setup({ spanProcessors: [new SimpleSpanProcessor({ exporter })] });
  const { server, port } = await listen();
  const queries = ['a=1&flag&sig=s', "x='(y)&b=c;d", 'a=%20+&&b', `v=${'x'.repeat(2000)}`, `v=${'x'.repeat(2046)}`, `v=${'x'.repeat(2047)}`, `sig=&${"'".repeat(1500)}`, `a=1&${"'".repeat(1500)}`, `${'%61'.repeat(800)}=1&sig=2`];
  try {
    for (const q of queries) await raw(port, `/o?${q}`);
    for (const q of queries) await get({ host: '127.0.0.1', port, path: `/o?${q}` });
    // instrumentation-http cannot parse this path and records it as it is: redacted here all the same.
    await get({ host: '127.0.0.1', port, path: '//?sig=s3cr3t&a=%20' });
  } finally {
    await close(server);
  }
  const of = (kind, key) => exporter.getFinishedSpans().filter((s) => s.kind === kind).map((s) => s.attributes[key]);
  const server1 = of(SERVER, 'url.query').slice(0, queries.length);
  const client = of(CLIENT, 'url.full').map((u) => u.slice(u.indexOf('?') + 1));
  const want = ['a=1&flag=&sig=REDACTED', 'x=%27%28y%29&b=c%3Bd', 'a=++&b=', queries[3], queries[4], 'REDACTED', 'sig=REDACTED&REDACTED', 'a=1&REDACTED', `${'a'.repeat(800)}=1&sig=REDACTED`];
  assert.deepEqual(server1, want);
  assert.deepEqual(client, [...want, 'sig=REDACTED&a=+']);
  for (const [i, q] of queries.entries()) if (Buffer.byteLength(before(q, true)) <= MAX_QUERY) assert.equal(server1[i], before(q, true), 'the text of instrumentation-http');
});

test('A69 real clients: node:http and fetch send the whole query and record a bounded one', async () => {
  exporter = new InMemorySpanExporter();
  helper.setup({ spanProcessors: [new SimpleSpanProcessor({ exporter })] });
  const { server, got, port } = await listen();
  const query = `sig=s3cr3t&${'a&'.repeat(4e5)}last=1`;
  const base = `http://127.0.0.1:${port}/c?`;
  try {
    const start = process.cpuUsage();
    const options = { host: '127.0.0.1', port, path: `/c?${query}`, agent: false };
    await get(base + query);
    await get(new URL(base + query));
    await new Promise((resolve) => http.get(options, (res) => res.resume().on('end', resolve)));
    assert.equal(options.path, `/c?${query}`, 'the application\'s options are not touched');
    await (await fetch(base + query)).text();
    const { user, system } = process.cpuUsage(start);
    assert.ok((user + system) / 1e6 < 6, `${(user + system) / 1e6} s`);
  } finally {
    await close(server);
  }
  assert.ok(got.length === 4 && got.every((u) => u === `/c?${query}`));
  const full = exporter.getFinishedSpans().filter((s) => s.kind === CLIENT).map((s) => s.attributes['url.full']);
  assert.equal(full.length, 4);
  for (const u of full) {
    assert.ok(u.startsWith(`${base}sig=REDACTED&a=&a=`) && u.endsWith('&REDACTED') && u.length <= base.length + MAX_QUERY && u.length > base.length + MAX_QUERY - 10, `${u.length}`);
  }
});

test('A69 a failure of the bound after a long query was taken: the URL is put back, the options pass unchanged, one line is reported', async () => {
  const lines = [];
  testing.setDiagnosticSink((line) => lines.push(line));
  // Long query: taken off the URL, then the attributes fail; the URL is put back and the options are passed on.
  const holder = { path: `/p?${'a=1&'.repeat(1000)}` };
  const whole = holder.path;
  const started = [];
  const tracer = boundTracerProvider({ getTracer: () => ({ startSpan: (name, options) => started.push([options, holder.path]) }) }).getTracer('t');
  takeLongQuery(holder, 'path');
  const hostile = { get 'url.full'() { throw new RangeError('s3cr3t'); } };
  tracer.startSpan('s', { attributes: hostile });
  assert.equal(holder.path, whole);
  // A70, coordinator decision 2026-12-09: the start attributes fail closed (an unreadable url.full is REDACTED).
  assert.deepEqual(started[0], [{ attributes: { 'url.full': 'REDACTED' } }, whole]);
  const reported = lines.filter((l) => l.includes('could not be bounded'));
  assert.equal(reported.length, 1, lines.join('\n'));
  assert.ok(reported[0].includes('RangeError') && !reported[0].includes('s3cr3t'), reported[0]);
});

test('A69 a failure of the bound on a real server: the request is served with its whole URL, one line is reported', async () => {
  const lines = [];
  testing.setDiagnosticSink((line) => lines.push(line));
  exporter = new InMemorySpanExporter();
  helper.setup({ spanProcessors: [new SimpleSpanProcessor({ exporter })] });
  const { server, got, port } = await listen();
  const byteLength = Buffer.byteLength;
  Buffer.byteLength = (text, ...rest) => {
    if (String(text).includes('fault')) throw new TypeError('s3cr3t');
    return byteLength(text, ...rest);
  };
  try {
    for (let i = 0; i < 2; i++) assert.match(await raw(port, '/f?fault=1&sig=x'), /^HTTP\/1\.1 200/);
  } finally {
    Buffer.byteLength = byteLength;
    await close(server);
  }
  assert.deepEqual(got, ['/f?fault=1&sig=x', '/f?fault=1&sig=x']);
  for (let i = 0; i < 100 && exporter.getFinishedSpans().length < 2; i++) await new Promise((resolve) => setTimeout(resolve, 10));
  assert.equal(exporter.getFinishedSpans().length, 2, 'the requests are traced');
  for (const span of exporter.getFinishedSpans()) {
    assert.equal(span.attributes['url.query'], 'REDACTED', 'fail closed: no part of the query');
    assert.ok(!JSON.stringify(span.attributes).includes('fault=1') && !JSON.stringify(span.attributes).includes('sig=x'));
  }
  const reported = lines.filter((l) => l.includes('could not be bounded'));
  assert.equal(reported.length, 1, lines.join('\n'));
  assert.ok(reported[0].includes('TypeError') && !lines.join('\n').includes('s3cr3t'), reported[0]);
});

test('A70 closedUrl and closedAttributes keep no part of the query (coordinator decision 2026-12-09)', () => {
  assert.equal(closedUrl('https://u:p@h.example:8443/a/b?sig=s&k=1#f'), 'https://h.example:8443/a/b?REDACTED');
  assert.equal(closedUrl('https://h.example/a#f?x'), 'https://h.example/a');
  assert.equal(closedUrl('http://h'), 'http://h');
  assert.equal(closedUrl('http://h?sig=s'), 'http://h?REDACTED');
  assert.equal(closedUrl('not a url?sig=s'), 'REDACTED');
  assert.equal(closedUrl(42), 'REDACTED');
  const hostile = Object.defineProperty({ 'http.request.method': 'GET', 'url.query': 'sig=s' }, 'url.full', { enumerable: true, get() { throw new Error('x'); } });
  assert.deepEqual(closedAttributes(hostile), { 'http.request.method': 'GET', 'url.query': 'REDACTED', 'url.full': 'REDACTED' });
  assert.deepEqual(closedAttributes({ 'url.full': 'http://h/p?q=1', n: 1 }), { 'url.full': 'http://h/p?REDACTED', n: 1 });
  assert.deepEqual(closedAttributes(new Proxy({}, { ownKeys() { throw new Error('x'); } })), { 'url.full': 'REDACTED' });
});

test('A70 options that cannot be copied after a failed bound pass no part of the query (review LOW 4)', () => {
  const started = [];
  const tracer = boundTracerProvider({ getTracer: () => ({ startSpan: (name, options) => started.push(options) }) }).getTracer('t');
  const options = new Proxy({ attributes: { 'url.query': 'sig=a70qs3cret', 'url.full': 'http://h/p?sig=a70qs3cret' } }, {
    ownKeys() { throw new Error('no copy'); },
  });
  tracer.startSpan('s', options);
  assert.deepEqual(started, [{ attributes: { 'url.full': 'REDACTED' } }]);
});

// ── A71: the path (design D1, amendment 2026-12-09) ─────────────────────

const { boundPath, boundUrlPath, MAX_PATH } = require('../dist/internal/url-query.js');

const SEG = '/abcdefghi';
const CUT = `/orders${SEG.repeat(203)}/REDACTED`;

test('A71 boundPath: whole segments, at most 2048 bytes, stable, an ordinary path as it is', () => {
  const cases = [
    ['/orders/1', '/orders/1'],
    ['', ''],
    [`/${'a'.repeat(MAX_PATH - 1)}`, `/${'a'.repeat(MAX_PATH - 1)}`],
    [`/${'a'.repeat(MAX_PATH)}`, '/REDACTED'],
    [`/orders${SEG.repeat(400)}`, CUT],
    ['a'.repeat(3000), 'REDACTED'],
    [`${'/a'.repeat(1019)}/${'b'.repeat(20)}`, `${'/a'.repeat(1019)}/REDACTED`],
    [`/${'a'.repeat(2039)}/${'b'.repeat(10)}`, '/REDACTED'],
    [`/${'a'.repeat(2038)}/${'b'.repeat(10)}`, `/${'a'.repeat(2038)}/REDACTED`],
    [`/x${'/éé'.repeat(600)}`, `/x${'/éé'.repeat(407)}/REDACTED`],
    [`/x${'/😀'.repeat(600)}`, `/x${'/😀'.repeat(407)}/REDACTED`],
    ['/%E2%82%AC'.repeat(300), `${'/%E2%82%AC'.repeat(203)}/REDACTED`],
  ];
  for (const [path, want] of cases) {
    const got = boundPath(path);
    assert.equal(got, want, `${path.length} characters`);
    assert.ok(Buffer.byteLength(got) <= MAX_PATH);
    assert.equal(boundPath(got), got, 'a second pass changes nothing');
  }
  assert.ok(seconds(() => { boundPath('/'.repeat(1e6)); boundPath('é'.repeat(1e6)); boundPath('a'.repeat(1e7)); }) < 0.5);
});

test('A71 boundUrlPath: scheme, authority, query and fragment kept next to a cut path', () => {
  const path = `/orders${SEG.repeat(400)}`;
  assert.equal(boundUrlPath(`https://u@h${path}?sig=REDACTED&a=1#f`), `https://u@h${CUT}?sig=REDACTED&a=1#f`);
  assert.equal(boundUrlPath(`http://h${path}#f?x`), `http://h${CUT}#f?x`);
  assert.equal(boundUrlPath(`${path}?a=1`), `${CUT}?a=1`, 'http.target');
  const host = `http://${'h'.repeat(3000)}`;
  assert.equal(boundUrlPath(host), host, 'no path: the authority is not cut');
  assert.equal(boundUrlPath(`${host}?${'a'.repeat(3000)}`), `${host}?${'a'.repeat(3000)}`);
  const ordinary = 'http://h/a/b?c=1#d';
  assert.equal(boundUrlPath(ordinary), ordinary);
  // Review M1: a "://" inside a path is no scheme.
  assert.equal(boundUrlPath(`/${'a/'.repeat(3000)}x://h/y?q=1`), `${'/a'.repeat(1019)}/REDACTED?q=1`);
});

test('A71 review L1: fail-closed values keep no path above 2048 bytes, and the older keys fail closed too', () => {
  const path = `/orders${SEG.repeat(400)}`;
  assert.equal(closedUrl(`https://u@h${path}?sig=s`), 'https://h/REDACTED?REDACTED');
  assert.equal(closedUrl('http://h/a?b=1'), 'http://h/a?REDACTED');
  assert.deepEqual(closedAttributes({ 'url.path': path, 'http.target': `${path}?sig=s`, 'http.url': `http://h${path}?sig=s`, n: 1 }),
    { 'url.path': '/REDACTED', 'http.target': '/REDACTED?REDACTED', 'http.url': 'http://h/REDACTED?REDACTED', n: 1 });
  assert.deepEqual(closedAttributes({ 'url.path': '/a', 'http.target': '/a' }), { 'url.path': '/a', 'http.target': '/a' });
  const hostile = Object.defineProperty({}, 'url.path', { enumerable: true, get() { throw new Error('x'); } });
  assert.deepEqual(closedAttributes(hostile), { 'url.path': 'REDACTED' });
});

test('A71 the start attributes: every URL key gets the bounded path, the query rule after it', () => {
  const tracer = boundTracerProvider({ getTracer: () => ({ startSpan: (_n, o) => o, startActiveSpan: (_n, o) => o }) }).getTracer('t');
  const path = `/orders${SEG.repeat(400)}`;
  const got = tracer.startSpan('s', { attributes: { 'url.full': `http://h${path}?sig=s3cr3t`, 'url.path': path, 'http.target': `${path}?a=1`, 'http.url': `http://h${path}`, n: 1 } });
  assert.deepEqual(got.attributes, { 'url.full': `http://h${CUT}?sig=REDACTED`, 'url.path': CUT, 'http.target': `${CUT}?a=1`, 'http.url': `http://h${CUT}`, n: 1 });
  const plain = { 'url.full': 'http://h/a?b=1', 'url.path': '/a', n: 1 };
  assert.deepEqual(tracer.startSpan('s', { attributes: plain }).attributes, plain);
});

test('A71 real server and clients: a long path is bounded on the span, whole for the handler; the span name stays', async () => {
  exporter = new InMemorySpanExporter();
  helper.setup({ spanProcessors: [new SimpleSpanProcessor({ exporter })] });
  const { server, got, port } = await listen();
  const path = `/orders${SEG.repeat(400)}`;
  try {
    await raw(port, `${path}?a=1`);
    await get(`http://127.0.0.1:${port}${path}?sig=s3cr3t`);
    await (await fetch(`http://127.0.0.1:${port}${path}?sig=s3cr3t`)).text();
  } finally {
    await close(server);
  }
  assert.ok(got.length === 3 && got.every((u) => u.startsWith(`${path}?`)), 'the handler gets the whole path');
  for (let i = 0; i < 100 && exporter.getFinishedSpans().length < 5; i++) await new Promise((resolve) => setTimeout(resolve, 10));
  const servers = exporter.getFinishedSpans().filter((s) => s.kind === SERVER);
  const clients = exporter.getFinishedSpans().filter((s) => s.kind === CLIENT);
  assert.equal(servers.length, 3);
  for (const s of servers) {
    assert.equal(s.attributes['url.path'], CUT);
    assert.equal(s.name, 'GET', 'the span name is not taken from the path');
  }
  assert.equal(clients.length, 2);
  for (const s of clients) assert.equal(s.attributes['url.full'], `http://127.0.0.1:${port}${CUT}?sig=REDACTED`);
});
