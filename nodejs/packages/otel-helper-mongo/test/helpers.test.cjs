'use strict';
// The pure rules of the package (specs/mongodb-instrumentation, task MT6):
// the configured address (MG-D2, Q2), the operation names and collections
// (the shared table of MG-D2), bulk request types (Q20), failure codes and
// record texts (MG-D5), and the version gate (MG-D3).
const test = require('node:test');
const assert = require('node:assert/strict');
const { addressFromHosts, configuredAddress, peerOf } = require('../dist/internal/address.js');
const { cursorIdOf, firstKey, idText, read, readText } = require('../dist/internal/read.js');
const { bulkFacts, commandCollection, operationFacts, requestType } = require('../dist/internal/names.js');
const { failureKeys, positiveCode, recordText, unwrapped } = require('../dist/internal/errors.js');
const { supportedVersion } = require('../dist/internal/version.js');
const state = require('../dist/internal/state.js');
const { MongoBulkWriteError, MongoClientBulkWriteError, MongoNetworkError, MongoServerError, writeError } = require('./fixtures/fakes.cjs');

test('MG2 configured address: one endpoint, several, sockets, IPv6, at most five, SRV first', () => {
  assert.deepEqual(addressFromHosts([{ host: 'db.example.com', port: 27017 }]), { address: 'db.example.com', port: undefined });
  assert.deepEqual(addressFromHosts([{ host: 'db.example.com', port: 27018 }]), { address: 'db.example.com', port: 27018 });
  assert.deepEqual(addressFromHosts([{ host: 'db.example.com' }]), { address: 'db.example.com', port: undefined });
  assert.deepEqual(addressFromHosts([{ socketPath: '/tmp/mongodb-27017.sock' }]), { address: '/tmp/mongodb-27017.sock', port: undefined });
  assert.deepEqual(addressFromHosts([{ host: 'b.example.com', port: 27017 }, { host: 'a.example.com', port: 27017 }]), { address: 'a.example.com,b.example.com', port: undefined });
  assert.deepEqual(addressFromHosts([{ host: 'b.example.com', port: 27017 }, { host: '::1', port: 27018 }, { socketPath: '/s.sock' }]), { address: '/s.sock,[::1]:27018,b.example.com:27017', port: undefined });
  const six = Array.from({ length: 6 }, (_, i) => ({ host: `h${i}.example.com`, port: 27017 }));
  assert.equal(addressFromHosts(six).address.split(',').length, 5);
  assert.deepEqual(addressFromHosts([{ host: '' }, 7, null]), { address: undefined, port: undefined });
  assert.deepEqual(addressFromHosts('db'), { address: undefined, port: undefined });
  assert.deepEqual(configuredAddress({ options: { srvHost: 'cluster.example.com', hosts: [{ host: 'x', port: 1 }] } }), { address: 'mongodb+srv://cluster.example.com', port: undefined });
  assert.deepEqual(configuredAddress({ options: { hosts: [{ host: 'db.example.com', port: 27017 }] } }), { address: 'db.example.com', port: undefined });
  assert.deepEqual(configuredAddress(undefined), { address: undefined, port: undefined });
});

test('network.peer.* from a driver address', () => {
  assert.deepEqual(peerOf('db1.example.com:27018'), { 'network.peer.address': 'db1.example.com', 'network.peer.port': 27018 });
  assert.deepEqual(peerOf('[::1]:27017'), { 'network.peer.address': '::1', 'network.peer.port': 27017 });
  assert.deepEqual(peerOf('[::1]'), { 'network.peer.address': '::1' });
  assert.deepEqual(peerOf('db1.example.com'), { 'network.peer.address': 'db1.example.com' });
  assert.deepEqual(peerOf('fe80::1'), { 'network.peer.address': 'fe80::1' });
  assert.deepEqual(peerOf(''), {});
  assert.deepEqual(peerOf(42), {});
});

test('guarded reads: primitives, throwing getters, first keys, 64-bit ids', () => {
  assert.equal(read(null, 'a'), undefined);
  assert.equal(read('text', 'length'), undefined);
  assert.equal(read({ get a() { throw new Error('x'); } }, 'a'), undefined);
  assert.equal(read(function f() {}, 'name'), 'f');
  assert.equal(readText({ a: '' }, 'a'), undefined);
  assert.equal(readText({ a: 'x' }, 'a'), 'x');
  assert.equal(firstKey({ ping: 1, x: 2 }), 'ping');
  assert.equal(firstKey([1]), undefined);
  assert.equal(firstKey({}), undefined);
  assert.equal(firstKey('ping'), undefined);
  assert.equal(firstKey(new Proxy({}, { ownKeys() { throw new Error('x'); } })), undefined);
  assert.equal(idText(42), '42');
  assert.equal(idText(2 ** 60), undefined);
  assert.equal(idText(5n), '5');
  assert.equal(idText({ toString: () => '8000000000000000001' }), '8000000000000000001');
  assert.equal(idText({ toString: () => 'abc' }), undefined);
  assert.equal(idText({ toString() { throw new Error('x'); } }), undefined);
  assert.equal(idText({}), undefined);
  assert.equal(idText('7'), undefined);
  assert.equal(idText(null), undefined);
  assert.equal(cursorIdOf(0), undefined);
  assert.equal(cursorIdOf({ toString: () => '0' }), undefined);
  assert.deepEqual(cursorIdOf(12), { text: '12', value: 12 });
});

test('MG2 operation names and collections from the driver operation (the shared table)', () => {
  assert.equal(operationFacts({}), undefined);
  assert.equal(operationFacts({ commandName: '' }), undefined);
  assert.deepEqual(operationFacts({ commandName: 'find', ns: { db: 'shop', collection: 'items' } }), { name: 'find', namespace: 'shop', collection: 'items' });
  assert.deepEqual(operationFacts({ commandName: 'runCommand', ns: { db: 'shop', collection: '$cmd' }, command: { createUser: 'u', pwd: 'p' } }), { name: 'createUser', namespace: 'shop', collection: undefined });
  assert.deepEqual(operationFacts({ commandName: 'runCommand', ns: { db: 'shop', collection: '$cmd' }, command: { find: 'items' } }), { name: 'find', namespace: 'shop', collection: 'items' });
  assert.deepEqual(operationFacts({ commandName: 'runCommand', ns: { db: 'shop' }, command: 'x' }), { name: 'runCommand', namespace: 'shop', collection: undefined });
  assert.equal(operationFacts({ commandName: 'aggregate', ns: { db: 'shop', collection: '$cmd' }, target: 'items' }).collection, 'items');
  assert.equal(operationFacts({ commandName: 'aggregate', ns: { db: 'shop', collection: '$cmd' }, target: 1 }).collection, undefined);
  assert.equal(operationFacts({ commandName: 'create', ns: { db: 'shop', collection: '$cmd' }, name: 'c2' }).collection, 'c2');
  assert.equal(operationFacts({ commandName: 'drop', ns: { db: 'shop', collection: '$cmd' }, name: 'c3' }).collection, 'c3');
  assert.equal(operationFacts({ commandName: 'count', ns: { db: 'shop', collection: '$cmd' }, collectionName: 'items' }).collection, 'items');
  assert.equal(operationFacts({ commandName: 'findAndModify', ns: { db: 'shop', collection: '$cmd' }, collection: { collectionName: 'items' } }).collection, 'items');
  assert.equal(operationFacts({ commandName: 'listIndexes', ns: { db: 'shop', collection: '$cmd' }, collectionNamespace: { collection: 'items' } }).collection, 'items');
  assert.equal(operationFacts({ commandName: 'renameCollection', ns: { db: 'admin', collection: '$cmd' }, collection: { collectionName: 'c2' } }).collection, undefined);
  assert.equal(operationFacts({ commandName: 'listDatabases', ns: { db: 'admin', collection: '$cmd' } }).namespace, 'admin');
  assert.equal(commandCollection('getMore', { getMore: 1, collection: 'items' }), 'items');
  assert.equal(commandCollection('find', { find: 'items' }), 'items');
  assert.equal(commandCollection('ping', { ping: 1 }), undefined);
});

test('MG2 / Q20 bulk request types and names', () => {
  assert.equal(requestType(1, {}), 'InsertOne');
  assert.equal(requestType(2, { u: { $set: { n: 1 } } }), 'UpdateOne');
  assert.equal(requestType(2, { u: { $set: { n: 1 } }, multi: true }), 'UpdateMany');
  assert.equal(requestType(2, { u: [{ $set: { n: 1 } }] }), 'UpdateOne');
  assert.equal(requestType(2, { u: { n: 1 } }), 'ReplaceOne');
  assert.equal(requestType(3, { limit: 1 }), 'DeleteOne');
  assert.equal(requestType(3, { limit: 0 }), 'DeleteMany');
  assert.equal(requestType(9, {}), undefined);
  const batch = (batchType, ...operations) => ({ batchType, operations });
  assert.deepEqual(bulkFacts([batch(1, {}, {})]), { name: 'insert', count: 2 });
  assert.deepEqual(bulkFacts([batch(2, { u: { n: 1 } }, { u: { n: 2 } })]), { name: 'update', count: 2 });
  assert.deepEqual(bulkFacts([batch(2, { u: { $set: {} } }, { u: { $set: {} }, multi: true })]), { name: 'bulkWrite', count: 2 });
  assert.deepEqual(bulkFacts([batch(1, {}), batch(2, { u: { $set: {} } })]), { name: 'bulkWrite', count: 2 });
  assert.deepEqual(bulkFacts([batch(3, { limit: 0 }, { limit: 0 })]), { name: 'delete', count: 2 });
  assert.deepEqual(bulkFacts([{ batchType: 1 }]), { name: 'bulkWrite', count: 0 });
  assert.deepEqual(bulkFacts([batch(9, {})]), { name: 'bulkWrite', count: 1 });
  assert.deepEqual(bulkFacts(undefined), { name: 'bulkWrite', count: 0 });
});

test('MG4 / MG-D5 codes: positive integers only, lowest index, write concern, cause, unwrapped driver errors', () => {
  assert.equal(positiveCode(11000), '11000');
  assert.equal(positiveCode(0), undefined);
  assert.equal(positiveCode(-1), undefined);
  assert.equal(positiveCode(1.5), undefined);
  assert.equal(positiveCode('2'), undefined);
  assert.deepEqual(failureKeys(new MongoServerError('boom', 2)), { code: '2', type: '2' });
  assert.deepEqual(failureKeys(new MongoServerError('boom', 0)), { code: undefined, type: 'MongoServerError' });
  // A server reply kept on a driver error (as Go's mongo.ErrorCodes, Python's NotPrimaryError).
  const kept = new MongoNetworkError('x');
  kept.errorResponse = { code: 10107 };
  assert.deepEqual(failureKeys(kept), { code: '10107', type: '10107' });
  // A DOMException's own code is never a server code.
  const timeout = new Error('t');
  Object.defineProperty(timeout, 'name', { value: 'TimeoutError' });
  timeout.code = 23;
  assert.deepEqual(failureKeys(timeout), { code: undefined, type: 'TimeoutError' });
  assert.deepEqual(failureKeys(new MongoNetworkError('closed')), { code: undefined, type: 'MongoNetworkError' });
  // Collection bulk: the lowest index (unordered bulks append in batch order).
  const bulk = new MongoBulkWriteError({ message: 'm', code: 11000 }, [writeError(2, 11000, 'dup 2'), writeError(0, 121, 'validation 0')]);
  assert.deepEqual(failureKeys(bulk), { code: '121', type: '121' });
  // The lowest index without a code: the next rule is the type, never a later request.
  assert.deepEqual(failureKeys(new MongoBulkWriteError({ message: 'm' }, [writeError(0, 0, 'x'), writeError(1, 11000, 'y')])), { code: undefined, type: 'MongoBulkWriteError' });
  assert.deepEqual(failureKeys(new MongoBulkWriteError({ message: 'wc' }, [], { code: 64, errmsg: 'waiting for replication timed out' })), { code: '64', type: '64' });
  assert.deepEqual(failureKeys(new MongoBulkWriteError({ message: 'm', code: 91 })), { code: '91', type: '91' });
  // A driver error of one batch, wrapped by the driver: the rules apply to it.
  const network = new MongoNetworkError('connection closed');
  const wrapped = new MongoBulkWriteError(network);
  assert.equal(unwrapped(wrapped), network);
  assert.equal(unwrapped(bulk), bulk);
  assert.equal(unwrapped(network), network);
  assert.deepEqual(failureKeys(unwrapped(wrapped)), { code: undefined, type: 'MongoNetworkError' });
  // Client bulk: the lowest key of the map, then the write-concern errors, then the cause.
  const client = new MongoClientBulkWriteError('errors');
  client.writeErrors.set(1, { code: 11000, message: 'dup 1' });
  client.writeErrors.set(0, { code: 121, message: 'validation 0' });
  assert.deepEqual(failureKeys(client), { code: '121', type: '121' });
  const concern = new MongoClientBulkWriteError('wc');
  concern.writeConcernErrors.push({ code: 64, message: 'wc text' });
  assert.deepEqual(failureKeys(concern), { code: '64', type: '64' });
  const caused = new MongoClientBulkWriteError('caused');
  caused.cause = new MongoServerError('server', 13);
  assert.deepEqual(failureKeys(caused), { code: '13', type: '13' });
  const causedNetwork = new MongoClientBulkWriteError('caused');
  causedNetwork.cause = new MongoNetworkError('net');
  assert.deepEqual(failureKeys(causedNetwork), { code: undefined, type: 'MongoNetworkError' });
  assert.deepEqual(failureKeys(new MongoClientBulkWriteError('none')), { code: undefined, type: 'MongoClientBulkWriteError' });
  assert.deepEqual(failureKeys('text'), { code: undefined, type: 'Error' });
});

test('MG5 record text: server messages only, never documents or errInfo; credentials masked', () => {
  const server = new MongoServerError('E11000 duplicate key error collection: shop.items index: _id_ dup key: { _id: 1 }', 11000, { errInfo: { details: 'document-value' }, keyValue: { _id: 'document-value' } });
  assert.equal(recordText(server), 'E11000 duplicate key error collection: shop.items index: _id_ dup key: { _id: 1 }');
  const bulk = new MongoBulkWriteError({ message: 'dup 2' }, [writeError(2, 11000, 'dup 2'), writeError(0, 121, 'Document failed validation')]);
  assert.equal(recordText(bulk), 'Document failed validation');
  assert.ok(!recordText(bulk).includes('document-value'));
  assert.equal(recordText(new MongoBulkWriteError({ message: 'wc' }, [], { code: 64, errmsg: 'waiting for replication timed out' })), 'waiting for replication timed out');
  assert.equal(recordText(new MongoBulkWriteError({ message: 'own' })), 'own');
  const client = new MongoClientBulkWriteError('Mongo client bulk write encountered errors during execution.');
  client.writeErrors.set(3, { code: 11000, message: 'dup 3' });
  client.writeErrors.set(1, { code: 121, message: 'validation 1' });
  assert.equal(recordText(client), 'validation 1');
  const concern = new MongoClientBulkWriteError('wc');
  concern.writeConcernErrors.push({ code: 64, message: 'wc text' });
  assert.equal(recordText(concern), 'wc text');
  const caused = new MongoClientBulkWriteError('outer');
  caused.cause = new MongoServerError('inner server text', 13);
  assert.equal(recordText(caused), 'inner server text');
  assert.equal(recordText(new MongoClientBulkWriteError('outer only')), 'outer only');
  assert.equal(recordText('plain'), 'plain');
  assert.equal(recordText({}), '');
  assert.ok(!recordText(new Error('connect to mongodb://user:secret-pass@db.example.com failed')).includes('secret-pass'));
});

test('MG-D3 version gate: releases 7.0 to 7.10 only', () => {
  for (const v of ['7.0.0', '7.5.2', '7.10.0', '7.10.9']) assert.equal(supportedVersion(v), true, v);
  for (const v of ['6.22.0', '7.11.0', '8.0.0', '7.10.0-dev.20261210.sha.dfbc28d2', 'x', undefined, 7]) assert.equal(supportedVersion(v), false, String(v));
});

test('getMore links: the cursor map is bounded, oldest first', () => {
  state.clearCursorLinks();
  const ctx = { traceId: '0af7651916cd43dd8448eb211c80319c', spanId: 'b7ad6b7169203331', traceFlags: 1 };
  for (let i = 0; i < state.CURSOR_LINKS_MAX + 3; i += 1) state.rememberCursor(String(i + 1), ctx);
  assert.equal(state.cursorLinkCount(), state.CURSOR_LINKS_MAX);
  assert.equal(state.cursorCreator('1'), undefined);
  assert.deepEqual(state.cursorCreator(String(state.CURSOR_LINKS_MAX + 3)), ctx);
  state.rememberCursor('4', ctx); // refreshed: no longer the oldest
  state.forgetCursor('5');
  assert.equal(state.cursorCreator('5'), undefined);
  state.clearCursorLinks();
  assert.equal(state.cursorLinkCount(), 0);
});
