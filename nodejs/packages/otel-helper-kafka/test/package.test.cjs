'use strict';
// Package contract (task MX9, ADR-017 / ADR-018): the entry loads, the version
// matches package.json, the core peer pins the same version, the shared OTel
// ranges are the core's, and kafkajs is the application's dependency.
const test = require('node:test');
const assert = require('node:assert/strict');
const pkg = require('../package.json');
const mod = require('@staffops/otel-helper-kafka');

test('@staffops/otel-helper-kafka exports the factory, the process wrapper, the outbox and send-links scopes and VERSION', () => {
  assert.deepEqual(Object.keys(mod).filter((k) => k !== '__esModule').sort(), [
    'VERSION', 'kafkaInstrumentation', 'storeContext', 'withOutbox', 'withProcessSpan', 'withSendLinks',
  ]);
  for (const name of ['kafkaInstrumentation', 'storeContext', 'withOutbox', 'withProcessSpan', 'withSendLinks']) assert.equal(typeof mod[name], 'function', name);
  assert.equal(mod.VERSION, pkg.version);
});

test('peer dependency on the core pins the same version', () => {
  assert.equal(pkg.peerDependencies['@staffops/otel-helper'], pkg.version);
  assert.equal(require('@staffops/otel-helper/package.json').version, pkg.version);
});

test('the @opentelemetry/api peer range is the core one; kafkajs is not a dependency; official OTel packages only', () => {
  const core = require('@staffops/otel-helper/package.json');
  assert.equal(pkg.peerDependencies['@opentelemetry/api'], core.peerDependencies['@opentelemetry/api']);
  assert.ok(!('kafkajs' in (pkg.dependencies ?? {})), 'kafkajs is the app\'s');
  assert.ok(!('kafkajs' in (pkg.peerDependencies ?? {})), 'kafkajs is the app\'s');
  assert.deepEqual(Object.keys(pkg.dependencies), ['@opentelemetry/instrumentation'], 'contrib instrumentation-kafkajs is not used (MQ-D2)');
});

test('@opentelemetry/instrumentation is the core range (one copy, one require hook; D-JS2)', () => {
  const core = require('@staffops/otel-helper/package.json');
  assert.equal(pkg.dependencies['@opentelemetry/instrumentation'], core.dependencies['@opentelemetry/instrumentation']);
});
