'use strict';
// A71 (design D15, amendment 2026-12-09): every helper failure text has at most 4096 characters, masked first, cut
// after, never inside a surrogate pair or a percent escape; a stack above 12 KiB keeps its header and 8 KiB of frames.

const test = require('node:test');
const assert = require('node:assert/strict');
const api = require('@opentelemetry/api');
const { InMemorySpanExporter, SimpleSpanProcessor } = require('@opentelemetry/sdk-trace');
const helper = require('@staffops/otel-helper');
const testing = require('@staffops/otel-helper/testing');
const { cutText, cutEnd, CUT_MARKER, MAX_TEXT, boundStack } = require('../dist/internal/text-bound.js');
const { exceptionRecord } = require('../dist/internal/failure.js');
const { safeText } = require('../dist/internal/credentials.js');

const X = (n) => 'x'.repeat(n);

test('A71 cutText: the bound, the marker, the back-off, a second pass', () => {
  const cases = [
    ['boom', 'boom'],
    ['', ''],
    [X(MAX_TEXT), X(MAX_TEXT)],
    [X(MAX_TEXT + 1), X(MAX_TEXT) + CUT_MARKER],
    [X(1e6), X(MAX_TEXT) + CUT_MARKER],
    [`${X(MAX_TEXT - 1)}😀${X(9)}`, X(MAX_TEXT - 1) + CUT_MARKER], // the pair crosses the cut
    [`${X(MAX_TEXT - 2)}😀${X(9)}`, `${X(MAX_TEXT - 2)}😀${CUT_MARKER}`],
    [`${X(MAX_TEXT - 1)}%41x`, X(MAX_TEXT - 1) + CUT_MARKER],
    [`${X(MAX_TEXT - 2)}%41x`, X(MAX_TEXT - 2) + CUT_MARKER],
    [`${X(MAX_TEXT - 3)}%41x`, `${X(MAX_TEXT - 3)}%41${CUT_MARKER}`],
    [X(MAX_TEXT) + CUT_MARKER, X(MAX_TEXT) + CUT_MARKER],
    [X(MAX_TEXT - 2) + CUT_MARKER, X(MAX_TEXT - 2) + CUT_MARKER],
    [X(MAX_TEXT + 1) + CUT_MARKER, X(MAX_TEXT) + CUT_MARKER],
    [`${X(MAX_TEXT - 2)}%%x`, X(MAX_TEXT - 2) + CUT_MARKER], // review L5: no % is kept
    [`${X(MAX_TEXT - 4)}%4%%x`, X(MAX_TEXT - 4) + CUT_MARKER],
    [`${X(MAX_TEXT - 5)}%41%4x`, `${X(MAX_TEXT - 5)}%41${CUT_MARKER}`],
  ];
  for (const [text, want] of cases) {
    assert.equal(cutText(text), want, `${text.length}`);
    assert.equal(cutText(want), want, 'a second pass changes nothing');
  }
  assert.equal(cutText('short', MAX_TEXT, true), `short${CUT_MARKER}`);
  assert.equal(cutEnd('abc', 10), 3);
  const huge = '%'.repeat(5e7);
  const start = process.hrtime.bigint();
  for (let i = 0; i < 100; i++) cutText(huge);
  assert.ok(Number(process.hrtime.bigint() - start) / 1e9 < 0.5, 'the cut does not read the text');
});

test('A71 the A52 texts never end inside an escape', () => {
  const got = safeText(`${X(MAX_TEXT - 1)}%41${X(10)}`);
  assert.equal(got, X(MAX_TEXT - 1) + CUT_MARKER);
  assert.equal(cutText(got), got, 'the record channel keeps it');
});

test('A71 exceptionRecord: the body, exception.message and the stack are bounded; an ordinary error as before', () => {
  const big = new Error(X(1e6));
  const { body, attributes } = exceptionRecord(big, 'Error');
  assert.equal(body, X(MAX_TEXT) + CUT_MARKER);
  assert.equal(attributes['exception.message'], body);
  const stack = attributes['exception.stacktrace'];
  assert.ok(stack.length <= (12 << 10) + 64, `${stack.length}`);
  assert.ok(stack.startsWith(`Error: ${X(MAX_TEXT)}${CUT_MARKER}\n    at `), stack.slice(0, 60));
  const small = new Error('boom');
  assert.deepEqual(exceptionRecord(small, 'Error').attributes, { 'exception.type': 'Error', 'exception.message': 'boom', 'exception.stacktrace': small.stack });
});

test('A71 boundStack: frames up to 8 KiB, a custom stack without the message, linear work', () => {
  const frames = Array.from({ length: 2000 }, (_, i) => `    at f${i} (file.js:${i}:1)`).join('\n');
  const stack = `TypeError: boom\n${frames}`;
  const got = boundStack(stack, 'boom');
  assert.ok(got.startsWith('TypeError: boom\n    at f0 (file.js:0:1)') && got.endsWith('    ...frames elided by otel-helper...'));
  assert.ok(got.length < 8192 + 100);
  const custom = `${X(20000)}\n${frames}`;
  const other = boundStack(custom, 'not in it');
  assert.ok(other.startsWith(X(MAX_TEXT) + CUT_MARKER + '\n    at f0'));
  assert.equal(boundStack('short', 'm'), 'short');
  const start = process.hrtime.bigint();
  boundStack(`Error: ${'a'.repeat(5e6)}\n${frames}`, 'a'.repeat(5e6));
  boundStack(`${'    at '.repeat(5e5)}`, 'x');
  assert.ok(Number(process.hrtime.bigint() - start) / 1e9 < 2);
});

test('A71 review L4: the message is looked for near the start only; a near miss costs little', () => {
  const frames = Array.from({ length: 2000 }, (_, i) => `    at f${i} (file.js:${i}:1)`).join('\n');
  const start = process.hrtime.bigint();
  const got = boundStack(`${'a'.repeat(5e6)}\n${frames}`, `${'a'.repeat(1e6)}b`);
  assert.ok(Number(process.hrtime.bigint() - start) / 1e9 < 1);
  assert.ok(got.startsWith(X(0) + 'a'.repeat(MAX_TEXT) + CUT_MARKER + '\n    at f0'));
  // A message quoted far from the start is not found: the first line is cut instead.
  const late = boundStack(`Error: ${'p'.repeat(3000)} ${'m'.repeat(20000)}\n${frames}`, 'm'.repeat(20000));
  assert.ok(late.startsWith(`Error: ${'p'.repeat(3000)} `) && late.includes(CUT_MARKER));
});

// ── through the helper ──────────────────────────────────────────────────

let saved;
let exporter;

test.beforeEach(() => {
  saved = { ...process.env };
  for (const k of Object.keys(process.env)) if (k.startsWith('OTEL_') || k === 'SERVICE_NAME' || k === 'ENVIRONMENT') delete process.env[k];
  Object.assign(process.env, { OTEL_SERVICE_NAME: 'svc', OTEL_RESOURCE_ATTRIBUTES: 'deployment.environment.name=DEV', OTEL_HELPER_METRICS_PORT: '0', OTEL_METRICS_EXPORTER: 'none', OTEL_LOGS_EXPORTER: 'none' });
  testing.reset();
  testing.setDiagnosticSink(() => undefined);
  exporter = new InMemorySpanExporter();
  helper.setup({ spanProcessors: [new SimpleSpanProcessor({ exporter })] });
});

test.afterEach(async () => {
  await helper.shutdown().catch(() => undefined);
  testing.reset();
  for (const k of Object.keys(process.env)) if (!(k in saved)) delete process.env[k];
  Object.assign(process.env, saved);
});

async function records(fn) {
  const chunks = [];
  const original = process.stdout.write;
  process.stdout.write = (chunk) => {
    chunks.push(String(chunk));
    return true;
  };
  try {
    await fn();
  } catch {
    // the application's error
  } finally {
    process.stdout.write = original;
  }
  return chunks.flatMap((c) => c.split('\n')).filter((l) => l.startsWith('{"time":')).map((l) => JSON.parse(l)).filter((l) => l.level === 'ERROR');
}

test('A71 recordFailure, withSpan and a gRPC-style text: one bounded record each', async () => {
  const lines = await records(async () => {
    helper.recordFailure(new Error(`GET /o?sig=s3cr3t ${X(1e6)}`));
    await helper.withSpan('op', async () => {
      throw new RangeError(X(2e5));
    });
  });
  assert.equal(lines.length, 2);
  for (const line of lines) {
    assert.ok(line.msg.length === MAX_TEXT + CUT_MARKER.length && line.msg.endsWith(CUT_MARKER), `${line.msg.length}`);
    assert.equal(line['exception.message'], line.msg);
    assert.ok(line['exception.stacktrace'].length < (12 << 10) + 4096, `${line['exception.stacktrace'].length}`);
  }
  assert.ok(api.trace);
});

test('A71 review L6: a stack an extension adds to a record is bounded at the record channel', async () => {
  const { emitFailureRecord } = require('../dist/internal/logging.js');
  const frames = Array.from({ length: 3000 }, (_, i) => `    at f${i} (file.js:${i}:1)`).join('\n');
  const lines = await records(() => {
    emitFailureRecord('otel-helper', 'm', { 'exception.type': 'E', 'exception.message': 'm', 'exception.stacktrace': `E: m\n${frames}` }, api.context.active());
  });
  assert.equal(lines.length, 1);
  const stack = lines[0]['exception.stacktrace'];
  assert.ok(stack.startsWith('E: m\n    at f0') && stack.endsWith('    ...frames elided by otel-helper...') && stack.length < 8192 + 100, `${stack.length}`);
});
