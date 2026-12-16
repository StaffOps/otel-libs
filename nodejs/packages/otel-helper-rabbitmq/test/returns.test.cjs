'use strict';
// A returned mandatory message on a confirm channel (design MQ-D11 "Corrected 2026-12-16 (owner ruling,
// MX22)"): the send span ends ERROR with the reply code's name at the confirm, matched by the span id of the
// returned traceparent. The return and the confirm are fed through amqplib's own frame entry point
// (`accept`), in the broker's order (basic.return, its header frame, then basic.ack), so amqplib's real
// state machine emits `return` before it runs the confirm callback.
const test = require('node:test');
const assert = require('node:assert/strict');
const { SpanStatusCode } = require('@opentelemetry/api');
const helper = require('@staffops/otel-helper');
const testing = require('@staffops/otel-helper/testing');
const amqp = require('@staffops/otel-helper-rabbitmq');
const state = require('../dist/internal/state.js');
const patches = require('../dist/internal/patches.js');
const { channel, fakeConnection, lib, metrics, start } = require('./fixtures/fakes.cjs');

const instrumentation = amqp.rabbitmqInstrumentation();
const ADDRESS = { host: 'broker.example.com', port: 5672 };

test.afterEach(async () => {
  await helper.shutdown().catch(() => undefined);
  testing.reset();
});

function open(options = {}) {
  const conn = fakeConnection();
  state.addresses.set(conn, ADDRESS);
  return { conn, ch: channel(conn, options) };
}

/** The traceparent amqplib wrote on published message `i`. */
function sentTraceparent(conn, i) {
  return conn.published[i].properties.headers.traceparent;
}

/** Feeds a basic.return of a message with `headers` (size 0: the header frame completes it). */
function giveBack(ch, code, headers) {
  const defs = lib('defs');
  ch.accept({ id: defs.BasicReturn, channel: 1, fields: { replyCode: code, replyText: 'NO_ROUTE', exchange: 'orders', routingKey: 'a' } });
  ch.accept({ id: defs.BasicProperties, channel: 1, size: 0, fields: { headers } });
}

function confirm(ch, tag, ack = true) {
  const defs = lib('defs');
  ch.accept({ id: ack ? defs.BasicAck : defs.BasicNack, channel: 1, fields: { deliveryTag: tag, multiple: false, requeue: false } });
}

test('a returned mandatory message ends ERROR with the reply code name at its ack (no-route, no-consumers, _OTHER)', async () => {
  const rec = start(instrumentation);
  const { conn, ch } = open({ confirm: true });
  const appReturns = [];
  ch.on('return', (message) => appReturns.push(message.fields.replyCode));
  const outcomes = [];
  for (const key of ['a', 'b', 'c']) ch.publish('orders', key, Buffer.from('x'), { mandatory: true }, (err) => outcomes.push(err));
  giveBack(ch, 312, { traceparent: sentTraceparent(conn, 0) });
  assert.equal(rec.spans[0].ended, false, 'the span ends at the confirm, not at the return');
  confirm(ch, 1);
  giveBack(ch, 313, { traceparent: Buffer.from(sentTraceparent(conn, 1)) });
  confirm(ch, 2);
  giveBack(ch, 999, { traceparent: sentTraceparent(conn, 2) });
  confirm(ch, 3);
  assert.deepEqual(outcomes, [null, null, null], 'the application still sees the acks');
  assert.deepEqual(appReturns, [312, 313, 999], 'the application still sees every return');
  assert.deepEqual(rec.spans.map((s) => s.attributes['error.type']), ['no-route', 'no-consumers', '_OTHER']);
  for (const s of rec.spans) {
    assert.equal(s.status.code, SpanStatusCode.ERROR);
    assert.equal(s.status.message, undefined);
  }
  assert.equal(ch.listenerCount('return'), 2, 'one package listener per channel, plus the application\'s');
  assert.equal(patches.inFlightSendCount(ch), 0);
  const m = await metrics();
  const sent = m['messaging.client.sent.messages'].points.map((p) => p.attributes['error.type']).sort();
  assert.deepEqual(sent, ['_OTHER', 'no-consumers', 'no-route']);
});

test('a return before a nack is the return\'s code; a close after a return is the close reason', () => {
  const rec = start(instrumentation);
  const { conn, ch } = open({ confirm: true });
  ch.publish('orders', 'a', Buffer.from('x'), { mandatory: true });
  giveBack(ch, 312, { traceparent: sentTraceparent(conn, 0) });
  confirm(ch, 1, false);
  const closed = open({ confirm: true });
  closed.ch.publish('orders', 'a', Buffer.from('x'), { mandatory: true });
  giveBack(closed.ch, 312, { traceparent: sentTraceparent(closed.conn, 0) });
  closed.ch.toClosed();
  assert.deepEqual(rec.spans.map((s) => s.attributes['error.type']), ['no-route', 'channel-error']);
  assert.equal(patches.inFlightSendCount(closed.ch), 0);
});

test('what a return does not change: no or malformed traceparent, another trace, non-mandatory, plain channel', () => {
  const rec = start(instrumentation);
  const { conn, ch } = open({ confirm: true });
  ch.publish('orders', 'a', Buffer.from('x'), { mandatory: true });
  giveBack(ch, 312, undefined);
  giveBack(ch, 312, { 'x-app': '1' });
  giveBack(ch, 312, { traceparent: 42 });
  giveBack(ch, 312, { traceparent: '00-not-a-traceparent-01' });
  const tp = sentTraceparent(conn, 0);
  giveBack(ch, 312, { traceparent: `00-${'0123456789abcdef'.repeat(2)}${tp.slice(35)}` });
  confirm(ch, 1);
  ch.publish('orders', 'b', Buffer.from('x'), {});
  giveBack(ch, 312, { traceparent: sentTraceparent(conn, 1) });
  confirm(ch, 2);
  const plain = open();
  plain.ch.publish('orders', 'c', Buffer.from('x'), { mandatory: true });
  assert.equal(plain.ch.listenerCount('return'), 0, 'no listener on a plain channel');
  giveBack(plain.ch, 312, { traceparent: sentTraceparent(plain.conn, 0) });
  assert.equal(rec.spans.length, 3);
  for (const s of rec.spans) {
    assert.ok(s.ended);
    assert.equal(s.status.code, SpanStatusCode.UNSET);
    assert.equal(s.attributes['error.type'], undefined);
  }
  assert.equal(patches.inFlightSendCount(ch), 0);
  assert.equal(patches.inFlightSendCount(undefined), 0);
});

test('a late return after the ack, and a publish that throws, leave nothing tracked', () => {
  const rec = start(instrumentation);
  const { conn, ch } = open({ confirm: true });
  ch.publish('orders', 'a', Buffer.from('x'), { mandatory: true });
  confirm(ch, 1);
  giveBack(ch, 312, { traceparent: sentTraceparent(conn, 0) });
  assert.equal(rec.spans[0].attributes['error.type'], undefined);
  ch.toClosed();
  assert.throws(() => ch.publish('orders', 'b', Buffer.from('x'), { mandatory: true }), /Channel closed/);
  assert.equal(rec.spans[1].attributes['error.type'], 'channel-error');
  assert.equal(patches.inFlightSendCount(ch), 0);
  assert.equal(ch.listenerCount('return'), 1);
});

test('callback API: the same mapping on a callback-model confirm channel', () => {
  const rec = start(instrumentation);
  const conn = fakeConnection();
  state.addresses.set(conn, ADDRESS);
  const ch = channel(conn, { model: 'callback_model', confirm: true });
  let confirmed;
  ch.publish('orders', 'a', Buffer.from('x'), { mandatory: true }, (err) => {
    confirmed = err;
  });
  giveBack(ch, 312, { traceparent: sentTraceparent(conn, 0) });
  confirm(ch, 1);
  assert.equal(confirmed, null);
  assert.equal(rec.spans[0].attributes['error.type'], 'no-route');
});


test('a confirm-publish target that is not an emitter: the span still ends at the callback, nothing tracked', () => {
  const rec = start(instrumentation);
  let confirm;
  const publish = patches.wrapConfirmPublish(function original(_e, _k, _c, _o, cb) {
    confirm = cb;
    return true;
  });
  const target = {};
  publish.call(target, 'orders', 'a', Buffer.from('x'), { mandatory: true }, () => undefined);
  confirm(null);
  assert.equal(rec.spans[0].attributes['error.type'], undefined);
  assert.equal(patches.inFlightSendCount(target), 0);
});
