'use strict';
// Disabled tracers (specs/scope-filter SF1–SF7, SF10; design SF-D4, SF-D6.c, SF-D9, SF-D11, SF-D12;
// task SFT6): the code option `disabledTracers`, decided in the helper's forwarding TracerProvider.

const test = require('node:test');
const assert = require('node:assert/strict');
const http = require('node:http');
const api = require('@opentelemetry/api');
const { InMemorySpanExporter, SimpleSpanProcessor, TracerProvider } = require('@opentelemetry/sdk-trace');
const helper = require('@staffops/otel-helper');
const testing = require('@staffops/otel-helper/testing');
const contrib = require('@staffops/otel-helper/internal/contrib');
const sf = require('../dist/internal/scope-filter.js');
const { ForwardingTracerProvider } = require('../dist/internal/forwarding.js');
const { setupFault } = require('../dist/internal/setup.js');

const { ERROR, UNSET } = api.SpanStatusCode;
const { SERVER, CLIENT } = api.SpanKind;
const KIOTA = ['@microsoft/kiota-http-fetchlibrary', '@microsoft/kiota-abstractions'];
const REMOTE = { traceId: '4bf92f3577b34da6a3ce929d0e0e4736', spanId: '00f067aa0ba902b7', traceFlags: 1, isRemote: true };

let exporter;
let lines;
let saved;

function baseEnv() {
  for (const k of Object.keys(process.env)) if (k.startsWith('OTEL_') || k === 'SERVICE_NAME' || k === 'ENVIRONMENT') delete process.env[k];
  process.env.OTEL_SERVICE_NAME = 'svc';
  process.env.OTEL_RESOURCE_ATTRIBUTES = 'deployment.environment.name=DEV';
  process.env.OTEL_HELPER_METRICS_PORT = '0';
  process.env.OTEL_METRICS_EXPORTER = 'none';
  process.env.OTEL_LOGS_EXPORTER = 'none';
}

/** setup() with an in-memory span exporter; returns what setup() returned. */
function setup(options = {}) {
  exporter = new InMemorySpanExporter();
  return helper.setup({ spanProcessors: [new SimpleSpanProcessor({ exporter })], ...options });
}

test.beforeEach(() => {
  saved = { ...process.env };
  baseEnv();
  testing.reset();
  lines = [];
  testing.setDiagnosticSink((line, meta) => lines.push({ line, level: meta?.level }));
});

test.afterEach(async () => {
  setupFault.at = undefined;
  await helper.shutdown().catch(() => undefined);
  testing.reset();
  api.trace.disable();
  for (const k of Object.keys(process.env)) if (!(k in saved)) delete process.env[k];
  Object.assign(process.env, saved);
});

const count = (substring) => lines.filter((l) => l.line.includes(substring)).length;
const names = () => exporter.getFinishedSpans().map((s) => s.name).sort();
const span = (name) => exporter.getFinishedSpans().find((s) => s.name === name);
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
async function until(pred, ms = 5000) {
  const deadline = Date.now() + ms;
  while (!pred() && Date.now() < deadline) await wait(20);
}

/** Runs fn with process.stdout captured; resolves to the helper's stdout records (JSON lines). */
async function stdoutRecords(fn) {
  const chunks = [];
  const original = process.stdout.write;
  process.stdout.write = (chunk, ...rest) => {
    const text = String(chunk);
    if (text.startsWith('{"time":')) {
      chunks.push(text);
      return true;
    }
    return original.call(process.stdout, chunk, ...rest);
  };
  try {
    await fn();
  } finally {
    process.stdout.write = original;
  }
  return chunks.flatMap((c) => c.split('\n')).filter((l) => l.startsWith('{"time":')).map((l) => JSON.parse(l));
}
const failureRecords = (records) => records.filter((r) => r.logger === 'otel-helper' && r.level === 'ERROR');

function listen(server) {
  return new Promise((resolve) => server.listen(0, '127.0.0.1', () => resolve(server.address().port)));
}

// ── matcher (unit) ──────────────────────────────────────────────────────

test('SF2 glob: anchored, case-sensitive, code points, * crosses / and ., ? is one character, brackets and regex characters literal (Go/Python parity)', () => {
  const cases = [
    ['parity.lib', 'parity.lib', true],
    ['parity.li', 'parity.lib', false],
    ['arity.lib', 'parity.lib', false],
    ['Parity.Lib', 'parity.lib', false],
    ['lib.*', 'lib.parity', true],
    ['a*c', 'a/b.c', true],
    ['github.com/microsoft/*', 'github.com/microsoft/kiota-http-go', true],
    ['parity.li?', 'parity.lib', true],
    ['parity.li?', 'parity.li', false],
    ['parity.li?', 'parity.libs', false],
    ['a?c', 'a😀c', true], // one code point, two UTF-16 units
    ['a??c', 'a😀c', false],
    ['[ab]', 'a', false],
    ['[ab]', '[ab]', true],
    ['a.c', 'abc', false],
    ['a+(b)|c^$\\', 'a+(b)|c^$\\', true],
    ['@microsoft/kiota-*', '@microsoft/kiota-http-fetchlibrary', true],
    ['*', '', true],
    ['?', '', false],
  ];
  for (const [pattern, name, want] of cases) {
    assert.equal(new sf.TracerMatcher([pattern]).disabled(name), want, `${pattern} vs ${name}`);
  }
});

test('SF2 glob: no catastrophic backtracking (linear-time matcher)', () => {
  const started = process.hrtime.bigint();
  assert.equal(new sf.TracerMatcher(['*a*a*a*a*a*a*a*a*b']).disabled('a'.repeat(20000)), false);
  assert.ok(Number(process.hrtime.bigint() - started) / 1e6 < 5000, 'took longer than 5 s');
});

test('SF2 SF10 names: undefined and null match as "" (as Python\'s falsy names); other non-strings never; StaffOps.OtelHelper.* is protected, case-sensitively', () => {
  const star = new sf.TracerMatcher(['*']);
  assert.equal(star.disabled(undefined), true);
  assert.equal(star.disabled(null), true);
  assert.equal(star.disabled(''), true);
  assert.equal(star.disabled(42), false);
  assert.equal(star.disabled({}), false);
  assert.equal(new sf.TracerMatcher(['x']).disabled(undefined), false);
  assert.equal(star.disabled('StaffOps.OtelHelper.Sql'), false);
  assert.equal(new sf.TracerMatcher(['StaffOps.OtelHelper.Sql']).disabled('StaffOps.OtelHelper.Sql'), false);
  assert.equal(star.disabled('staffops.otelhelper.Sql'), true, 'the prefix is case-sensitive');
  assert.equal(star.disabled('StaffOps.OtelHelper'), true, 'the prefix ends with the dot');
});

test('SF5 items: trimmed with the contract set, blanks ignored, duplicates collapsed, order kept; none usable → no matcher (SF1)', () => {
  assert.deepEqual(sf.normalizeTracerPatterns([' a ', '\v\fb\t', '', '  ', 'a', '\nb\r']), ['a', 'b']);
  assert.deepEqual(sf.normalizeTracerPatterns(undefined), []);
  assert.equal(sf.buildTracerMatcher(['', ' \t']), undefined);
  assert.equal(sf.buildTracerMatcher([]), undefined);
  assert.deepEqual(sf.buildTracerMatcher([' x ', 'x']).patterns, ['x']);
  assert.ok(Object.isFrozen(sf.buildTracerMatcher(['x']).patterns));
});

test('SF-D4 glob intersection: the protected-prefix check matches Go and Python', () => {
  const P = sf.PROTECTED_PATTERN;
  const cases = [
    ['*', P, true],
    ['**', P, true],
    ['StaffOps.*', P, true],
    ['S*', P, true],
    ['*.Sql', P, true],
    ['Staff?ps.OtelHelper.X', P, true],
    ['StaffOps.OtelHelper.Sql', P, true],
    ['StaffOps.OtelHelperX*', P, false],
    ['StaffOps.OtelHelper', P, false],
    ['lib.*', P, false],
    ['staffops.*', P, false],
    ['@microsoft/kiota-*', P, false],
    ['a?', '?b', true],
    ['a', '', false],
    ['', '', true],
    ['a😀', 'a?', true],
    ['a😀', 'a??', false],
  ];
  for (const [a, b, want] of cases) {
    assert.equal(sf.globIntersect(a, b), want, `${a} ∩ ${b}`);
    assert.equal(sf.globIntersect(b, a), want, `${b} ∩ ${a}`);
  }
});

// ── the disabled tracer (unit, SF3) ─────────────────────────────────────

test('SF3 disabled tracer: a new non-recording span with the parent context (active or explicit); invalid for root or no parent; never the parent object', () => {
  setup(); // the context manager, for the active-context form
  const T = sf.DISABLED_TRACER;
  const ctxOf = (sc) => api.trace.setSpanContext(api.ROOT_CONTEXT, sc);
  const parentCtx = ctxOf(REMOTE);
  const explicit = T.startSpan('x', {}, parentCtx);
  assert.deepEqual(explicit.spanContext(), REMOTE);
  assert.equal(explicit.isRecording(), false);
  const active = api.context.with(parentCtx, () => T.startSpan('x'));
  assert.deepEqual(active.spanContext(), REMOTE);
  // A non-recording parent span: a new object with its context, not the parent itself (SF-D6.b).
  const parentSpan = api.trace.wrapSpanContext(REMOTE);
  const child = T.startSpan('x', {}, api.trace.setSpan(api.ROOT_CONTEXT, parentSpan));
  assert.notEqual(child, parentSpan);
  assert.deepEqual(child.spanContext(), REMOTE);
  for (const options of [{ root: true }, { root: 1 }]) {
    assert.equal(api.isSpanContextValid(T.startSpan('x', options, parentCtx).spanContext()), false, JSON.stringify(options));
  }
  assert.equal(api.isSpanContextValid(T.startSpan('x', {}, api.ROOT_CONTEXT).spanContext()), false);
  assert.equal(api.isSpanContextValid(T.startSpan('x', {}, ctxOf({ ...REMOTE, spanId: '0000000000000000' })).spanContext()), false);
  assert.notEqual(T.startSpan('x', {}, parentCtx), T.startSpan('x', {}, parentCtx), 'a new object per call');
});

test('SF3 disabled tracer: startActiveSpan in the API\'s forms activates the span over the given or active context and returns fn\'s value', () => {
  setup(); // the context manager
  const T = sf.DISABLED_TRACER;
  const parentCtx = api.trace.setSpanContext(api.ROOT_CONTEXT, REMOTE);
  const seen = [];
  const fn = (s) => {
    seen.push([s.spanContext().spanId, api.trace.getActiveSpan() === s]);
    return 'r';
  };
  api.context.with(parentCtx, () => {
    assert.equal(T.startActiveSpan('a', fn), 'r');
    assert.equal(T.startActiveSpan('a', {}, fn), 'r');
    assert.equal(T.startActiveSpan('a', {}, undefined, fn), 'r');
  });
  assert.equal(T.startActiveSpan('a', {}, parentCtx, fn), 'r');
  assert.equal(T.startActiveSpan('a', { root: true }, parentCtx, (s) => s.spanContext().spanId), '0000000000000000');
  assert.deepEqual(seen, Array(4).fill([REMOTE.spanId, true]));
  assert.equal(T.startActiveSpan('a'), undefined);
  assert.equal(T.startActiveSpan('a', {}, parentCtx, 'not a function'), undefined);
});

test('SF3 calls on a disabled span change nothing, the parent span in particular', () => {
  setup({ disabledTracers: ['parity.lib'] });
  const parent = api.trace.getTracer('parity.app').startSpan('parity-parent');
  const lib = api.trace.getTracer('parity.lib').startSpan('lib', {}, api.trace.setSpan(api.ROOT_CONTEXT, parent));
  assert.notEqual(lib, parent);
  lib.setStatus({ code: ERROR, message: 'x' });
  lib.setAttribute('k', 'v');
  lib.setAttributes({ k2: 'v2' });
  lib.addEvent('e');
  lib.recordException(new Error('boom'));
  lib.updateName('renamed');
  lib.end();
  assert.equal(parent.isRecording(), true, 'the parent is not ended');
  parent.end();
  const [p] = exporter.getFinishedSpans();
  assert.equal(p.name, 'parity-parent');
  assert.equal(p.status.code, UNSET);
  assert.deepEqual(p.attributes, {});
  assert.deepEqual(p.events, []);
  assert.deepEqual(names(), ['parity-parent']);
});

// ── forwarding provider (unit, SF-D6.c) ─────────────────────────────────

test('SF-D6.c forwarder: setMatcher beside setDelegate; the same delegate with a new matcher re-derives; getDelegate keeps the provider identity', () => {
  const fw = new ForwardingTracerProvider();
  const got = [];
  const sdkTracer = { startSpan: () => 'sdk-span', startActiveSpan: () => 'sdk-active' };
  const delegate = { getTracer: (name) => (got.push(name), sdkTracer) };
  const tracer = fw.getTracer('lib');
  assert.equal(tracer.startSpan('s').isRecording(), false, 'no delegate: the no-op tracer');
  fw.setMatcher(new sf.TracerMatcher(['lib']));
  assert.equal(api.isSpanContextValid(tracer.startSpan('s').spanContext()), false, 'still no delegate: no-op');
  fw.setDelegate(delegate);
  assert.equal(fw.getDelegate(), delegate, 'releaseDelegate compares this by identity');
  assert.notEqual(tracer.startSpan('s'), 'sdk-span', 'disabled');
  assert.deepEqual(got, [], 'a disabled name never asks the delegate');
  fw.setMatcher(new sf.TracerMatcher(['other']));
  assert.equal(tracer.startSpan('s'), 'sdk-span', 'same delegate, another list: re-derived');
  assert.equal(tracer.startActiveSpan('s', () => 'x'), 'sdk-active');
  assert.deepEqual(got, ['lib']);
  fw.setMatcher(new sf.TracerMatcher(['lib']));
  assert.notEqual(tracer.startSpan('s'), 'sdk-span');
  assert.equal(fw.getMatcher().patterns[0], 'lib');
  fw.setMatcher(undefined);
  assert.equal(tracer.startSpan('s'), 'sdk-span');
  const kept = new sf.TracerMatcher(['other']);
  fw.setMatcher(kept);
  fw.setDelegate(undefined);
  assert.equal(fw.getMatcher(), kept, 'clearing the delegate (shutdown) keeps the matcher');
  assert.equal(api.isSpanContextValid(tracer.startSpan('s').spanContext()), false, 'no delegate: no-op');
  fw.setDelegate(delegate);
  assert.equal(tracer.startSpan('s'), 'sdk-span', 'the kept matcher applies to the next delegate');
});

// ── setup (integration) ─────────────────────────────────────────────────

test('SF5 validation: not an array of strings throws a TypeError naming the option before anything is installed', () => {
  for (const [value, message] of [
    ['parity.lib', /^setup\(\): disabledTracers must be an array of strings, got string$/],
    [{}, /disabledTracers must be an array of strings, got object/],
    [[1], /disabledTracers item #1 must be a string, got number/],
    [['a', null], /disabledTracers item #2 must be a string, got null/],
    // eslint-disable-next-line no-sparse-arrays -- a hole is not a string
    [[, 'a'], /disabledTracers item #1 must be a string, got undefined/],
  ]) {
    assert.throws(() => helper.setup({ disabledTracers: value }), (err) => err instanceof TypeError && message.test(err.message), String(value));
  }
  assert.equal(api.trace.getTracerProvider().getDelegate?.() instanceof ForwardingTracerProvider, false, 'nothing installed');
  assert.doesNotThrow(() => setup({ disabledTracers: undefined }));
});

test('SF5 each index is read once: a list whose items change on a second read is validated and applied as first read', () => {
  const reads = new Map();
  const target = ['parity.lib', 'other.lib'];
  const list = new Proxy(target, {
    get(t, prop, receiver) {
      if (typeof prop === 'string' && /^[0-9]+$/.test(prop)) {
        const n = (reads.get(prop) ?? 0) + 1;
        reads.set(prop, n);
        if (n > 1) return 42; // a second read would see a non-string
      }
      return Reflect.get(t, prop, receiver);
    },
  });
  assert.ok(Array.isArray(list));
  setup({ disabledTracers: list });
  assert.deepEqual([...reads.entries()], [['0', 1], ['1', 1]]);
  api.trace.getTracer('parity.lib').startSpan('a').end();
  api.trace.getTracer('other.lib').startSpan('b').end();
  api.trace.getTracer('kept').startSpan('c').end();
  assert.deepEqual(names(), ['c']);
});

test('SF1 no usable item: spans recorded as without the option, no INFO line, no warning', async () => {
  for (const list of [[], ['', '  ']]) {
    setup({ disabledTracers: list });
    api.trace.getTracer('parity.lib').startSpan('lib').end();
    assert.deepEqual(names(), ['lib']);
    assert.equal(count('disabled tracers:'), 0);
    assert.equal(api.trace.getTracerProvider().getDelegate().getMatcher(), undefined);
    await helper.shutdown();
  }
});

test('SF5 the list is a snapshot: changing the array after setup() changes nothing', () => {
  const list = ['parity.lib'];
  setup({ disabledTracers: list });
  list[0] = 'other';
  api.trace.getTracer('parity.lib').startSpan('lib').end();
  api.trace.getTracer('other').startSpan('other').end();
  assert.deepEqual(names(), ['other']);
});

test('SF3 SF7 Kiota-shaped calls: no Kiota span exported; the undici client span and the server span keep the caller as parent; one INFO line', async () => {
  for (const on of [false, true]) {
    lines = [];
    setup(on ? { disabledTracers: ['@microsoft/kiota-*'] } : {});
    const server = http.createServer((req, res) => res.end('ok'));
    const port = await listen(server);
    const app = api.trace.getTracer('app');
    await app.startActiveSpan('caller', async (caller) => {
      // As fetchRequestAdapter / a middleware handler / requestInformation do (KTS preview.114).
      await api.trace.getTracer(KIOTA[0]).startActiveSpan('GET - /items', async (s1) => {
        api.trace.getTracer(KIOTA[1]).startActiveSpan('setContentFromParsable', (s) => s.end());
        await api.trace.getTracer(KIOTA[0]).startActiveSpan('retryHandler - execute', async (s2) => {
          await (await fetch(`http://127.0.0.1:${port}/items`)).text();
          s2.end();
        });
        s1.end();
      });
      caller.end();
    });
    await until(() => exporter.getFinishedSpans().some((s) => s.kind === SERVER));
    server.close();
    const spans = exporter.getFinishedSpans();
    const client = spans.find((s) => s.kind === CLIENT);
    const srv = spans.find((s) => s.kind === SERVER);
    const callerId = span('caller').spanContext().spanId;
    assert.equal(srv.parentSpanContext.spanId, client.spanContext().spanId, 'the server span is a child of the client span (traceparent)');
    if (on) {
      assert.deepEqual(spans.filter((s) => KIOTA.includes(s.instrumentationScope.name)), []);
      assert.equal(client.parentSpanContext.spanId, callerId, 'the HTTP client span\'s parent is the caller');
      assert.equal(count('disabled tracers: "@microsoft/kiota-*"'), 1);
      assert.equal(lines.find((l) => l.line.includes('disabled tracers:')).level, 'info');
    } else {
      assert.equal(spans.filter((s) => KIOTA.includes(s.instrumentationScope.name)).length, 3);
      assert.equal(client.parentSpanContext.spanId, span('retryHandler - execute').spanContext().spanId, 'off: the client span\'s parent is a Kiota span');
      assert.equal(count('disabled tracers:'), 0);
    }
    await helper.shutdown();
  }
});

test('SF3 a tracer obtained before setup() follows the list; a re-setup after shutdown() with another list rebinds it (Python keeps the first setup\'s list)', async () => {
  const early = api.trace.getTracer('parity.lib');
  const other = api.trace.getTracer('other.lib');
  setup({ disabledTracers: ['parity.lib'] });
  early.startSpan('early').end();
  other.startSpan('other').end();
  assert.deepEqual(names(), ['other']);
  await helper.shutdown();
  setup({ disabledTracers: ['other.lib'] });
  early.startSpan('early').end();
  other.startSpan('other').end();
  assert.deepEqual(names(), ['early']);
  await helper.shutdown();
  setup();
  early.startSpan('early').end();
  other.startSpan('other').end();
  assert.deepEqual(names(), ['early', 'other'], 'no list: the earlier one is gone');
});

test('SF-D6.c a failed setup restores the previous matcher and reports no list it never applied', async () => {
  setup({ disabledTracers: ['first'] });
  await helper.shutdown();
  const fw = api.trace.getTracerProvider().getDelegate();
  lines = [];
  setupFault.at = (step) => {
    if (step === 'listener') throw new Error('injected');
  };
  assert.throws(() => setup({ disabledTracers: ['second'] }), /injected/);
  setupFault.at = undefined;
  assert.deepEqual(fw.getMatcher().patterns, ['first']);
  assert.equal(count('disabled tracers:'), 0);
  setup({ disabledTracers: ['third'] });
  assert.deepEqual(api.trace.getTracerProvider().getDelegate().getMatcher().patterns, ['third']);
  assert.equal(count('disabled tracers: "third"'), 1);
});

test('SF7 warnings once per setup: a *-only pattern and a pattern that can match the protected prefix (SF10)', async () => {
  for (let round = 0; round < 2; round++) {
    lines = [];
    setup({ disabledTracers: ['*', 'StaffOps.*', 'lib.*'] });
    assert.equal(count('disables every tracer'), 1);
    assert.equal(count('helper scope stays enabled'), 2);
    assert.equal(count('"StaffOps.*" can match a StaffOps.OtelHelper.* name; that helper scope stays enabled'), 1);
    assert.equal(count('disabled tracers: "*", "StaffOps.*", "lib.*"'), 1);
    assert.ok(lines.every((l) => l.line.startsWith('otelhelper: ')));
    api.trace.getTracer('StaffOps.OtelHelper.Parity').startSpan('protected').end();
    api.trace.getTracer('anything').startSpan('gone').end();
    assert.deepEqual(names(), ['protected']);
    await helper.shutdown();
  }
});

test('SF4 traces disabled or SDK disabled: the option is validated and accepted, and writes nothing', async () => {
  for (const [options, env] of [[{ disabledSignals: ['traces'] }, {}], [{}, { OTEL_HELPER_DISABLED_SIGNALS: 'traces' }], [{}, { OTEL_SDK_DISABLED: 'true' }]]) {
    lines = [];
    Object.assign(process.env, env);
    setup({ ...options, disabledTracers: ['*'] });
    assert.equal(count('tracer'), 0, JSON.stringify(lines));
    assert.throws(() => helper.setup({ disabledTracers: 'x' }), TypeError, 'validated even when a setup is active');
    await helper.shutdown();
    for (const k of Object.keys(env)) delete process.env[k];
  }
  // Traces off with a foreign global TracerProvider: no "has no effect" warning either (SF4).
  testing.reset();
  api.trace.disable();
  testing.setDiagnosticSink((line, meta) => lines.push({ line, level: meta?.level }));
  lines = [];
  assert.equal(api.trace.setGlobalTracerProvider(new TracerProvider()), true);
  const resolved = setup({ disabledSignals: ['traces'], disabledTracers: ['parity.lib'] });
  assert.ok(resolved.inactiveSignals.includes('traces'), 'the foreign provider is kept');
  assert.equal(count('has no effect'), 0, JSON.stringify(lines));
  assert.equal(count('tracer'), 0, JSON.stringify(lines));
});

test('SF7 a foreign global TracerProvider: the option is warned to have no effect (no INFO line); replaceGlobals applies it', async () => {
  const foreignExporter = new InMemorySpanExporter();
  api.trace.setGlobalTracerProvider(new TracerProvider({ spanProcessors: [new SimpleSpanProcessor({ exporter: foreignExporter })] }));
  setup({ disabledTracers: ['parity.lib'] });
  assert.equal(count('disabledTracers has no effect: the global TracerProvider is not the helper\'s (pass replaceGlobals: true to replace it)'), 1);
  assert.equal(count('disabled tracers:'), 0);
  api.trace.getTracer('parity.lib').startSpan('lib').end();
  assert.deepEqual(foreignExporter.getFinishedSpans().map((s) => s.name), ['lib'], 'not filtered');
  await helper.shutdown();
  lines = [];
  setup({ disabledTracers: ['parity.lib'], replaceGlobals: true });
  assert.equal(count('has no effect'), 0);
  assert.equal(count('disabled tracers: "parity.lib"'), 1);
  api.trace.getTracer('parity.lib').startSpan('lib').end();
  assert.deepEqual(names(), []);
});

test('SF6 no environment variable is read for the option', () => {
  process.env.OTEL_HELPER_DISABLED_TRACERS = 'parity.lib';
  process.env.OTEL_DISABLED_TRACERS = 'parity.lib';
  setup();
  api.trace.getTracer('parity.lib').startSpan('lib').end();
  assert.deepEqual(names(), ['lib']);
});

test('SF3 a log record written under a disabled span carries the parent\'s ids', async () => {
  setup({ disabledTracers: ['parity.lib'] });
  const logger = helper.createLogger({ name: 'app' });
  const parent = api.trace.getTracer('parity.app').startSpan('parity-parent');
  const records = await stdoutRecords(() => {
    api.context.with(api.trace.setSpan(api.ROOT_CONTEXT, parent), () => {
      api.trace.getTracer('parity.lib').startActiveSpan('lib', (s) => {
        logger.info('inside');
        s.end();
      });
    });
  });
  parent.end();
  const r = records.find((x) => x.msg === 'inside');
  assert.deepEqual([r.trace_id, r.span_id], [parent.spanContext().traceId, parent.spanContext().spanId]);
});

test('SF4 SF-D12 explicit failure APIs with a disabled tracer: one record with the parent\'s ids; the parent is not marked', async () => {
  setup({ disabledTracers: ['parity.lib'] });
  const lib = api.trace.getTracer('parity.lib');
  const parent = api.trace.getTracer('parity.app').startSpan('parity-parent');
  const pctx = api.trace.setSpan(api.ROOT_CONTEXT, parent);
  const ids = [parent.spanContext().traceId, parent.spanContext().spanId];
  const records = failureRecords(await stdoutRecords(async () => {
    await api.context.with(pctx, async () => {
      assert.throws(() => helper.withSpan('sync', () => { throw new TypeError('one'); }, { tracer: lib }), /one/);
      await assert.rejects(helper.withSpan('async', async () => { throw new RangeError('two'); }, { tracer: lib }), /two/);
      const s = lib.startSpan('explicit');
      helper.recordFailure(new Error('three'), s);
      lib.startActiveSpan('active', (a) => {
        helper.recordFailure(new SyntaxError('four'));
        a.end();
      });
    });
  }));
  parent.end();
  assert.deepEqual(records.map((r) => [r.msg, r['exception.type'], r.trace_id, r.span_id]), [
    ['one', 'TypeError', ...ids],
    ['two', 'RangeError', ...ids],
    ['three', 'Error', ...ids],
    ['four', 'SyntaxError', ...ids],
  ]);
  assert.deepEqual(names(), ['parity-parent']);
  const p = span('parity-parent');
  assert.equal(p.status.code, UNSET, 'the parent is not marked');
  assert.equal(p.attributes['error.type'], undefined);
});

test('SFT6 @opentelemetry/instrumentation-undici listed: no client span, no record either way (A37 client rule); the server span\'s parent is the caller', async () => {
  for (const on of [false, true]) {
    setup(on ? { disabledTracers: ['@opentelemetry/instrumentation-undici'] } : {});
    const server = http.createServer((req) => req.socket.destroy());
    const port = await listen(server);
    const records = failureRecords(await stdoutRecords(async () => {
      await api.trace.getTracer('app').startActiveSpan('caller', async (caller) => {
        await fetch(`http://127.0.0.1:${port}/x`).catch(() => undefined);
        caller.end();
      });
      await until(() => exporter.getFinishedSpans().some((s) => s.kind === SERVER));
      await wait(50);
    }));
    server.close();
    const spans = exporter.getFinishedSpans();
    assert.deepEqual(records, [], 'the A37 client rule writes no record');
    const srv = spans.find((s) => s.kind === SERVER);
    if (on) {
      assert.equal(spans.filter((s) => s.instrumentationScope.name === '@opentelemetry/instrumentation-undici').length, 0);
      assert.equal(srv.parentSpanContext.spanId, span('caller').spanContext().spanId);
    } else {
      const client = spans.find((s) => s.instrumentationScope.name === '@opentelemetry/instrumentation-undici');
      assert.equal(client.status.code, ERROR);
      assert.equal(srv.parentSpanContext.spanId, client.spanContext().spanId);
    }
    await helper.shutdown();
  }
});

async function expressFailure(options) {
  setup(options);
  const express = require('express');
  const app = express();
  app.post('/orders/:id', (req) => {
    throw new TypeError(`order ${req.params.id}`);
  });
  // eslint-disable-next-line no-unused-vars
  app.use((err, _req, res, _next) => res.status(500).end('failed'));
  const server = http.createServer(app);
  const port = await listen(server);
  const records = failureRecords(await stdoutRecords(async () => {
    await new Promise((resolve, reject) => {
      const req = http.request({ host: '127.0.0.1', port, path: '/orders/42', method: 'POST', agent: false, headers: { traceparent: `00-${REMOTE.traceId}-${REMOTE.spanId}-01` } }, (res) => {
        res.resume();
        res.on('end', resolve);
      });
      req.on('error', reject);
      req.end();
    });
    await until(() => exporter.getFinishedSpans().some((s) => s.kind === SERVER) || options.disabledTracers?.includes('@opentelemetry/instrumentation-http'));
    await wait(50);
  }));
  server.close();
  return records;
}

test('SF-D12 owner ruling: a disabled server scope keeps the one server failure record (express and http listed), in the disabled span\'s context', async () => {
  const off = await expressFailure({});
  const handler = exporter.getFinishedSpans().find((s) => s.name.startsWith('request handler'));
  assert.deepEqual(off.map((r) => [r.msg, r.span_id]), [['order 42', handler.spanContext().spanId]]);
  await helper.shutdown();

  const express = await expressFailure({ disabledTracers: ['@opentelemetry/instrumentation-express'] });
  const srv = exporter.getFinishedSpans().find((s) => s.kind === SERVER);
  assert.equal(exporter.getFinishedSpans().filter((s) => s.instrumentationScope.name === '@opentelemetry/instrumentation-express').length, 0);
  assert.deepEqual(express.map((r) => [r.msg, r['exception.type'], r.span_id]), [['order 42', 'TypeError', srv.spanContext().spanId]], 'one record, under the HTTP server span');
  await helper.shutdown();

  const both = await expressFailure({ disabledTracers: ['@opentelemetry/instrumentation-express', '@opentelemetry/instrumentation-http'] });
  assert.equal(exporter.getFinishedSpans().filter((s) => s.kind === SERVER).length, 0);
  assert.deepEqual(both.map((r) => [r.msg, r.trace_id, r.span_id]), [['order 42', REMOTE.traceId, REMOTE.spanId]], 'one record, in the inbound parent\'s context');
});

test('SF-D12 owner ruling: a disabled gRPC scope keeps one server record per failed call (INTERNAL), none for NOT_FOUND', async () => {
  for (const on of [false, true]) {
    setup(on ? { disabledTracers: ['@opentelemetry/instrumentation-grpc'] } : {});
    const grpc = require('@grpc/grpc-js');
    const identity = (b) => b;
    const P = '/sft6.v1.Svc/';
    const def = (path) => ({ path, requestStream: false, responseStream: false, requestSerialize: identity, requestDeserialize: identity, responseSerialize: identity, responseDeserialize: identity });
    const server = new grpc.Server();
    server.addService(
      { Internal: def(`${P}Internal`), NotFound: def(`${P}NotFound`) },
      {
        Internal: (_call, cb) => cb(Object.assign(new Error('internal failure'), { code: grpc.status.INTERNAL })),
        NotFound: (_call, cb) => cb(Object.assign(new Error('missing'), { code: grpc.status.NOT_FOUND })),
      },
    );
    const port = await new Promise((resolve, reject) => server.bindAsync('127.0.0.1:0', grpc.ServerCredentials.createInsecure(), (err, p) => (err ? reject(err) : resolve(p))));
    const client = new grpc.Client(`127.0.0.1:${port}`, grpc.credentials.createInsecure());
    const unary = (name) => new Promise((resolve) => client.makeUnaryRequest(P + name, identity, identity, Buffer.alloc(0), (err) => resolve(err?.code ?? 0)));
    let caller;
    let records;
    try {
      records = failureRecords(await stdoutRecords(async () => {
        await api.trace.getTracer('app').startActiveSpan('caller', async (s) => {
          caller = s;
          assert.equal(await unary('Internal'), grpc.status.INTERNAL);
          assert.equal(await unary('NotFound'), grpc.status.NOT_FOUND);
          s.end();
        });
        if (!on) await until(() => exporter.getFinishedSpans().filter((s) => s.name.startsWith('sft6.v1.Svc/')).length >= 4);
        await wait(50);
      }));
    } finally {
      client.close();
      server.forceShutdown();
    }
    const ours = exporter.getFinishedSpans().filter((s) => s.name.startsWith('sft6.v1.Svc/'));
    assert.deepEqual(records.map((r) => [r.msg, r['error.type']]), [['internal failure', 'INTERNAL']], 'one record per failed call');
    if (on) {
      assert.deepEqual(ours, []);
      assert.equal(records[0].span_id, caller.spanContext().spanId, 'the disabled server span carries the caller\'s context (through the disabled client span)');
    } else {
      const srv = ours.find((s) => s.name === 'sft6.v1.Svc/Internal' && s.kind === SERVER);
      assert.equal(records[0].span_id, srv.spanContext().spanId);
    }
    await helper.shutdown();
  }
});

test('SF10 a pattern on an opt-in package\'s former upstream scope name leaves its re-scoped spans recorded; the application\'s own tracer of that name is disabled', async () => {
  let bound;
  const child = {
    instrumentationName: '@opentelemetry/instrumentation-pg',
    enable() {},
    disable() {},
    setTracerProvider(p) {
      bound = p;
    },
    setMeterProvider() {},
    getConfig: () => ({}),
    setConfig() {},
  };
  const registry = contrib.contribRegistry({
    name: '@staffops/otel-helper-sfttest',
    version: '9.9.9',
    libraries: ['pg'],
    contrib: { pg: '@opentelemetry/instrumentation-pg' },
    packages: { pg: ['node:fs'] },
    build: () => child,
    patchedFiles: { pg: [] },
    scope: contrib.SQL_SCOPE,
    tracerProvider: (_library, provider) => provider,
    meterProvider: (_library, provider) => provider,
  });
  setup({ disabledTracers: ['@opentelemetry/instrumentation-pg', '@opentelemetry/*'], instrumentations: [registry.instrument({})] });
  bound.getTracer('@opentelemetry/instrumentation-pg', '0.1.0').startSpan('SELECT').end();
  api.trace.getTracer('@opentelemetry/instrumentation-pg').startSpan('app-own').end();
  assert.deepEqual(exporter.getFinishedSpans().map((s) => [s.name, s.instrumentationScope.name]), [['SELECT', contrib.SQL_SCOPE]]);
});

test('SF2 an untyped getTracer() (undefined name) is matched as "" by *', () => {
  setup({ disabledTracers: ['*'] });
  api.trace.getTracer(undefined).startSpan('unnamed').end();
  api.trace.getTracer('').startSpan('empty').end();
  assert.deepEqual(names(), []);
});

test('SF-D12 owner ruling: node:http listed, a request listener that throws (A68) still writes one record, in the inbound parent\'s context', async () => {
  for (const on of [false, true]) {
    setup(on ? { disabledTracers: ['@opentelemetry/instrumentation-http'] } : {});
    const boom = new TypeError('listener failed');
    const server = http.createServer(() => {
      throw boom;
    });
    const caught = new Promise((resolve) => {
      const others = process.listeners('uncaughtException');
      process.removeAllListeners('uncaughtException');
      process.once('uncaughtException', (err) => {
        for (const l of others) process.on('uncaughtException', l);
        resolve(err);
      });
    });
    const port = await listen(server);
    const records = failureRecords(await stdoutRecords(async () => {
      const req = http.get({ host: '127.0.0.1', port, path: '/x', agent: false, headers: { traceparent: `00-${REMOTE.traceId}-${REMOTE.spanId}-01` } });
      req.on('error', () => undefined);
      assert.equal(await caught, boom);
      req.destroy();
      server.closeAllConnections();
      await new Promise((resolve) => server.close(resolve));
    }));
    const servers = exporter.getFinishedSpans().filter((s) => s.kind === SERVER);
    const ids = on ? [REMOTE.traceId, REMOTE.spanId] : [servers[0].spanContext().traceId, servers[0].spanContext().spanId];
    assert.equal(servers.length, on ? 0 : 1);
    assert.deepEqual(records.map((r) => [r.msg, r['exception.type'], r.trace_id, r.span_id]), [[boom.message, 'TypeError', ...ids]]);
    await helper.shutdown();
  }
});

test('SF-D12 owner ruling: gRPC scope listed, an Internal handler that throws (A68) gives exactly one record with the caller\'s ids', async () => {
  for (const on of [false, true]) {
    setup(on ? { disabledTracers: ['@opentelemetry/instrumentation-grpc'] } : {});
    const grpc = require('@grpc/grpc-js');
    const identity = (b) => b;
    const boom = new RangeError('handler threw');
    const def = { path: '/sft6a68.v1.Svc/Internal', requestStream: false, responseStream: false, requestSerialize: identity, requestDeserialize: identity, responseSerialize: identity, responseDeserialize: identity };
    const server = new grpc.Server();
    server.addService({ Internal: def }, { Internal: () => { throw boom; } });
    const port = await new Promise((resolve, reject) => server.bindAsync('127.0.0.1:0', grpc.ServerCredentials.createInsecure(), (err, p) => (err ? reject(err) : resolve(p))));
    const client = new grpc.Client(`127.0.0.1:${port}`, grpc.credentials.createInsecure());
    let caller;
    let code;
    let records;
    try {
      records = failureRecords(await stdoutRecords(async () => {
        await api.trace.getTracer('app').startActiveSpan('caller', async (s) => {
          caller = s;
          code = await new Promise((resolve) => client.makeUnaryRequest(def.path, identity, identity, Buffer.alloc(0), (err) => resolve(err?.code ?? 0)));
          s.end();
        });
        if (!on) await until(() => exporter.getFinishedSpans().filter((x) => x.kind === SERVER).length >= 1);
        await wait(50);
      }));
    } finally {
      client.close();
      server.forceShutdown();
    }
    assert.equal(code, grpc.status.UNKNOWN);
    const servers = exporter.getFinishedSpans().filter((x) => x.kind === SERVER);
    assert.equal(servers.length, on ? 0 : 1);
    const ids = on ? [caller.spanContext().traceId, caller.spanContext().spanId] : [servers[0].spanContext().traceId, servers[0].spanContext().spanId];
    assert.deepEqual(records.map((r) => [r.msg, r['exception.type'], r['error.type'], r.trace_id, r.span_id]), [[boom.message, 'RangeError', 'UNKNOWN', ...ids]]);
    await helper.shutdown();
  }
});

test('SF-D12 limitation (health paths): with the http server scope listed, a span a health handler starts is recorded (off: dropped with the server span)', async () => {
  for (const on of [false, true]) {
    setup(on ? { disabledTracers: ['@opentelemetry/instrumentation-http'] } : {});
    const server = http.createServer((req, res) => {
      api.trace.getTracer('app').startSpan('health-check-work').end();
      res.end('ok');
    });
    const port = await listen(server);
    await (await fetch(`http://127.0.0.1:${port}/healthz`)).text();
    await wait(50);
    server.close();
    const spans = exporter.getFinishedSpans();
    assert.equal(spans.some((x) => x.kind === SERVER), false, 'the health server span is never recorded');
    assert.equal(spans.some((x) => x.name === 'health-check-work'), on);
    await helper.shutdown();
  }
});
