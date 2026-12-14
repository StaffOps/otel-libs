'use strict';
// The pure rules (specs/messaging-instrumentation MQ4, MQ11, MQ15; design
// MQ-D6, MQ-D11, MQ-D15): the configured address, the protocol names (franz-go
// kerr, as Go and Python), the `.cause` walk, the message key, the version gate.
const test = require('node:test');
const assert = require('node:assert/strict');
const names = require('../dist/internal/names.js');
const { supportedVersion, SUPPORTED_TEXT } = require('../dist/internal/version.js');
const { KafkaJSNonRetriableError, KafkaJSProtocolError } = require('./fixtures/fakes.cjs');

test('parseBroker: host:port, host (9092), [v6]:port, [v6], bare IPv6; userinfo dropped; junk refused (MQ-D6, MQ18)', () => {
  assert.deepEqual(names.parseBroker('kafka.example.com:9093'), { host: 'kafka.example.com', port: 9093 });
  assert.deepEqual(names.parseBroker(' kafka.example.com '), { host: 'kafka.example.com', port: 9092 });
  assert.deepEqual(names.parseBroker('[::1]:19092'), { host: '::1', port: 19092 });
  assert.deepEqual(names.parseBroker('[fe80::1]'), { host: 'fe80::1', port: 9092 });
  assert.deepEqual(names.parseBroker('fe80::1'), { host: 'fe80::1', port: 9092 });
  assert.deepEqual(names.parseBroker('user:secret@broker:9094'), { host: 'broker', port: 9094 });
  for (const bad of ['', ' ', 'host:', ':9092', 'host:0', 'host:70000', 'host:x', '[]', '[::1', '[::1]x', '[::1]:', 'a b:1', 'proto://h:1', 7, undefined]) {
    assert.equal(names.parseBroker(bad), undefined, String(bad));
  }
});

test('configuredAddress: the first broker of a list; a brokers function or an empty list gives none', () => {
  assert.deepEqual(names.configuredAddress(['a.example.com:1', 'b.example.com:2']), { host: 'a.example.com', port: 1 });
  assert.equal(names.configuredAddress([]), undefined);
  assert.equal(names.configuredAddress(() => ['a:1']), undefined);
  assert.equal(names.configuredAddress(undefined), undefined);
});

test('protocolName: the kerr table (10 MESSAGE_TOO_LARGE, 6 NOT_LEADER_FOR_PARTITION), -1 UNKNOWN_SERVER_ERROR, else _OTHER', () => {
  assert.equal(names.PROTOCOL_NAMES.length, 137);
  assert.equal(names.protocolName(10), 'MESSAGE_TOO_LARGE');
  assert.equal(names.protocolName(3), 'UNKNOWN_TOPIC_OR_PARTITION');
  assert.equal(names.protocolName(6), 'NOT_LEADER_FOR_PARTITION');
  assert.equal(names.protocolName(136), 'CONTROLLER_ID_NOT_REGISTERED');
  assert.equal(names.protocolName(-1), 'UNKNOWN_SERVER_ERROR');
  assert.equal(names.protocolName(0), '_OTHER');
  assert.equal(names.protocolName(137), '_OTHER');
  assert.equal(names.protocolName(-2), '_OTHER');
});

test('causeCode walks .cause to the protocol error (kafkajs retrier wrapping); a cycle and depth are bounded', () => {
  const protocol = new KafkaJSProtocolError('MESSAGE_TOO_LARGE', 10);
  assert.equal(names.causeCode(new KafkaJSNonRetriableError(protocol)), 10);
  assert.equal(names.causeCode(protocol), 10);
  assert.equal(names.causeCode(new Error('plain')), undefined);
  // A connection error's code is a string: not a protocol code.
  assert.equal(names.causeCode(Object.assign(new Error('x'), { code: 'ECONNREFUSED', type: 'X' })), undefined);
  const a = new Error('a');
  const b = new Error('b');
  a.cause = b;
  b.cause = a;
  assert.equal(names.causeCode(a), undefined);
  let deep = protocol;
  for (let i = 0; i < 10; i += 1) deep = { cause: deep };
  assert.equal(names.causeCode(deep), undefined, 'past 8 levels');
  assert.equal(names.causeCode(null), undefined);
});

test('messageKey: UTF-8 bytes or a string, cut to 256 code points; null, invalid UTF-8, lone surrogates and other types unset (MQ15)', () => {
  assert.equal(names.messageKey('k'), 'k');
  assert.equal(names.messageKey(Buffer.from('chave', 'utf8')), 'chave');
  const long = 'é'.repeat(300);
  assert.equal(names.messageKey(long), 'é'.repeat(256));
  assert.equal(names.messageKey(Buffer.from(long, 'utf8')), 'é'.repeat(256));
  // A 4-byte code point is never split.
  assert.equal(Array.from(names.messageKey('😀'.repeat(300))).length, 256);
  assert.equal(names.messageKey(Buffer.from([0xff, 0xfe])), undefined);
  assert.equal(names.messageKey('\uD800x'), undefined);
  assert.equal(names.messageKey(null), undefined);
  assert.equal(names.messageKey(42), undefined);
  // MX14 L2: a leading byte-order mark is part of the key (ignoreBOM), as Go, Python and .NET keep it.
  assert.equal(names.messageKey(Buffer.from([0xef, 0xbb, 0xbf, 0x6b])), '\uFEFFk');
  assert.equal(names.messageKey('\uFEFFk'), '\uFEFFk');
});

test('spanName, read and readText', () => {
  assert.equal(names.spanName('send', 'orders'), 'send orders');
  assert.equal(names.spanName('send', undefined), 'send');
  const throwing = Object.defineProperty({}, 'x', { get() { throw new Error('boom'); } });
  assert.equal(names.read(throwing, 'x'), undefined);
  assert.equal(names.read(null, 'x'), undefined);
  assert.equal(names.read(() => 1, 'name'), '');
  assert.equal(names.readText({ x: '' }, 'x'), undefined);
  assert.equal(names.readText({ x: 'y' }, 'x'), 'y');
});

test('supportedVersion: kafkajs 2.0 to 2.2 releases only', () => {
  assert.equal(SUPPORTED_TEXT, '2.0 to 2.2');
  for (const v of ['2.0.0', '2.1.0', '2.2.4']) assert.equal(supportedVersion(v), true, v);
  for (const v of ['1.16.0', '2.3.0', '2.3.0-beta.3', '3.0.0', 'x', undefined, 2]) assert.equal(supportedVersion(v), false, String(v));
});
