'use strict';
// Package contract (task MT6, ADR-017 / ADR-018): the entry loads, the version
// matches package.json, the core peer pins the same version, the shared OTel
// ranges are the core's, and the driver is the application's dependency.
const test = require('node:test');
const assert = require('node:assert/strict');
const pkg = require('../package.json');
const mod = require('@staffops/otel-helper-mongo');

test('@staffops/otel-helper-mongo exports mongoInstrumentation and VERSION only', () => {
  assert.deepEqual(Object.keys(mod).filter((k) => k !== '__esModule').sort(), ['VERSION', 'mongoInstrumentation']);
  assert.equal(typeof mod.mongoInstrumentation, 'function');
  assert.equal(mod.VERSION, pkg.version);
});

test('peer dependency on the core pins the same version', () => {
  assert.equal(pkg.peerDependencies['@staffops/otel-helper'], pkg.version);
  assert.equal(require('@staffops/otel-helper/package.json').version, pkg.version);
});

test('the @opentelemetry/api peer range is the core one; the driver is not a dependency (JS8); official OTel packages only', () => {
  const core = require('@staffops/otel-helper/package.json');
  assert.equal(pkg.peerDependencies['@opentelemetry/api'], core.peerDependencies['@opentelemetry/api']);
  assert.ok(!('mongodb' in (pkg.dependencies ?? {})), 'mongodb is the app\'s');
  assert.ok(!('mongodb' in (pkg.peerDependencies ?? {})), 'mongodb is the app\'s');
  for (const dep of Object.keys(pkg.dependencies)) assert.match(dep, /^@opentelemetry\//);
  assert.deepEqual(Object.keys(pkg.dependencies), ['@opentelemetry/instrumentation'], 'contrib instrumentation-mongodb is not used (owner Q18)');
});

test('@opentelemetry/instrumentation is the core range (one copy, one require hook; D-JS2)', () => {
  const core = require('@staffops/otel-helper/package.json');
  assert.equal(pkg.dependencies['@opentelemetry/instrumentation'], core.dependencies['@opentelemetry/instrumentation']);
});
