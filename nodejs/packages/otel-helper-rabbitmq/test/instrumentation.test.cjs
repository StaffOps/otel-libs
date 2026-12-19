'use strict';
// The factory and the instrumentation (MX10): options (contract R8), the shared instance, the covered contrib
// name (setup() refuses instrumentation-amqplib next to the package, MQ17), the patch targets per amqplib file,
// the version gate, a target of another shape, a target another instrumentation wrapped (MQ-D17), unpatch, the
// scope and schema URL of the tracer and meter (MQ16, MQ3).
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { isWrapped } = require('@opentelemetry/instrumentation');
const helper = require('@staffops/otel-helper');
const testing = require('@staffops/otel-helper/testing');
const { rabbitmqInstrumentation } = require('@staffops/otel-helper-rabbitmq');
const ri = require('../dist/internal/rabbitmq-instrumentation.js');
const { settings } = require('../dist/internal/state.js');

test.afterEach(async () => {
  await helper.shutdown().catch(() => undefined);
  testing.reset();
});

/** Fake amqplib modules, one per patched file. */
function fakeModules() {
  const proto = (...names) => {
    const C = function C() {};
    for (const n of names) C.prototype[n] = function original() { return n; };
    return C;
  };
  const model = () => ({ Channel: proto('publish', 'consume', 'get', 'nack', 'nackAll', 'reject', 'assertQueue'), ConfirmChannel: proto('publish') });
  return {
    'lib/connect.js': { connect() { return 'connected'; } },
    'lib/connection.js': { Connection: proto('open', 'toClosed') },
    'lib/channel.js': { Channel: proto('accept', 'toClosed') },
    'lib/channel_model.js': model(),
    'lib/callback_model.js': model(),
    'callback_api.js': { connect() { return 'connected'; } },
    '': { connect() { return 'connected'; } },
  };
}

test('options: linkOnly must be a boolean; unknown keys and non-objects fail fast (R8)', () => {
  assert.throws(() => rabbitmqInstrumentation({ linkOnly: 'yes' }), /linkOnly must be a boolean, got string/);
  assert.throws(() => rabbitmqInstrumentation({ link_only: true }), /unknown key\(s\) link_only/);
  assert.throws(() => rabbitmqInstrumentation([]), /options must be an object, got array/);
  assert.throws(() => rabbitmqInstrumentation(null), /options must be an object, got null/);
  assert.throws(() => rabbitmqInstrumentation(new Map()), /options must be an object/);
  rabbitmqInstrumentation({ linkOnly: true, other: undefined });
  assert.equal(settings.linkOnly, true);
  rabbitmqInstrumentation(Object.create(null));
  assert.equal(settings.linkOnly, false, 'a later call replaces the options');
});

test('one shared instrumentation per process; the result covers contrib instrumentation-amqplib', () => {
  const a = rabbitmqInstrumentation();
  const b = rabbitmqInstrumentation();
  assert.notEqual(a, b);
  assert.equal(ri.registry.children(a)[0], ri.registry.children(b)[0]);
  assert.deepEqual([...a.libraries], ['amqplib']);
  assert.deepEqual([...a.coveredInstrumentations], ['@opentelemetry/instrumentation-amqplib']);
  assert.equal(a.instrumentationName, '@staffops/otel-helper-rabbitmq');
  assert.equal(a.instrumentationVersion, ri.VERSION);
});

test('setup() refuses contrib instrumentation-amqplib next to the package (two span sets, MQ17)', () => {
  testing.reset();
  testing.setDiagnosticSink(() => undefined);
  const contrib = { instrumentationName: '@opentelemetry/instrumentation-amqplib', instrumentationVersion: '1', enable() {}, disable() {}, setTracerProvider() {}, setMeterProvider() {}, setConfig() {}, getConfig: () => ({}) };
  assert.throws(() => helper.setup({ instrumentations: [rabbitmqInstrumentation(), contrib] }), /two instrumentations/);
});

test('patch targets: every target of a file wrapped in range, once, restored by unpatch', () => {
  const child = ri.registry.children(rabbitmqInstrumentation())[0];
  const modules = fakeModules();
  for (const file of ri.FILES) child.patchFile(file, modules[file], '2.4.4');
  child.patchTargets('', [ri.MAIN_TARGET], modules[''], '2.4.4');
  const targets = [...ri.TARGETS, ri.MAIN_TARGET];
  for (const t of targets) assert.ok(isWrapped(t.holder(modules[t.file])[t.name]), `${t.file} ${t.name}`);
  const wrapped = modules['lib/channel_model.js'].Channel.prototype.publish;
  child.patchFile('lib/channel_model.js', modules['lib/channel_model.js'], '2.4.4');
  assert.equal(modules['lib/channel_model.js'].Channel.prototype.publish, wrapped, 'a target the package wrapped is not wrapped again');
  for (const file of ri.FILES) child.unpatchFile(file, modules[file]);
  child.unpatchTargets([ri.MAIN_TARGET], modules['']);
  for (const t of targets) assert.ok(!isWrapped(t.holder(modules[t.file])[t.name]), `${t.file} ${t.name}`);
  child.unpatchFile('lib/channel.js', {});
  assert.deepEqual(ri.FILES, ['lib/connect.js', 'lib/connection.js', 'lib/channel.js', 'lib/channel_model.js', 'lib/callback_model.js', 'callback_api.js']);
});

test('version gate: outside 2.2.1 to 2.4 one diagnostics line and nothing patched; a missing target likewise', () => {
  testing.reset();
  const lines = [];
  testing.setDiagnosticSink((line) => lines.push(line));
  const child = ri.registry.children(rabbitmqInstrumentation())[0];
  const modules = fakeModules();
  const file = 'lib/channel_model.js';
  for (const v of ['1.2.0', '2.2.0', '2.5.0', undefined]) child.patchFile(file, modules[file], v);
  assert.ok(!isWrapped(modules[file].Channel.prototype.publish));
  assert.equal(lines.filter((l) => l.includes('outside the tested versions 2.2.1 to 2.4')).length, 1, lines.join('\n'));
  const partial = { Connection: function Connection() {} };
  partial.Connection.prototype.open = () => undefined;
  assert.equal(child.patchFile('lib/connection.js', partial, '2.4.4'), partial);
  assert.ok(!isWrapped(partial.Connection.prototype.open), 'nothing of the file is patched');
  assert.ok(lines.some((l) => l.includes('has no toClosed in lib/connection.js')), lines.join('\n'));
  assert.equal(child.patchTargets('', [ri.MAIN_TARGET], {}, '2.4.4').connect, undefined);
  assert.ok(lines.some((l) => l.includes('has no connect in its main module')), lines.join('\n'));
  assert.equal(child.patchFile('lib/channel.js', undefined, '2.4.4'), undefined);
});

test('a target another instrumentation wrapped leaves its file unpatched, with one line (MQ-D17)', () => {
  testing.reset();
  const lines = [];
  testing.setDiagnosticSink((line) => lines.push(line));
  const child = ri.registry.children(rabbitmqInstrumentation())[0];
  const modules = fakeModules();
  const file = 'lib/channel_model.js';
  const foreign = function foreignWrapper() {};
  foreign.__wrapped = true;
  foreign.__unwrap = () => undefined;
  foreign.__original = modules[file].Channel.prototype.consume;
  modules[file].Channel.prototype.consume = foreign;
  child.patchFile(file, modules[file], '2.4.4');
  child.patchFile(file, modules[file], '2.4.4');
  assert.ok(!isWrapped(modules[file].Channel.prototype.publish), 'no target of the file is wrapped');
  assert.equal(modules[file].Channel.prototype.consume, foreign);
  assert.equal(lines.filter((l) => l.includes('already wrapped by another instrumentation')).length, 1, lines.join('\n'));
  child.unpatchFile(file, modules[file]);
  assert.equal(modules[file].Channel.prototype.consume, foreign, 'a foreign wrapper is never unwrapped');
});

test('a patch or unpatch that throws inside require() is reported once (type only), never into the application', () => {
  testing.reset();
  const lines = [];
  testing.setDiagnosticSink((line) => lines.push(line));
  const child = ri.registry.children(rabbitmqInstrumentation())[0];
  const frozen = Object.freeze({ connect() {} });
  assert.equal(child.patchFile('lib/connect.js', frozen, '2.4.4'), frozen);
  assert.ok(!isWrapped(frozen.connect));
  const conn = { Connection: function Connection() {} };
  const proto = conn.Connection.prototype;
  proto.open = function open() {};
  Object.defineProperty(proto, 'toClosed', { value: function toClosed() {}, writable: false, configurable: false, enumerable: false });
  assert.equal(child.patchFile('lib/connection.js', conn, '2.4.4'), conn);
  assert.ok(!isWrapped(proto.open), 'restored after the failure');
  const patchLines = lines.filter((l) => l.includes('could not be patched'));
  assert.equal(patchLines.length, 1, lines.join('\n'));
  assert.match(patchLines[0], /error_type=TypeError/);
  const modules = fakeModules();
  child.patchFile('lib/channel.js', modules['lib/channel.js'], '2.4.4');
  Object.freeze(modules['lib/channel.js'].Channel.prototype);
  assert.doesNotThrow(() => child.unpatchFile('lib/channel.js', modules['lib/channel.js']));
  assert.equal(lines.filter((l) => l.includes('could not be restored')).length, 1, lines.join('\n'));
});

test('the factory reads the installed amqplib version from its main module and reports one outside the range', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'amqplib-version-'));
  try {
    const pkgDir = path.join(dir, 'node_modules', 'amqplib');
    fs.mkdirSync(pkgDir, { recursive: true });
    fs.writeFileSync(path.join(pkgDir, 'channel_api.js'), '');
    fs.writeFileSync(path.join(pkgDir, 'package.json'), JSON.stringify({ name: 'amqplib', version: '1.2.0', main: './channel_api.js', exports: { '.': './channel_api.js' } }));
    assert.equal(ri.installedAmqplibVersion([path.join(os.tmpdir(), 'no-such-dir-amqplib'), dir]), '1.2.0');
    fs.writeFileSync(path.join(pkgDir, 'package.json'), JSON.stringify({ name: 'amqplib', main: './channel_api.js' }));
    assert.equal(ri.installedAmqplibVersion([dir]), undefined);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
  assert.equal(ri.installedAmqplibVersion(), require(path.join(path.dirname(require.resolve('amqplib')), 'package.json')).version);
  testing.reset();
  const lines = [];
  testing.setDiagnosticSink((line) => lines.push(line));
  ri.reportUnsupported(undefined);
  assert.ok(lines.some((l) => l.includes('amqplib (unknown version) is outside')), lines.join('\n'));
});

test('the tracer and meter are under the package scope, version and the semconv v1.45 schema URL (MQ16, MQ3)', async () => {
  testing.reset();
  testing.setDiagnosticSink(() => undefined);
  for (const k of Object.keys(process.env)) if (k.startsWith('OTEL_')) delete process.env[k];
  process.env.OTEL_HELPER_METRICS_PORT = '0';
  const spans = [];
  helper.setup({ instrumentations: [rabbitmqInstrumentation()], spanProcessors: [{ onStart: (s) => spans.push(s), onEnd() {}, forceFlush: async () => {}, shutdown: async () => {} }] });
  const { wrapPublish } = require('../dist/internal/patches.js');
  const publish = wrapPublish(function publish() { return true; });
  assert.equal(publish.call({ connection: {} }, 'orders', 'rk', Buffer.from('x'), {}), true);
  assert.deepEqual(spans.map((s) => [s.name, s.instrumentationScope.name, s.instrumentationScope.version, s.instrumentationScope.schemaUrl]), [
    ['publish orders', 'StaffOps.OtelHelper.RabbitMQ', ri.VERSION, 'https://opentelemetry.io/schemas/1.45.0'],
  ]);
  const collector = testing.getProviders().meterProvider._sharedState.metricCollectors[0];
  const { resourceMetrics } = await collector.collect();
  const scope = resourceMetrics.scopeMetrics.find((sm) => sm.scope.name === 'StaffOps.OtelHelper.RabbitMQ');
  assert.equal(scope.scope.version, ri.VERSION);
  assert.equal(scope.scope.schemaUrl, 'https://opentelemetry.io/schemas/1.45.0');
  const duration = scope.metrics.find((m) => m.descriptor.name === 'messaging.client.operation.duration');
  assert.equal(duration.descriptor.unit, 's');
  assert.deepEqual(duration.dataPoints[0].value.buckets.boundaries, [...require('../dist/internal/keys.js').BUCKETS]);
  const provider = ri.withSchemaUrl({ getTracer: (n, v, o) => ({ n, v, o }), other() { return this; } });
  assert.deepEqual(provider.getTracer('a', 'b', { x: 1 }), { n: 'a', v: 'b', o: { x: 1, schemaUrl: 'https://opentelemetry.io/schemas/1.45.0' } });
  assert.equal(typeof provider.other(), 'object');
});
