'use strict';

const assert = require('node:assert/strict');
const { test } = require('node:test');

const {
  DEFAULT_RUN, LANG, MAX_SECONDS, envOr, parseHostPort, portEnv, readSecretFile, requireEnv, resetWarnings, runId, secondsEnv,
} = require('../lib/config');

test('LANG is node', () => {
  assert.equal(LANG, 'node');
});

test('runId reads otel_libs.run from OTEL_RESOURCE_ATTRIBUTES', () => {
  const env = { OTEL_RESOURCE_ATTRIBUTES: 'deployment.environment.name=dev, otel_libs.run=20261116t1812' };
  assert.equal(runId(env), '20261116t1812');
});

test('runId percent-decodes and skips malformed or empty entries', () => {
  assert.equal(runId({ OTEL_RESOURCE_ATTRIBUTES: 'novalue,otel_libs.run=,otel%5Flibs.run=r%2D1' }), 'r-1');
  assert.equal(runId({ OTEL_RESOURCE_ATTRIBUTES: 'otel_libs.run=%E0%A4%A' }), '%E0%A4%A');
});

test('runId falls back to "local" (no separate variable)', () => {
  assert.equal(runId({ OTEL_RESOURCE_ATTRIBUTES: 'a=b', DEMO_RUN: 'r2' }), DEFAULT_RUN);
  assert.equal(runId({}), 'local');
});

test('runId defaults to process.env', () => {
  assert.equal(typeof runId(), 'string');
});

test('requireEnv returns the trimmed value or names the variable', () => {
  assert.equal(requireEnv({ X: ' v ' }, 'X'), 'v');
  assert.throws(() => requireEnv({}, 'X'), { message: 'X is not set' });
  assert.throws(() => requireEnv({ X: ' ' }, 'X'), { message: 'X is not set' });
});

// Parity table of the seconds rule (DE-D7 amendment 2026-12-01); Go, Python
// and .NET test the same inputs. want null = the default; warn = one warning.
const SECONDS_CASES = [
  ['', null, false], ['   ', null, false],
  ['5', 5, false], [' 0.5 ', 0.5, false], ['10800', 10800, false], ['21600', 21600, false],
  ['.25', 0.25, false], ['3.', 3, false], ['1e3', 1000, false], ['0.001', 0.001, false],
  ['2147483', 2147483, false],
  ['2147484', 2147483, true], ['1e999', 2147483, true],
  ['0', null, true], ['0.0009', null, true], ['1e-10', null, true], ['-1', null, true], ['+5', null, true],
  ['NaN', null, true], ['inf', null, true], ['Infinity', null, true], ['0x10', null, true],
  ['1_000', null, true], ['5s', null, true], ['x', null, true], ['1e', null, true],
  // Trimming: ASCII whitespace only (DE-D7 amendment 2026-12-01).
  ['\t5\n', 5, false], ['\v5\f\r', 5, false],
  ['\u00855', null, true], ['\x1c5', null, true], ['\u00a05', null, true], ['\ufeff5', null, true],
  ['\u20035', null, true],
];

test('secondsEnv follows the shared parity table', () => {
  for (const [raw, want, warn] of SECONDS_CASES) {
    resetWarnings();
    const lines = [];
    assert.equal(secondsEnv({ S: raw }, 'S', 7, (l) => lines.push(l)), want ?? 7, `secondsEnv(${JSON.stringify(raw)})`);
    assert.equal(lines.length, warn ? 1 : 0, `warnings for ${JSON.stringify(raw)}: ${lines}`);
  }
  assert.equal(MAX_SECONDS, 2147483);
});

test('portEnv follows the shared parity table', () => {
  const cases = [
    ['', 8080, false], ['1', 1, false], [' 9000 ', 9000, false], ['65535', 65535, false],
    ['0', 8080, true], ['65536', 8080, true], ['-1', 8080, true], ['+80', 8080, true],
    ['80.0', 8080, true], ['http', 8080, true], ['99999999999999999999', 8080, true],
  ];
  for (const [raw, want, warn] of cases) {
    resetWarnings();
    const lines = [];
    assert.equal(portEnv({ P: raw }, 'P', 8080, (l) => lines.push(l)), want, `portEnv(${JSON.stringify(raw)})`);
    assert.equal(lines.length, warn ? 1 : 0);
  }
});

test('env warnings: once per variable, the name and the value used, never the value typed', () => {
  resetWarnings();
  const lines = [];
  const warn = (l) => lines.push(l);
  secondsEnv({ DEMO_POLL_SECONDS: 'two' }, 'DEMO_POLL_SECONDS', 2, warn);
  secondsEnv({ DEMO_POLL_SECONDS: '-1' }, 'DEMO_POLL_SECONDS', 2, warn);
  portEnv({ DEMO_HTTP_PORT: '0' }, 'DEMO_HTTP_PORT', 8080, warn);
  secondsEnv({ DEMO_INTERVAL_SECONDS: '9e9' }, 'DEMO_INTERVAL_SECONDS', 5, warn);
  assert.deepEqual(lines, [
    'invalid value for DEMO_POLL_SECONDS, using the default 2',
    'invalid value for DEMO_HTTP_PORT, using the default 8080',
    'DEMO_INTERVAL_SECONDS is above the maximum of 2147483 s, using 2147483',
  ]);
});

test('the default warning sink writes one line on standard error', (t) => {
  resetWarnings();
  const written = [];
  t.mock.method(process.stderr, 'write', (chunk) => { written.push(String(chunk)); return true; });
  assert.equal(secondsEnv({ S: 'x' }, 'S', 5), 5);
  assert.deepEqual(written, ['demo-config: invalid value for S, using the default 5\n']);
});

test('parseHostPort splits host and port', () => {
  assert.deepEqual(parseHostPort('demo-redis:6380', 6379), { host: 'demo-redis', port: 6380 });
  assert.deepEqual(parseHostPort(' demo-postgres ', 5432), { host: 'demo-postgres', port: 5432 });
  assert.deepEqual(parseHostPort('[::1]:7000', 1), { host: '::1', port: 7000 });
  assert.deepEqual(parseHostPort('[::1]', 9), { host: '::1', port: 9 });
  assert.deepEqual(parseHostPort('h:', 9), { host: 'h', port: 9 });
});

test('parseHostPort rejects malformed addresses, naming the variable', () => {
  assert.throws(() => parseHostPort('[::1', 1, 'A'), /A has an unclosed IPv6 bracket/);
  assert.throws(() => parseHostPort('[::1]x', 1, 'A'), /A must be host\[:port\]/);
  assert.throws(() => parseHostPort(':80', 1, 'A'), /A has no host/);
});

test('parseHostPort: a port that is not 1-65535 digits gives the default port (DE18, as Go and .NET)', () => {
  for (const addr of ['h:99999', 'h:x', 'h:0', 'h:1.5', 'h:+1']) assert.deepEqual(parseHostPort(addr, 9, 'A'), { host: 'h', port: 9 });
  assert.deepEqual(parseHostPort('[::1]:70000', 9), { host: '::1', port: 9 });
});

test('readSecretFile strips one trailing line break', () => {
  const read = (file) => (file === '/s' ? 'pw-value\n' : 'other\r\n');
  assert.equal(readSecretFile({ F: '/s' }, 'F', read), 'pw-value');
  assert.equal(readSecretFile({ F: '/t' }, 'F', read), 'other');
});

test('readSecretFile errors name the variable, never the content', () => {
  assert.throws(() => readSecretFile({}, 'F'), { message: 'F is not set' });
  const missing = () => { throw Object.assign(new Error('ENOENT: /secret/path'), { code: 'ENOENT' }); };
  assert.throws(() => readSecretFile({ F: '/x' }, 'F', missing), { message: 'F: cannot read the file (ENOENT)' });
  const noCode = () => { throw new Error('boom'); };
  assert.throws(() => readSecretFile({ F: '/x' }, 'F', noCode), { message: 'F: cannot read the file (error)' });
  assert.throws(() => readSecretFile({ F: '/x' }, 'F', () => '\n'), { message: 'F: the file is empty' });
});

test('readSecretFile reads a real file by default', (t) => {
  const fs = require('node:fs');
  const os = require('node:os');
  const path = require('node:path');
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'demo-secret-'));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const file = path.join(dir, 'pw');
  fs.writeFileSync(file, 'abc\n');
  assert.equal(readSecretFile({ F: file }, 'F'), 'abc');
});

test('envOr returns the trimmed value or the default', () => {
  assert.equal(envOr({ A: ' x ' }, 'A', 'd'), 'x');
  assert.equal(envOr({ A: ' ' }, 'A', 'd'), 'd');
  assert.equal(envOr({}, 'A', 'd'), 'd');
});
