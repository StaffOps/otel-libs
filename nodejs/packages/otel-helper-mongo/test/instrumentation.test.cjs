'use strict';
// The factory and the instrumentation (specs/mongodb-instrumentation MT6,
// design MG-D3 safeguards): options (contract R8), the shared instance, the
// patch targets per driver file, the version gate (outside the tested range:
// one diagnostics line, nothing patched), a target of another shape, unpatch,
// the scope of the tracer and meter, setup() refusing contrib
// instrumentation-mongodb next to the package.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { isWrapped } = require('@opentelemetry/instrumentation');
const helper = require('@staffops/otel-helper');
const testing = require('@staffops/otel-helper/testing');
const { mongoInstrumentation } = require('@staffops/otel-helper-mongo');
const mi = require('../dist/internal/mongo-instrumentation.js');
const { settings } = require('../dist/internal/state.js');

test.afterEach(async () => {
  await helper.shutdown().catch(() => undefined);
  testing.reset();
});

/** Fake driver modules, one per patched file (mongodb 7.x lib/*). */
function fakeModules() {
  const proto = (...names) => {
    const C = function C() {};
    for (const n of names) C.prototype[n] = function original() { return n; };
    return C;
  };
  return {
    'lib/operations/execute_operation.js': { executeOperation: async () => 'executed' },
    'lib/bulk/common.js': { BulkOperationBase: proto('execute') },
    'lib/operations/client_bulk_write/executor.js': { ClientBulkWriteExecutor: proto('execute') },
    'lib/sessions.js': { ClientSession: proto('commitTransaction', 'abortTransaction', 'withTransaction') },
    'lib/collection.js': { Collection: proto('insertMany') },
    'lib/cmap/connection.js': { Connection: proto('command') },
  };
}

test('options: metricTarget must be a boolean; unknown keys and non-objects fail fast (R8)', () => {
  assert.throws(() => mongoInstrumentation({ metricTarget: 'no' }), /metricTarget must be a boolean, got string/);
  assert.throws(() => mongoInstrumentation({ metric_target: false }), /unknown key\(s\) metric_target/);
  assert.throws(() => mongoInstrumentation([]), /options must be an object, got array/);
  assert.throws(() => mongoInstrumentation(null), /options must be an object, got null/);
  assert.throws(() => mongoInstrumentation(new Map()), /options must be an object/);
  mongoInstrumentation({ metricTarget: false, other: undefined });
  assert.equal(settings.metricTarget, false);
  mongoInstrumentation(Object.create(null));
  assert.equal(settings.metricTarget, true, 'a later call replaces the options');
});

test('one shared instrumentation per process; the result covers contrib instrumentation-mongodb', () => {
  const a = mongoInstrumentation();
  const b = mongoInstrumentation();
  assert.notEqual(a, b);
  assert.equal(mi.registry.children(a)[0], mi.registry.children(b)[0]);
  assert.deepEqual([...a.libraries], ['mongodb']);
  assert.deepEqual([...a.coveredInstrumentations], ['@opentelemetry/instrumentation-mongodb']);
  assert.equal(a.instrumentationName, '@staffops/otel-helper-mongo');
  assert.equal(a.instrumentationVersion, mi.VERSION);
});

test('setup() refuses contrib instrumentation-mongodb next to the package (two span sets)', () => {
  testing.reset();
  testing.setDiagnosticSink(() => undefined);
  const contrib = { instrumentationName: '@opentelemetry/instrumentation-mongodb', instrumentationVersion: '1', enable() {}, disable() {}, setTracerProvider() {}, setMeterProvider() {}, setConfig() {}, getConfig: () => ({}) };
  assert.throws(() => helper.setup({ instrumentations: [mongoInstrumentation(), contrib] }), /two instrumentations/);
});

test('patch targets: every target of a file wrapped in range, restored by unpatch', () => {
  const child = mi.registry.children(mongoInstrumentation())[0];
  const modules = fakeModules();
  for (const file of mi.FILES) child.patchFile(file, modules[file], '7.10.0');
  for (const t of mi.TARGETS) assert.ok(isWrapped(t.holder(modules[t.file])[t.name]), `${t.file} ${t.name}`);
  for (const file of mi.FILES) child.unpatchFile(file, modules[file]);
  for (const t of mi.TARGETS) assert.ok(!isWrapped(t.holder(modules[t.file])[t.name]), `${t.file} ${t.name}`);
  child.unpatchFile('lib/collection.js', {});
  assert.deepEqual(mi.FILES, [
    'lib/operations/execute_operation.js', 'lib/bulk/common.js', 'lib/operations/client_bulk_write/executor.js',
    'lib/sessions.js', 'lib/collection.js', 'lib/cmap/connection.js',
  ]);
});

test('MG-D3 version gate: outside 7.0 to 7.10 one diagnostics line and nothing patched; a missing target likewise', () => {
  testing.reset();
  const lines = [];
  testing.setDiagnosticSink((line) => lines.push(line));
  const child = mi.registry.children(mongoInstrumentation())[0];
  const modules = fakeModules();
  const file = 'lib/operations/execute_operation.js';
  for (const v of ['6.22.0', '7.11.0', undefined]) child.patchFile(file, modules[file], v);
  assert.ok(!isWrapped(modules[file].executeOperation));
  assert.equal(lines.filter((l) => l.includes('outside the tested versions 7.0 to 7.10')).length, 1, lines.join('\n'));
  const sessions = { ClientSession: function ClientSession() {} };
  sessions.ClientSession.prototype.commitTransaction = () => undefined;
  assert.equal(child.patchFile('lib/sessions.js', sessions, '7.5.0'), sessions);
  assert.ok(!isWrapped(sessions.ClientSession.prototype.commitTransaction), 'nothing of the file is patched');
  assert.ok(lines.some((l) => l.includes('has no abortTransaction in lib/sessions.js')), lines.join('\n'));
  assert.equal(child.patchFile('lib/bulk/common.js', undefined, '7.5.0'), undefined);
});

test('the factory reads the installed driver version from the app directories and reports one outside the range', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'mongo-version-'));
  try {
    fs.mkdirSync(path.join(dir, 'node_modules', 'mongodb'), { recursive: true });
    fs.writeFileSync(path.join(dir, 'node_modules', 'mongodb', 'package.json'), JSON.stringify({ name: 'mongodb', version: '6.22.0' }));
    assert.equal(mi.installedDriverVersion([path.join(os.tmpdir(), 'no-such-dir-mongo'), dir]), '6.22.0');
    fs.writeFileSync(path.join(dir, 'node_modules', 'mongodb', 'package.json'), JSON.stringify({ name: 'mongodb' }));
    assert.equal(mi.installedDriverVersion([dir]), undefined);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
  assert.equal(typeof (mi.installedDriverVersion() ?? ''), 'string');
});

test('the duration histogram and the tracer are under the package scope (MG8)', async () => {
  testing.reset();
  testing.setDiagnosticSink(() => undefined);
  for (const k of Object.keys(process.env)) if (k.startsWith('OTEL_')) delete process.env[k];
  process.env.OTEL_HELPER_METRICS_PORT = '0';
  const spans = [];
  helper.setup({ instrumentations: [mongoInstrumentation()], spanProcessors: [{ onStart: (s) => spans.push(s), onEnd() {}, forceFlush: async () => {}, shutdown: async () => {} }] });
  const { wrapExecuteOperation } = require('../dist/internal/patches.js');
  const execute = wrapExecuteOperation(async () => undefined);
  await execute({ options: { hosts: [] } }, { commandName: 'ping', ns: { db: 'admin', collection: '$cmd' } });
  assert.deepEqual(spans.map((s) => [s.name, s.instrumentationScope.name, s.instrumentationScope.version]), [['ping admin', 'StaffOps.OtelHelper.Mongo', mi.VERSION]]);
  const collector = testing.getProviders().meterProvider._sharedState.metricCollectors[0];
  const { resourceMetrics } = await collector.collect();
  const scope = resourceMetrics.scopeMetrics.find((sm) => sm.scope.name === 'StaffOps.OtelHelper.Mongo');
  assert.equal(scope.scope.version, mi.VERSION);
  const [metric] = scope.metrics;
  assert.equal(metric.descriptor.name, 'db.client.operation.duration');
  assert.equal(metric.descriptor.unit, 's');
  assert.deepEqual(metric.dataPoints[0].value.buckets.boundaries, [...mi.BUCKETS]);
});

test('a patch or unpatch that throws inside require() is reported once (type only) and never reaches the application (A70)', () => {
  testing.reset();
  const lines = [];
  testing.setDiagnosticSink((line) => lines.push(line));
  const child = mi.registry.children(mongoInstrumentation())[0];
  // A frozen exports object: the wrap's defineProperty throws a TypeError.
  const frozen = Object.freeze({ executeOperation: async () => 'executed' });
  assert.equal(child.patchFile('lib/operations/execute_operation.js', frozen, '7.10.0'), frozen);
  assert.ok(!isWrapped(frozen.executeOperation));
  // Two targets of one file: the first is wrapped, the second throws; the first is restored.
  const sessions = { ClientSession: function ClientSession() {} };
  const proto = sessions.ClientSession.prototype;
  proto.commitTransaction = function commitTransaction() {};
  proto.withTransaction = function withTransaction() {};
  Object.defineProperty(proto, 'abortTransaction', { value: function abortTransaction() {}, writable: false, configurable: false, enumerable: false });
  assert.equal(child.patchFile('lib/sessions.js', sessions, '7.10.0'), sessions);
  assert.ok(!isWrapped(proto.commitTransaction), 'restored after the failure');
  const patchLines = lines.filter((l) => l.includes('a driver file could not be patched'));
  assert.equal(patchLines.length, 1, lines.join('\n'));
  assert.match(patchLines[0], /error_type=TypeError/);
  assert.ok(!patchLines[0].includes('Cannot'), 'type only, never the error text');
  // An unpatch that throws: a wrapped function on an object frozen afterwards.
  const modules = fakeModules();
  const file = 'lib/collection.js';
  child.patchFile(file, modules[file], '7.10.0');
  Object.freeze(modules[file].Collection.prototype);
  assert.doesNotThrow(() => child.unpatchFile(file, modules[file]));
  assert.equal(lines.filter((l) => l.includes('could not be restored')).length, 1, lines.join('\n'));
});
