'use strict';
// Package contract (task MX10, ADR-018): the entry loads, the version matches package.json, the core peer pins
// the same version, the shared OTel ranges are the core's, and amqplib is the application's dependency.
const test = require('node:test');
const assert = require('node:assert/strict');
const pkg = require('../package.json');
const mod = require('@staffops/otel-helper-rabbitmq');

const EXPORTS = ['VERSION', 'rabbitmqInstrumentation', 'registerQueueDepth', 'storeContext', 'withOutbox', 'withProcessSpan', 'withSendLinks', 'withSendTemplate'];

test('@staffops/otel-helper-rabbitmq exports its API and VERSION only', () => {
  assert.deepEqual(Object.keys(mod).filter((k) => k !== '__esModule').sort(), EXPORTS);
  for (const name of EXPORTS.slice(1)) assert.equal(typeof mod[name], 'function', name);
  assert.equal(mod.VERSION, pkg.version);
});

test('peer dependency on the core pins the same version', () => {
  assert.equal(pkg.peerDependencies['@staffops/otel-helper'], pkg.version);
  assert.equal(require('@staffops/otel-helper/package.json').version, pkg.version);
});

test('the @opentelemetry/api peer range is the core one; amqplib is not a dependency (JS8); official OTel packages only', () => {
  const core = require('@staffops/otel-helper/package.json');
  assert.equal(pkg.peerDependencies['@opentelemetry/api'], core.peerDependencies['@opentelemetry/api']);
  assert.ok(!('amqplib' in (pkg.dependencies ?? {})), 'amqplib is the app\'s');
  assert.ok(!('amqplib' in (pkg.peerDependencies ?? {})), 'amqplib is the app\'s');
  assert.deepEqual(Object.keys(pkg.dependencies), ['@opentelemetry/instrumentation'], 'contrib instrumentation-amqplib is not used (design MQ-D2)');
  assert.equal(pkg.dependencies['@opentelemetry/instrumentation'], core.dependencies['@opentelemetry/instrumentation']);
});
