'use strict';

const assert = require('node:assert/strict');
const { test } = require('node:test');

const { createOrderEventHandlers, orderFields } = require('../worker/service');

test('orderFields: the order id and scenario of a JSON body (Buffer or string); empty strings otherwise', () => {
  const expected = { 'order.id': 'ok-3', 'demo.scenario': 'ok' };
  assert.deepEqual(orderFields(Buffer.from('{"order_id":"ok-3","scenario":"ok"}')), expected);
  assert.deepEqual(orderFields('{"order_id":"ok-3","scenario":"ok"}'), expected);
  assert.deepEqual(orderFields('{"order_id":7}'), { 'order.id': '7', 'demo.scenario': '' });
  const empty = { 'order.id': '', 'demo.scenario': '' };
  assert.deepEqual(orderFields('not json'), empty);
  assert.deepEqual(orderFields(undefined), empty);
  assert.deepEqual(orderFields(null), empty);
  assert.deepEqual(orderFields('null'), empty);
});

test('handlers: one INFO per Kafka or RabbitMQ event; a deliberate nack says so', () => {
  const logs = [];
  const handlers = createOrderEventHandlers({ info: (fields, msg) => logs.push({ fields, msg }) });
  const body = Buffer.from('{"order_id":"ok-9","scenario":"ok"}');
  handlers.kafka({ message: { value: body } });
  handlers.kafka({});
  handlers.rabbitmq({ content: body }, { nack: false });
  handlers.rabbitmq({ content: body }, { nack: true });
  assert.deepEqual(logs, [
    { fields: { 'messaging.system.name': 'kafka', 'order.id': 'ok-9', 'demo.scenario': 'ok' }, msg: 'order event processed' },
    { fields: { 'messaging.system.name': 'kafka', 'order.id': '', 'demo.scenario': '' }, msg: 'order event processed' },
    { fields: { 'messaging.system.name': 'rabbitmq', 'order.id': 'ok-9', 'demo.scenario': 'ok', 'demo.settlement': 'ack' }, msg: 'order event processed' },
    { fields: { 'messaging.system.name': 'rabbitmq', 'order.id': 'ok-9', 'demo.scenario': 'ok', 'demo.settlement': 'nack' }, msg: 'order event dead-lettered on purpose' },
  ]);
});
