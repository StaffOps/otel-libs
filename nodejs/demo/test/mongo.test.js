'use strict';

const assert = require('node:assert/strict');
const { test } = require('node:test');

const { MONGO_BOUND_MS, createMongoMirror, mongoClientOptions, mongoErrorType } = require('../lib/mongo');

const ROW = { id: 'ok-12' };
const REQUEST = { order_id: 'ok-12', customer: 'cust-a', amount: 22, scenario: 'ok' };

function harness(collection, boundMs) {
  const logs = [];
  const level = (lvl) => (fields, msg) => logs.push({ lvl, fields, msg });
  const { mirror } = createMongoMirror({ collection, log: { info: level('info'), warn: level('warn') }, boundMs });
  return { mirror, logs };
}

test('the bound is 1 s, also the driver server-selection, connect and operation (CSOT) timeouts', () => {
  assert.equal(MONGO_BOUND_MS, 1000);
  assert.deepEqual(mongoClientOptions('demo-node-backend'), {
    appName: 'demo-node-backend', serverSelectionTimeoutMS: 1000, connectTimeoutMS: 1000, timeoutMS: 1000,
  });
});

test('mongoErrorType: the server code as text for a driver error, else the D15 type (as the helper span)', () => {
  assert.equal(mongoErrorType(Object.assign(new Error('dup'), { name: 'MongoServerError', code: 11000 })), '11000');
  assert.equal(mongoErrorType(Object.assign(new Error('np'), { name: 'MongoWriteConcernError', errorResponse: { code: 91 } })), '91');
  assert.equal(mongoErrorType(Object.assign(new Error('sel'), { name: 'MongoServerSelectionError', code: 0 })), 'MongoServerSelectionError');
  assert.equal(mongoErrorType(Object.assign(new Error('x'), { name: 'TypeError', code: 5 })), 'TypeError', 'only driver errors have a server code');
  assert.equal(mongoErrorType(undefined), 'Error');
});

test('success: updateOne upsert, then findOne on the same _id; true and no WARN', async () => {
  const calls = [];
  const orders = {
    async updateOne(filter, update, options) { calls.push(['updateOne', filter, update, options]); return { acknowledged: true }; },
    async findOne(filter) { calls.push(['findOne', filter]); return { _id: filter._id }; },
  };
  const h = harness(() => orders);
  assert.equal(await h.mirror(ROW, REQUEST), true);
  assert.equal(calls.length, 2);
  const [op, filter, update, options] = calls[0];
  assert.equal(op, 'updateOne');
  assert.deepEqual(filter, { _id: 'ok-12' });
  assert.deepEqual(options, { upsert: true });
  const { updated_at: updatedAt, ...set } = update.$set;
  assert.deepEqual(set, { customer: 'cust-a', amount: 22, scenario: 'ok' });
  assert.ok(updatedAt instanceof Date);
  assert.deepEqual(calls[1], ['findOne', { _id: 'ok-12' }]);
  assert.deepEqual(h.logs, []);
});

test('timeout: a call that never settles gives false and one WARN error.type TimeoutError', async () => {
  const orders = { updateOne: () => new Promise(() => {}), findOne: async () => assert.fail('not reached') };
  const h = harness(() => orders, 20);
  const started = Date.now();
  assert.equal(await h.mirror(ROW, REQUEST), false);
  assert.ok(Date.now() - started < 500);
  assert.deepEqual(h.logs, [{
    lvl: 'warn', fields: { 'db.system.name': 'mongodb', 'order.id': 'ok-12', 'error.type': 'TimeoutError' }, msg: 'order not mirrored to MongoDB',
  }]);
});

test('server down: MongoServerSelectionError gives false and one WARN; never rejects', async () => {
  const down = Object.assign(new Error('Server selection timed out after 1000 ms'), { name: 'MongoServerSelectionError' });
  const h = harness(() => ({ updateOne: async () => { throw down; }, findOne: async () => ({}) }));
  assert.equal(await h.mirror(ROW, REQUEST), false);
  assert.equal(h.logs.length, 1);
  assert.equal(h.logs[0].fields['error.type'], 'MongoServerSelectionError');
});

test('a failing findOne or a throwing collection() is a WARN too', async () => {
  const h = harness(() => ({ updateOne: async () => ({}), findOne: async () => { throw new TypeError('cursor'); } }));
  assert.equal(await h.mirror(ROW, REQUEST), false);
  assert.equal(h.logs[0].fields['error.type'], 'TypeError');
  const h2 = harness(() => { throw new RangeError('no client'); });
  assert.equal(await h2.mirror(ROW, REQUEST), false);
  assert.equal(h2.logs[0].fields['error.type'], 'RangeError');
});
