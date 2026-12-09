'use strict';
// Semantic conventions v1.45 in the core (specs/semconv-v1.45 SV1, SV2, SV4, SV-D3, SV-D5, tasks SM2 and SM5): the
// opt-in modes, the RPC keys of gRPC spans against what a real grpc-js client receives, the trailers
// instrumentation-grpc drops, spans an application's no-op provider shares, the renamed pool metric and the flags
// of `traceparent`.

const test = require('node:test');
const assert = require('node:assert/strict');
const http = require('node:http');
const api = require('@opentelemetry/api');
const semconv = require('@opentelemetry/semantic-conventions');
const { InMemorySpanExporter, SimpleSpanProcessor, TracerProvider } = require('@opentelemetry/sdk-trace');
const helper = require('@staffops/otel-helper');
const testing = require('@staffops/otel-helper/testing');
const db = require('@staffops/otel-helper/internal/db');
const detail = require('../dist/internal/exception-detail.js');
const { GrpcCall, keepTrailers } = require('../dist/internal/grpc-call.js');
const { globMatch, withoutDropped } = require('../dist/internal/metrics-endpoint.js');
const { grpcStatusName } = require('../dist/internal/tracing.js');

const { ERROR, UNSET } = api.SpanStatusCode;
const { SERVER, CLIENT } = api.SpanKind;
const OPT_IN = 'OTEL_SEMCONV_STABILITY_OPT_IN';
const GRPC = '@opentelemetry/instrumentation-grpc';
const OLDER = ['rpc.system', 'rpc.service', 'rpc.grpc.status_code'];
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

let saved;
let diagnostics;
let exporter;

test.beforeEach(() => {
  saved = { ...process.env };
  for (const k of Object.keys(process.env)) if (k.startsWith('OTEL_') || k === 'SERVICE_NAME' || k === 'ENVIRONMENT') delete process.env[k];
  Object.assign(process.env, { OTEL_SERVICE_NAME: 'svc', OTEL_RESOURCE_ATTRIBUTES: 'deployment.environment.name=DEV', OTEL_HELPER_METRICS_PORT: '0', OTEL_METRICS_EXPORTER: 'none', OTEL_LOGS_EXPORTER: 'none' });
  testing.reset();
  diagnostics = [];
  testing.setDiagnosticSink((line) => diagnostics.push(line));
});

test.afterEach(async () => {
  await helper.shutdown().catch(() => undefined);
  testing.reset();
  for (const k of Object.keys(process.env)) if (!(k in saved)) delete process.env[k];
  Object.assign(process.env, saved);
});

function setup(env = {}) {
  Object.assign(process.env, env);
  exporter = new InMemorySpanExporter();
  helper.setup({ spanProcessors: [new SimpleSpanProcessor({ exporter })] });
}

/** Runs fn with process.stdout captured; resolves to the helper's failure records (stdout JSON lines). */
async function records(fn) {
  const lines = [];
  const original = process.stdout.write;
  process.stdout.write = (chunk, ...rest) => {
    if (!String(chunk).startsWith('{"time":')) return original.call(process.stdout, chunk, ...rest);
    lines.push(...String(chunk).trim().split('\n'));
    return true;
  };
  try {
    await fn();
  } finally {
    process.stdout.write = original;
  }
  return lines.map((l) => JSON.parse(l)).filter((l) => l.logger === 'otel-helper' && l.level === 'ERROR');
}

// ── the opt-in variable ─────────────────────────────────────────────────

test('SV2, SV3 opt-in mode of a category: the table of Go, Python and .NET (spaces, case, /dup wins)', () => {
  const table = [
    // `@` is the category, `@^` the category in capitals (python/tests/test_sm4_semconv145.py test_opt_in_mode).
    [undefined, 'default'], ['', 'default'], ['http,database', 'default'], ['@x,@/dupx,x/@', 'default'], ['@/old', 'default'],
    ['@', 'current'], [' http ,\t@ ', 'current'], ['http, @^ ', 'current'], ['\v@\f\r\n', 'current'], [',,@,', 'current'],
    ['@ /dup', 'default'], [' @', 'default'], ['@/dup', 'both'], ['@,@^/DUP', 'both'], ['@/dup,@', 'both'], ['@ , @/dup\t', 'both'],
  ];
  for (const category of ['rpc', 'messaging']) {
    for (const [value, want] of table) {
      const text = value?.replaceAll('@^', category.toUpperCase()).replaceAll('@', category);
      if (text === undefined) delete process.env[OPT_IN];
      else process.env[OPT_IN] = text;
      assert.equal(db.optInMode(category, text), want, `${category} ${JSON.stringify(text)}`);
      assert.equal(db.optInMode(category), want, `${category} ${JSON.stringify(text)} from the environment`);
    }
  }
});

test('the key literals are those of @opentelemetry/semantic-conventions 1.45', () => {
  const incubating = require('@opentelemetry/semantic-conventions/incubating');
  assert.equal(semconv.ATTR_RPC_STATUS_CODE, 'rpc.status_code');
  assert.equal(semconv.ATTR_RPC_SYSTEM_NAME, 'rpc.system.name');
  assert.equal(incubating.METRIC_DB_CLIENT_CONNECTION_LIMIT, 'db.client.connection.limit');
  assert.equal(incubating.ATTR_MESSAGING_SYSTEM_NAME, 'messaging.system.name');
});

// ── gRPC: the mapping ───────────────────────────────────────────────────

test('SV2 GrpcCall: keys per mode, the batch is not changed, a start code is a placeholder', () => {
  const batch = Object.freeze({ 'rpc.system': 'grpc', 'rpc.service': 'a.B', 'rpc.method': 'C', 'rpc.grpc.status_code': 0 });
  assert.deepEqual(new GrpcCall(true, 'default').map(batch), { ...batch, 'rpc.system.name': 'grpc' });
  assert.deepEqual(new GrpcCall(true, 'both').map(batch), { ...batch, 'rpc.system.name': 'grpc', 'rpc.method': 'a.B/C' });
  assert.deepEqual(new GrpcCall(true, 'current').map(batch), { 'rpc.system.name': 'grpc', 'rpc.method': 'a.B/C' });
  for (const odd of [{ 'rpc.system': 'grpc', 'rpc.service': '', 'rpc.method': 'C' }, { 'rpc.system': 'grpc', 'rpc.service': 'a.B', 'rpc.method': 1 }]) {
    assert.equal(new GrpcCall(true, 'both').map(odd)['rpc.method'], odd['rpc.method'], 'no service or method: kept as written');
  }
  const other = { 'server.address': 'h' };
  assert.equal(new GrpcCall(false, 'default').map(other), other);
  const started = new GrpcCall(false, 'default');
  started.map(batch, true);
  assert.equal(started.status(), undefined, 'no call has a status before it ends');
  started.map({ 'rpc.grpc.status_code': 5 });
  assert.equal(started.status(), 'NOT_FOUND');
});

test('SV2 status names: OK, the canonical names, a code above 16 as text; a failure without a usable code', () => {
  for (const [code, want] of [[0, 'OK'], [5, 'NOT_FOUND'], [16, 'UNAUTHENTICATED'], [17, '17'], [-1, undefined], [5.5, undefined], ['5', undefined], [true, undefined], [undefined, undefined]]) {
    assert.equal(grpcStatusName(code), want, String(code));
  }
  const status = (server, ...batches) => {
    const call = new GrpcCall(server, 'default');
    for (const b of batches) call.map(b);
    return call.status();
  };
  const failure = { 'grpc.error_name': undefined, 'grpc.error_message': undefined };
  assert.equal(status(true, failure), 'UNKNOWN', 'an error without code, name or message');
  assert.equal(status(true, { 'rpc.grpc.status_code': 'ENOENT' }, failure), 'UNKNOWN', 'what grpc-js sends');
  assert.equal(status(true, { 'rpc.grpc.status_code': 0 }, failure), 'UNKNOWN', 'never OK for an error');
  assert.equal(status(false, failure), undefined, 'a local client failure has no gRPC status');
  assert.equal(status(true), undefined);
});

// ── gRPC: real calls ────────────────────────────────────────────────────

const identity = (b) => b;
const ONE = Buffer.from([1]);
const fail = (props) => Object.assign(new Error('server text'), props);
const onEnd = (call, fn) => {
  call.on('data', () => undefined);
  call.on('end', fn);
};

/** name → [request stream, response stream, handler]. */
const METHODS = {
  Ok: [false, false, (_c, cb) => cb(null, ONE)],
  NotFound: [false, false, (_c, cb) => cb(fail({ code: 5 }))],
  Internal: [false, false, (_c, cb) => cb(fail({ code: 13 }))],
  NoCode: [false, false, (_c, cb) => cb(fail({}))],
  TextCode: [false, false, (_c, cb) => cb(fail({ code: 'ENOENT' }))],
  Code17: [false, false, (_c, cb) => cb(fail({ code: 17 }))],
  ClientStreamOk: [true, false, (c, cb) => onEnd(c, () => cb(null, ONE))],
  ClientStreamUnavailable: [true, false, (c, cb) => onEnd(c, () => cb(fail({ code: 14 })))],
  ClientStreamNoCode: [true, false, (c, cb) => onEnd(c, () => cb(fail({})))],
  ServerStreamOk: [false, true, (c) => { c.write(ONE); c.end(); }],
  ServerStreamDataLoss: [false, true, (c) => { c.write(ONE); c.emit('error', fail({ code: 15 })); }],
  ServerStreamNoCode: [false, true, (c) => { c.write(ONE); c.emit('error', fail({})); }],
  ServerStreamTextCode: [false, true, (c) => c.emit('error', fail({ code: 'ENOENT' }))],
  BidiOk: [true, true, (c) => { c.on('data', (d) => c.write(d)); c.on('end', () => c.end()); }],
  BidiExhausted: [true, true, (c) => c.on('data', () => c.emit('error', fail({ code: 8 })))],
  BidiNoCode: [true, true, (c) => c.on('data', () => c.emit('error', fail({})))],
};

async function grpcService(methods) {
  const grpc = require('@grpc/grpc-js');
  const service = {};
  const handlers = {};
  for (const [name, [requestStream, responseStream, handler, responseSerialize = identity]] of Object.entries(methods)) {
    service[name] = { path: `/sm5.v1.Svc/${name}`, requestStream, responseStream, requestSerialize: identity, requestDeserialize: identity, responseSerialize, responseDeserialize: identity };
    handlers[name] = handler;
  }
  const server = new grpc.Server();
  server.addService(service, handlers);
  const port = await new Promise((resolve, reject) => server.bindAsync('127.0.0.1:0', grpc.ServerCredentials.createInsecure(), (err, p) => (err ? reject(err) : resolve(p))));
  const Client = grpc.makeClientConstructor(service, 'Svc');
  const client = new Client(`127.0.0.1:${port}`, grpc.credentials.createInsecure());
  /** One call; resolves to the status object the client received. `cancelWhen`: a promise, after which the client cancels. */
  const call = (name, { cancelWhen, deadline = 5000 } = {}) =>
    new Promise((resolve) => {
      const [requestStream, responseStream] = methods[name];
      const args = [...(requestStream ? [] : [Buffer.alloc(0)]), new grpc.Metadata(), { deadline: Date.now() + deadline }];
      if (!responseStream) args.push(() => undefined);
      const c = client[name](...args);
      c.on('status', resolve);
      if (responseStream) {
        c.on('data', () => undefined);
        c.on('error', () => undefined);
      }
      if (requestStream) {
        c.write(ONE);
        c.end();
      }
      cancelWhen?.then(() => c.cancel());
    });
  return { grpc, server, service, call, close: () => { client.close(); server.forceShutdown(); } };
}

/** The SERVER and CLIENT spans of a method, once both ended. */
async function spansOf(name) {
  const find = (kind) => exporter.getFinishedSpans().find((s) => s.kind === kind && s.name === `sm5.v1.Svc/${name}`);
  for (let i = 0; i < 100 && !(find(SERVER) && find(CLIENT)); i++) await wait(20);
  return { server: find(SERVER), client: find(CLIENT) };
}

for (const [value, method, older] of [[undefined, (m) => m, true], ['http,rpc', (m) => `sm5.v1.Svc/${m}`, false], ['http, RPC/dup ,rpc', (m) => `sm5.v1.Svc/${m}`, true]]) {
  test(`SV2 real calls, ${OPT_IN}=${value}: rpc.status_code is the status the client received, on both spans and the record, in the four shapes`, async () => {
    setup(value === undefined ? {} : { [OPT_IN]: value });
    const svc = await grpcService(METHODS);
    try {
      for (const name of Object.keys(METHODS)) {
        let received;
        let spans;
        const written = await records(async () => {
          received = grpcStatusName((await svc.call(name)).code);
          spans = await spansOf(name);
        });
        for (const [side, span] of Object.entries(spans)) {
          const label = `${side} ${name}`;
          assert.ok(span, label);
          const a = span.attributes;
          assert.equal(a['rpc.status_code'], received, label);
          assert.equal(a['rpc.system.name'], 'grpc', label);
          assert.equal(a['rpc.method'], method(name), label);
          assert.equal(a['rpc.response.status_code'], undefined, label);
          if (older) assert.deepEqual([a['rpc.system'], a['rpc.service']], ['grpc', 'sm5.v1.Svc'], label);
          else for (const key of OLDER) assert.ok(!(key in a), `${label} ${key}`);
          assert.equal(a['grpc.error_message'], undefined, label);
        }
        // D16: the same status and error.type in every mode (a callback error without a code too, A68).
        const server = spans.server;
        const serverError = ['UNKNOWN', 'INTERNAL', 'UNAVAILABLE', 'DATA_LOSS'].includes(received);
        assert.deepEqual(server.status, { code: serverError ? ERROR : UNSET }, name);
        assert.equal(server.attributes['error.type'], serverError ? received : undefined, name);
        assert.equal(spans.client.status.code, received === 'OK' ? UNSET : ERROR, name);
        assert.equal(spans.client.attributes['error.type'], received === 'OK' ? undefined : received === '17' ? '_OTHER' : received, name);
        // ADR-014: one record per failed server call, with the status of the span; no detail lost, none twice.
        assert.deepEqual(written.map((r) => [r.msg, r['error.type'], r['rpc.status_code'], r['rpc.method'], r.span_id]), serverError ? [['server text', received, received, method(name), server.spanContext().spanId]] : [], name);
        if (!older) for (const r of written) for (const key of OLDER) assert.ok(!(key in r), `record of ${name} ${key}`);
      }
    } finally {
      svc.close();
    }
  });
}

test('SV2 documented differences (HOW-TO section 3): deadline, cancel, a response that does not serialize', async () => {
  setup();
  // No step depends on the speed of the machine: the client cancels once the handler runs, and the handler answers once the client has its status.
  let entered;
  let clientDone;
  const answerLate = (_c, cb) => {
    entered.resolve();
    clientDone.promise.then(() => cb(null, ONE));
  };
  const stream = (onCancel) => (c) => {
    c.write(ONE);
    c.on('cancelled', () => onCancel(c));
    entered.resolve();
  };
  const svc = await grpcService({
    Slow: [false, false, answerLate],
    SlowCancelled: [false, false, answerLate],
    StreamEndsOnCancel: [false, true, stream((c) => c.end())],
    StreamIgnoresCancel: [false, true, stream(() => undefined)],
    BadResponse: [false, false, (_c, cb) => cb(null, ONE), () => { throw new Error('cannot serialize'); }],
  });
  const want = {
    Slow: ['OK', 'DEADLINE_EXCEEDED'],
    SlowCancelled: ['OK', 'CANCELLED'],
    StreamEndsOnCancel: ['OK', 'CANCELLED'],
    StreamIgnoresCancel: ['no span', 'CANCELLED'],
    BadResponse: ['OK', 'INTERNAL'],
  };
  /** One call; `reached`: whether its handler ran before the client had its status. */
  const run = async (name, deadline) => {
    entered = Promise.withResolvers();
    clientDone = Promise.withResolvers();
    let reached = false;
    entered.promise.then(() => (reached = true));
    const status = await svc.call(name, { deadline, ...(want[name][1] === 'CANCELLED' ? { cancelWhen: entered.promise } : {}) });
    const result = { status, reached };
    clientDone.resolve();
    return result;
  };
  try {
    const got = {};
    for (const name of Object.keys(want)) {
      let { status, reached } = await run(name, name === 'Slow' ? 60 : 30_000);
      // A deadline that passed before the call reached the server is another case: give it more time.
      for (let deadline = 120; name === 'Slow' && !reached && deadline < 30_000; deadline *= 2) ({ status, reached } = await run(name, deadline));
      const find = () => exporter.getFinishedSpans().find((s) => s.kind === SERVER && s.name.endsWith(`/${name}`));
      if (want[name][0] === 'no span') await wait(250);
      else for (let i = 0; i < 500 && find() === undefined; i++) await wait(20);
      got[name] = [find()?.attributes['rpc.status_code'] ?? 'no span', grpcStatusName(status.code)];
    }
    assert.deepEqual(got, want);
  } finally {
    svc.close();
  }
});

test('the status is the call\'s: a value the application wrote is replaced and cannot hide a failure; its own RPC spans are left alone', async () => {
  setup({ [OPT_IN]: 'http,rpc' });
  const own = { 'rpc.system': 'grpc', 'rpc.service': 'x.Y', 'rpc.method': 'Z', 'rpc.grpc.status_code': 5 };
  const svc = await grpcService({
    Internal: [false, false, (_c, cb) => {
      api.trace.getActiveSpan().setAttributes({ 'rpc.status_code': 'OK', 'app.order': 1 });
      api.trace.getTracer('app').startSpan('own', { kind: CLIENT, attributes: own }).end();
      cb(fail({ code: 13 }));
    }],
  });
  try {
    const written = await records(async () => {
      await svc.call('Internal');
      await spansOf('Internal');
    });
    const { server } = await spansOf('Internal');
    assert.deepEqual([server.attributes['rpc.status_code'], server.status.code, server.attributes['error.type'], server.attributes['app.order']], ['INTERNAL', ERROR, 'INTERNAL', 1]);
    assert.deepEqual(written.map((r) => r['rpc.status_code']), ['INTERNAL']);
    assert.deepEqual(exporter.getFinishedSpans().find((s) => s.name === 'own').attributes, own, 'recognized by its instrumentation, not by an attribute');
  } finally {
    svc.close();
  }
});

test('the status is the handler\'s answer, not what the application wrote on the span: both directions, and no record for a call that answered OK', async () => {
  setup();
  const span = () => api.trace.getActiveSpan();
  const svc = await grpcService({
    OkErrorName: [false, false, (_c, cb) => { span().setAttribute('grpc.error_name', 'DownstreamError'); cb(null, ONE); }],
    OkErrorKeys: [true, false, (c, cb) => onEnd(c, () => { cb(null, ONE); }) || span().setAttributes({ 'grpc.error_name': 'E', 'grpc.error_message': 'retry ok' })],
    OkStreamErrorKeys: [false, true, (c) => { span().setAttributes({ 'grpc.error_name': 'E', 'grpc.error_message': 'retry ok' }); c.write(ONE); c.end(); }],
    OkRecorded: [false, false, (_c, cb) => { span().recordException(new Error('cache miss, recovered')); cb(null, ONE); }],
    OkSetError: [false, false, (_c, cb) => { span().setStatus({ code: ERROR, message: 'degraded' }); cb(null, ONE); }],
    NoCodeAfterCode5: [false, false, (_c, cb) => { span().setAttribute('rpc.grpc.status_code', 5); cb(fail({})); }],
    NoCodeAfterCode0: [false, false, (_c, cb) => { span().setAttribute('rpc.grpc.status_code', 0); cb(fail({})); }],
    NoCodeAfterStatusAndCode: [false, false, (_c, cb) => { span().setStatus({ code: ERROR }).setAttribute('rpc.grpc.status_code', 5); setImmediate(() => cb(fail({}))); }],
    StreamNoCodeAfterCode5: [false, true, (c) => { span().setAttribute('rpc.grpc.status_code', 5); c.emit('error', fail({})); }],
    InternalAfterOk: [false, false, (_c, cb) => { span().setAttribute('rpc.grpc.status_code', 0); cb(fail({ code: 13 })); }],
  });
  try {
    for (const name of ['OkErrorName', 'OkErrorKeys', 'OkStreamErrorKeys', 'OkRecorded', 'OkSetError', 'NoCodeAfterCode5', 'NoCodeAfterCode0', 'NoCodeAfterStatusAndCode', 'StreamNoCodeAfterCode5', 'InternalAfterOk']) {
      let received;
      const written = await records(async () => {
        received = grpcStatusName((await svc.call(name)).code);
        await spansOf(name);
      });
      assert.equal(received, name.startsWith('Ok') ? 'OK' : name === 'InternalAfterOk' ? 'INTERNAL' : 'UNKNOWN', name);
      assert.equal((await spansOf(name)).server.attributes['rpc.status_code'], received, name);
      assert.deepEqual(written.map((r) => [r.msg, r['error.type'], r['rpc.status_code']]), received === 'OK' ? [] : [['server text', received, received]], name);
    }
  } finally {
    svc.close();
  }
});

test('an application\'s own SERVER span keeps its ERROR unless its gRPC status says the client was at fault', () => {
  setup();
  const tracer = api.trace.getTracer('app');
  for (const [attributes, code, type] of [
    [{ 'rpc.system': 'grpc', 'rpc.grpc.status_code': 13 }, ERROR, 'INTERNAL'],
    [{ 'rpc.system': 'grpc', 'rpc.grpc.status_code': 13, 'rpc.status_code': 'Internal' }, ERROR, 'INTERNAL'],
    [{ 'rpc.system': 'grpc', 'rpc.grpc.status_code': 13, 'rpc.status_code': '13' }, ERROR, 'INTERNAL'],
    [{ 'rpc.system.name': 'grpc', 'rpc.status_code': 'INTERNAL' }, ERROR, 'INTERNAL'],
    [{ 'rpc.system.name': 'grpc', 'rpc.status_code': 'internal' }, ERROR, '_OTHER'],
    [{ 'rpc.system.name': 'grpc', 'rpc.status_code': 'ERROR' }, ERROR, '_OTHER'],
    [{ 'rpc.system.name': 'grpc', 'rpc.status_code': '5' }, ERROR, '_OTHER'],
    [{ 'rpc.system.name': 'grpc', 'rpc.status_code': '017' }, ERROR, '_OTHER'],
    [{ 'rpc.system.name': 'grpc' }, ERROR, 'UNKNOWN'],
    [{ 'rpc.system': 'grpc', 'rpc.grpc.status_code': 5, 'rpc.status_code': 'NotFound' }, UNSET, undefined],
    [{ 'rpc.system.name': 'grpc', 'rpc.status_code': 'NOT_FOUND' }, UNSET, undefined],
    [{ 'rpc.system.name': 'grpc', 'rpc.status_code': '17' }, UNSET, undefined],
  ]) {
    exporter.reset();
    const span = tracer.startSpan('own', { kind: SERVER, attributes });
    span.setStatus({ code: ERROR, message: 'm' });
    span.end();
    const [got] = exporter.getFinishedSpans();
    assert.deepEqual([got.status.code, got.attributes['error.type']], [code, type], JSON.stringify(attributes));
  }
});

test('a failure of the helper\'s own rule never reaches the call, and is reported once per site with the type only', () => {
  setup();
  const ex = new InMemorySpanExporter();
  const provider = new TracerProvider({ spanProcessors: [new SimpleSpanProcessor({ exporter: ex })] });
  const tracer = detail.exceptionDetailTracerProvider(provider, GRPC).getTracer('t');
  const map = GrpcCall.prototype.map;
  const status = GrpcCall.prototype.status;
  const boom = () => {
    throw new RangeError('secret-of-the-call');
  };
  GrpcCall.prototype.map = boom;
  GrpcCall.prototype.status = boom;
  try {
    for (let i = 0; i < 3; i++) {
      const span = tracer.startSpan('s/M', { kind: SERVER });
      span.setAttributes({ 'rpc.system': 'grpc' }).setAttribute('a', i);
      span.end();
    }
    tracer.startSpan('s/M', { kind: SERVER, attributes: { 'rpc.system': 'grpc' } }).end();
  } finally {
    GrpcCall.prototype.map = map;
    GrpcCall.prototype.status = status;
  }
  assert.deepEqual(ex.getFinishedSpans().map((s) => s.attributes), [{ 'rpc.system': 'grpc', a: 0 }, { 'rpc.system': 'grpc', a: 1 }, { 'rpc.system': 'grpc', a: 2 }, { 'rpc.system': 'grpc' }]);
  const lines = diagnostics.filter((l) => l.includes('RangeError'));
  assert.ok(lines.some((l) => l.includes('v1.45 RPC keys')) && lines.some((l) => l.includes('rpc.status_code')), lines.join('\n'));
  assert.equal(new Set(lines).size, lines.length, 'once per site');
  assert.ok(!diagnostics.join('\n').includes('secret-of-the-call'));
});

test('a database or AWS span rule that throws never reaches the call: nothing unchecked is recorded, one line per rule', () => {
  setup();
  const ex = new InMemorySpanExporter();
  const provider = new TracerProvider({ spanProcessors: [new SimpleSpanProcessor({ exporter: ex })] });
  const boom = () => {
    throw new RangeError('secret-of-the-call');
  };
  const tracer = db.dbTracerProvider(provider, { legacyKeys: false, sanitizeAttributes: boom, spanName: boom, spanKind: boom }).getTracer('t');
  for (let i = 0; i < 3; i++) tracer.startSpan('SQS.SendMessage', { kind: CLIENT, attributes: { phone: '+1555' } }).setAttribute('phone', '+1555').end();
  assert.deepEqual(ex.getFinishedSpans().map((s) => [s.name, s.kind, s.attributes]), Array(3).fill(['SQS.SendMessage', CLIENT, {}]));
  const lines = diagnostics.filter((l) => l.includes('RangeError'));
  assert.equal(lines.length, 3, lines.join('\n'));
  assert.ok(!diagnostics.join('\n').includes('secret-of-the-call'));
});

// ── gRPC: trailers ──────────────────────────────────────────────────────

test('trailing metadata of unary and client-streaming handlers reaches the client (instrumentation-grpc drops it)', async () => {
  setup();
  const trailers = (value) => {
    const { Metadata } = require('@grpc/grpc-js');
    const m = new Metadata();
    m.set('x-trailer', value);
    return m;
  };
  const svc = await grpcService({
    Ok: [false, false, (_c, cb) => cb(null, ONE, trailers('unary'))],
    Failed: [false, false, (_c, cb) => cb(fail({ code: 5 }), null, trailers('failed'))],
    None: [false, false, (_c, cb) => cb(null, ONE)],
    Stream: [true, false, (c, cb) => onEnd(c, () => cb(null, ONE, trailers('stream')))],
  });
  try {
    const got = [];
    for (const name of ['Ok', 'Failed', 'None', 'Stream']) {
      const status = await svc.call(name);
      got.push([name, status.code, ...status.metadata.get('x-trailer')]);
    }
    assert.deepEqual(got, [['Ok', 0, 'unary'], ['Failed', 5, 'failed'], ['None', 0], ['Stream', 0, 'stream']]);
    assert.equal((await spansOf('Ok')).server.attributes['rpc.status_code'], 'OK');
  } finally {
    svc.close();
  }
});

test('a registration grpc-js refuses leaves the existing handler as it was: trailers, one SERVER span, also for a stream', async () => {
  setup();
  const grpc = require('@grpc/grpc-js');
  const { Metadata } = grpc;
  const trailers = new Metadata();
  trailers.set('x-trailer', 'first');
  const methods = { Unary: [false, false, (_c, cb) => cb(null, ONE, trailers)], Stream: [false, true, (c) => { c.write(ONE); c.end(trailers); }] };
  const svc = await grpcService(methods);
  try {
    for (const name of ['Unary', 'Stream']) {
      assert.throws(() => svc.server.addService({ [name]: svc.service[name] }, { [name]: () => undefined }), /already provided/, name);
      const status = await svc.call(name);
      assert.deepEqual(status.metadata.get('x-trailer'), ['first'], name);
      await spansOf(name);
      await wait(30);
      assert.equal(exporter.getFinishedSpans().filter((s) => s.kind === SERVER && s.name.endsWith(`/${name}`)).length, 1, name);
    }
  } finally {
    svc.close();
  }
});

test('seam: instrumentation-grpc still has _patchServer; without it one line says what may be lost', () => {
  const { GrpcInstrumentation } = require(GRPC);
  assert.equal(typeof GrpcInstrumentation.prototype._patchServer, 'function');
  const without = {};
  assert.equal(keepTrailers(without), without);
  keepTrailers({});
  const lines = diagnostics.filter((l) => l.includes('_patchServer'));
  assert.equal(lines.length, 1);
  assert.match(lines[0], /trailing metadata/);
});

// ── spans the helper did not create ─────────────────────────────────────

/** A no-op span object every call of an application's provider gets. */
const SHARED = {
  'the API class': () => api.trace.wrapSpanContext(api.INVALID_SPAN_CONTEXT),
  'another class': () => new (class AppNoopSpan {
    isRecording() { return false; }
    spanContext() { return api.INVALID_SPAN_CONTEXT; }
    setAttribute() { return this; }
    setAttributes() { return this; }
    setStatus() { return this; }
    addEvent() { return this; }
    updateName() { return this; }
    recordException() {}
    end() {}
  })(),
  'isRecording() throws': () => ({ isRecording() { throw new Error('no'); }, setAttribute() { return this; }, setAttributes() { return this; }, setStatus() { return this; }, addEvent() { return this; }, recordException() {}, spanContext: () => api.INVALID_SPAN_CONTEXT, end() {} }),
  'a frozen object': () => Object.freeze(api.trace.wrapSpanContext(api.INVALID_SPAN_CONTEXT)),
};

for (const [label, create] of Object.entries(SHARED)) {
  test(`a shared non-recording span (${label}) is never changed: 20 000 calls per wrapper`, async () => {
    setup();
    const shared = create();
    const before = Object.getOwnPropertyNames(shared);
    const provider = { getTracer: () => ({ startSpan: () => shared, startActiveSpan: (...args) => args.at(-1)(shared) }) };
    const wrapped = [
      ...['http', 'undici', 'express', 'grpc'].map((n) => detail.exceptionDetailTracerProvider(provider, `@opentelemetry/instrumentation-${n}`)),
      db.dbTracerProvider(provider, { legacyKeys: true, legacyStatement: true, sanitizeAttributes: (a) => a }),
      db.dbTracerProvider(provider, { legacyKeys: true, exceptionRecords: true }),
    ];
    const use = (span) => {
      span.setAttributes({ 'rpc.system': 'grpc' }).setAttribute('db.query.text', 'SELECT 1');
      span.setStatus({ code: UNSET });
      span.end();
    };
    for (const p of wrapped) {
      const tracer = p.getTracer('t');
      for (let i = 0; i < 10_000; i++) {
        use(tracer.startSpan('s', { kind: SERVER }));
        tracer.startActiveSpan('s', { kind: CLIENT }, use);
      }
    }
    assert.deepEqual(Object.getOwnPropertyNames(shared), before);
  });
}

/** A second copy of `@opentelemetry/api`, as an application with a nested install has. */
function secondApi(t) {
  const fs = require('node:fs');
  const path = require('node:path');
  const dir = fs.mkdtempSync(path.join(require('node:os').tmpdir(), 'api2-'));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const root = path.dirname(require.resolve('@opentelemetry/api')).replace(/([\\/]api)[\\/].*$/, '$1');
  const copy = path.join(dir, 'node_modules', '@opentelemetry', 'api');
  fs.cpSync(root, copy, { recursive: true, dereference: true, filter: (f) => !/\.(map|d\.[cm]?ts|mjs)$/.test(f) });
  const second = require(copy);
  assert.notEqual(second, api);
  return second;
}

const UNSAMPLED = { traceId: '0af7651916cd43dd8448eb211c80319c', spanId: 'b7ad6b7169203331', traceFlags: 0 };

/** An application's non-recording span class with private state. */
class AppSpan {
  #context = UNSAMPLED;
  isRecording() { return false; }
  spanContext() { return this.#context; }
  setAttribute() { return this; }
  setAttributes() { return this; }
  setStatus() { return this; }
  addEvent() { return this; }
  updateName() { return this; }
  recordException() {}
  end() {}
}

for (const [label, make] of [
  ['of a second copy of the API', (t) => secondApi(t).trace.wrapSpanContext(UNSAMPLED)],
  ['of an application\'s own class', () => new AppSpan()],
  ['of an application\'s own class, frozen', () => Object.freeze(new AppSpan())],
]) {
  test(`a failed unsampled call under a span ${label} still writes its record (gRPC, express, SQL), and the span is not changed`, async (t) => {
    const shared = make(t);
    const before = Reflect.ownKeys(shared);
    const provider = { getTracer: () => ({ startSpan: () => shared, startActiveSpan: (...args) => args.at(-1)(shared) }) };
    // Registered before setup(): the helper keeps it and binds its instrumentations to it.
    assert.ok(api.trace.setGlobalTracerProvider(provider));
    t.after(() => api.trace.disable());
    setup();
    const ids = { trace_id: UNSAMPLED.traceId, span_id: UNSAMPLED.spanId };
    let propagated;
    const svc = await grpcService({
      Internal: [false, false, (_c, cb) => {
        const carrier = {};
        api.propagation.inject(api.context.active(), carrier);
        propagated = carrier.traceparent;
        const active = api.trace.getActiveSpan();
        assert.equal(active instanceof shared.constructor, true);
        assert.equal(active.updateName('x'), active, 'a chained call stays on the span of this call');
        cb(fail({ code: 13 }));
      }],
    });
    try {
      const grpcRecords = await records(() => svc.call('Internal'));
      assert.deepEqual(grpcRecords.map((r) => [r.msg, r['error.type'], r['rpc.status_code'], { trace_id: r.trace_id, span_id: r.span_id }]), [['server text', 'INTERNAL', 'INTERNAL', ids]]);
      assert.equal(propagated, `00-${UNSAMPLED.traceId}-${UNSAMPLED.spanId}-00`);
    } finally {
      svc.close();
    }
    const failSpan = (tracer) => {
      const span = tracer.startSpan('x', { kind: SERVER });
      span.recordException(new Error('detail'));
      span.setStatus({ code: ERROR, message: 'detail' });
      span.end();
    };
    for (const tracer of [detail.exceptionDetailTracerProvider(provider, '@opentelemetry/instrumentation-express').getTracer('t'), db.dbTracerProvider(provider, { legacyKeys: true, exceptionRecords: true }).getTracer('t')]) {
      const written = await records(() => {
        failSpan(tracer);
        failSpan(tracer);
      });
      assert.deepEqual(written.map((r) => [r.msg, r.trace_id]), Array(2).fill(['detail', UNSAMPLED.traceId]));
    }
    assert.deepEqual(Reflect.ownKeys(shared), before, 'nothing is assigned to the shared object');
  });
}

for (const [label, shared] of [['the API class', api.trace.wrapSpanContext(UNSAMPLED)], ['an application\'s own class', new AppSpan()]]) {
  test(`a no-op tracer that returns the active span (${label}): nested calls do not stack, and an inner end() does not end the outer call`, async () => {
    setup();
    const provider = { getTracer: () => ({ startSpan: (_n, _o, context = api.context.active()) => api.trace.getSpan(context) ?? shared }) };
    const server = detail.exceptionDetailTracerProvider(provider, '@opentelemetry/instrumentation-http').getTracer('t');
    const sql = db.dbTracerProvider(provider, { legacyKeys: true, exceptionRecords: true }).getTracer('t');
    const redis = db.dbTracerProvider(provider, { legacyKeys: true }).getTracer('t');
    let context = api.ROOT_CONTEXT;
    for (let i = 0; i < 20_000; i++) {
      const span = sql.startSpan('q', {}, context);
      span.setAttribute('a', 1).setStatus({ code: UNSET });
      span.end();
      context = api.trace.setSpan(context, span);
    }
    const failed = (inner) => {
      const outer = server.startSpan('GET', { kind: SERVER }, api.ROOT_CONTEXT);
      outer.recordException(new Error('outer detail'));
      outer.setStatus({ code: ERROR, message: 'outer detail' });
      const child = inner(api.trace.setSpan(api.ROOT_CONTEXT, outer));
      assert.notEqual(child, outer);
      child.setStatus({ code: ERROR, message: 'inner detail' });
      child.end();
      outer.setAttribute('http.response.status_code', 503); // known only after the inner call
      outer.end();
    };
    const written = await records(() => {
      failed((c) => sql.startSpan('q', {}, c));
      failed((c) => redis.startSpan('GET', {}, c));
      failed((c) => server.startSpan('GET', { kind: CLIENT }, c));
    });
    const outer = ['outer detail', '503'];
    assert.deepEqual(written.map((r) => [r.msg, r['error.type']]), [['inner detail', '_OTHER'], outer, outer, outer]);
  });
}

// ── metrics ─────────────────────────────────────────────────────────────

test('SV4 db.client.connection.max is recorded as .limit; a disabled-metrics pattern on either name drops it, only in its scope', () => {
  const created = [];
  const instrument = { add: () => undefined, record: () => undefined };
  const create = (n) => {
    created.push(n);
    return instrument;
  };
  const meter = db.dbMeterProvider({ getMeter: () => ({ createUpDownCounter: create, createCounter: create, createHistogram: create, createGauge: create }) }, { legacyKeys: true, current: () => true }).getMeter('pg');
  for (const name of ['db.client.connection.max', 'db.client.connection.limit', 'db.client.connection.count']) meter.createUpDownCounter(name);
  assert.deepEqual(created, ['db.client.connection.limit', 'db.client.connection.limit', 'db.client.connection.count']);

  const metrics = (...names) => names.map((name) => ({ descriptor: { name } }));
  // SM14: the helper renames under its own scope; an application's own pg instrumentation keeps
  // instrumentation-pg's scope and the `.max` name, so the rule no longer keys on that name.
  const SQL = 'StaffOps.OtelHelper.Sql';
  const PG = '@opentelemetry/instrumentation-pg';
  const collected = {
    resource: {},
    scopeMetrics: [
      { scope: { name: SQL }, metrics: metrics('db.client.connection.limit', 'db.client.connection.count') },
      { scope: { name: 'app' }, metrics: metrics('db.client.connection.limit') },
      { scope: { name: PG }, metrics: metrics('db.client.connection.limit', 'db.client.connection.max') },
    ],
  };
  const left = (pattern) => withoutDropped(collected, (n) => globMatch(pattern, n)).scopeMetrics.map((s) => [s.scope.name, ...s.metrics.map((m) => m.descriptor.name)]);
  const sqlCount = [SQL, 'db.client.connection.count'];
  const app = ['app', 'db.client.connection.limit'];
  assert.deepEqual(left('db.client.connection.max'), [sqlCount, app, [PG, 'db.client.connection.limit']], 'an application\'s metric of the new name is not the renamed one');
  assert.deepEqual(left('*.max'), [sqlCount, app, [PG, 'db.client.connection.limit']]);
  assert.deepEqual(left('db.client.connection.limit'), [sqlCount, [PG, 'db.client.connection.max']]);
});

// ── traceparent ─────────────────────────────────────────────────────────

test('traceparent flags on the wire: 01 or 00, never the random-trace-id flag on a span of this SDK; with traces disabled the caller\'s header passes unchanged', async () => {
  const random = '00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-03';
  const seen = async (env, incoming) => {
    setup(env);
    let header;
    const target = http.createServer((req, res) => {
      if (req.url === '/in') {
        fetch(`http://127.0.0.1:${target.address().port}/out`).then((r) => r.text()).then(() => res.end());
        return;
      }
      header = req.headers.traceparent;
      res.end();
    });
    await new Promise((resolve) => target.listen(0, '127.0.0.1', resolve));
    const url = `http://127.0.0.1:${target.address().port}`;
    try {
      if (incoming === undefined) await (await fetch(`${url}/out`)).text();
      // A raw socket: no client instrumentation between the test and the header.
      else await new Promise((resolve, reject) => {
        const socket = require('node:net').connect(target.address().port, '127.0.0.1', () => socket.write(`GET /in HTTP/1.1\r\nhost: x\r\nconnection: close\r\ntraceparent: ${incoming}\r\n\r\n`));
        socket.on('error', reject).on('close', resolve).resume();
      });
    } finally {
      target.closeAllConnections();
      await new Promise((resolve) => target.close(resolve));
      await helper.shutdown();
      testing.reset();
      testing.setDiagnosticSink(() => undefined);
    }
    return header;
  };
  assert.match(await seen({}), /-01$/, 'a new sampled trace');
  assert.match(await seen({ OTEL_TRACES_SAMPLER: 'always_off' }), /-00$/, 'a new unsampled trace');
  assert.match(await seen({ OTEL_TRACES_SAMPLER: 'parentbased_always_on' }, random), /^00-0af7651916cd43dd8448eb211c80319c-(?!b7ad6b7169203331)[0-9a-f]{16}-01$/, 'a continued trace loses the flag');
  assert.equal(await seen({ OTEL_HELPER_DISABLED_SIGNALS: 'traces' }, random), random, 'no span of its own: passed on');
});
