'use strict';
// The kafkajs carrier and the header copy (specs/messaging-instrumentation MQ6,
// design MQ-D7): last value of a repeated key, string and Buffer values, the
// keys the propagator owns replaced in a copy, headers of another shape left
// alone; link validation (MQ9).
const test = require('node:test');
const assert = require('node:assert/strict');
const prop = require('../dist/internal/propagation.js');

test('HEADER_GETTER: last value of an array, Buffers decoded as UTF-8, other values ignored; keys of the carrier', () => {
  const g = prop.HEADER_GETTER;
  assert.equal(g.get({ k: [Buffer.from('a'), 'b'] }, 'k'), 'b');
  assert.equal(g.get({ k: Buffer.from('é') }, 'k'), 'é');
  assert.equal(g.get({ k: 7 }, 'k'), undefined);
  assert.equal(g.get({}, 'k'), undefined);
  assert.equal(g.get({ k: [] }, 'k'), undefined);
  assert.deepEqual(g.keys({ a: 1, b: 2 }), ['a', 'b']);
  assert.deepEqual(g.keys(new Proxy({}, { ownKeys() { throw new Error('x'); } })), []);
});

test('injectable: absent, null or plain objects only', () => {
  assert.equal(prop.injectable(undefined), true);
  assert.equal(prop.injectable(null), true);
  assert.equal(prop.injectable({}), true);
  assert.equal(prop.injectable(Object.create(null)), true);
  assert.equal(prop.injectable([]), false);
  assert.equal(prop.injectable(Buffer.from('x')), false);
  assert.equal(prop.injectable('x'), false);
  assert.equal(prop.injectable(new Map()), false);
});

test('injectedHeaders: a copy without the owned keys, then the injected ones; unchanged when nothing is injected', () => {
  const inj = { carrier: { traceparent: 'tp', baggage: 'b' }, owned: new Set(['traceparent', 'tracestate', 'baggage']) };
  const headers = { tracestate: 'stale', 'x-a': Buffer.from('1'), traceparent: 'old' };
  const out = prop.injectedHeaders(headers, inj);
  assert.deepEqual(Object.keys(out), ['x-a', 'baggage', 'traceparent']);
  assert.equal(out.traceparent, 'tp');
  assert.equal(headers.traceparent, 'old', 'the caller\'s map is not mutated');
  assert.deepEqual(prop.injectedHeaders(undefined, inj), { baggage: 'b', traceparent: 'tp' });
  assert.equal(prop.injectedHeaders(headers, { carrier: {}, owned: new Set() }), headers);
  const odd = ['x'];
  assert.equal(prop.injectedHeaders(odd, inj), odd);
});

test('validLinks: Link objects and span contexts with valid ids; anything else dropped; a non-array gives none', () => {
  const sc = { traceId: '0af7651916cd43dd8448eb211c8031a0', spanId: 'e000000000000001', traceFlags: 1 };
  const links = prop.validLinks([sc, { context: sc, attributes: { a: 1 } }, { context: { traceId: 'x' } }, null, 3, { traceId: 5 }]);
  assert.equal(links.length, 2);
  assert.deepEqual(links[0], { context: sc });
  assert.deepEqual(links[1].attributes, { a: 1 });
  const throwing = Object.defineProperty({}, 'traceId', { get() { return '0af7651916cd43dd8448eb211c8031a0'; } });
  Object.defineProperty(throwing, 'spanId', { get() { throw new Error('boom'); } });
  assert.deepEqual(prop.validLinks([throwing]), []);
  assert.deepEqual(prop.validLinks('x'), []);
});

test('outboxScope and sendLinks of a context without them', () => {
  const { ROOT_CONTEXT } = require('@opentelemetry/api');
  assert.equal(prop.outboxScope(ROOT_CONTEXT), undefined);
  assert.deepEqual(prop.sendLinks(ROOT_CONTEXT), []);
});
