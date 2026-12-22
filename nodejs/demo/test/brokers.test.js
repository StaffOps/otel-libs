'use strict';

const assert = require('node:assert/strict');
const { test } = require('node:test');

const {
  DLQ_MAX_LENGTH, kafkaBrokers, kafkaClientId, kafkaNames, mongoNames, mongoUri, rabbitConnectOptions, rabbitNames,
} = require('../lib/brokers');

test('names per language differ per system (MQ-D25 item 1, MG-D10)', () => {
  assert.deepEqual(kafkaNames('node'), { topic: 'demo.node.orders.kafka', group: 'demo-workers-node' });
  assert.equal(kafkaClientId('node', 'api'), 'demo-node-api');
  assert.equal(kafkaClientId('node', 'worker'), 'demo-node-worker');
  assert.deepEqual(rabbitNames('node'), {
    exchange: 'demo.node.orders.rabbitmq',
    queue: 'demo.node.orders.rabbitmq',
    routingKey: 'order',
    dlx: 'demo.node.orders.rabbitmq.dlq',
    dlq: 'demo.node.orders.rabbitmq.dlq',
  });
  assert.equal(DLQ_MAX_LENGTH, 10);
  assert.deepEqual(mongoNames('node'), { database: 'demo_mongo_node', collection: 'orders' });
  assert.notEqual(mongoNames('node').database, 'demo_node', 'differs from the PostgreSQL database');
});

test('kafkaBrokers: default, and a trimmed comma list without empty entries', () => {
  assert.deepEqual(kafkaBrokers({}), ['demo-kafka:9092']);
  assert.deepEqual(kafkaBrokers({ DEMO_KAFKA_BOOTSTRAP: ' k1:9092, ,k2:9093,' }), ['k1:9092', 'k2:9093']);
  assert.deepEqual(kafkaBrokers({ DEMO_KAFKA_PORT: 'tcp://10.0.0.1:9092' }), ['demo-kafka:9092'], 'service-link variables are not read');
});

test('mongoUri: default and override', () => {
  assert.equal(mongoUri({}), 'mongodb://demo-mongo:27017/?replicaSet=demo');
  assert.equal(mongoUri({ DEMO_MONGO_URI: 'mongodb://m:1/' }), 'mongodb://m:1/');
});

test('rabbitConnectOptions: an options object (no URL), the password read from the named file', () => {
  const reads = [];
  const readFile = (file, enc) => { reads.push([file, enc]); return 'secret-value\n'; };
  const opts = rabbitConnectOptions({ DEMO_RABBITMQ_PASSWORD_FILE: '/etc/demo/rabbit' }, readFile);
  assert.deepEqual(reads, [['/etc/demo/rabbit', 'utf8']]);
  const { password, ...rest } = opts;
  assert.equal(typeof password, 'string');
  assert.deepEqual(rest, {
    protocol: 'amqp', hostname: 'demo-rabbitmq', port: 5672, username: 'demo', vhost: '/', heartbeat: 30,
  });
  assert.ok(!Object.values(rest).some((v) => typeof v === 'string' && v.includes('://')), 'no URL anywhere');
});

test('rabbitConnectOptions: host, port and user from the environment; service-link variables ignored', () => {
  const env = {
    DEMO_RABBITMQ_HOST: 'rmq', DEMO_RABBITMQ_PORT_AMQP: '5673', DEMO_RABBITMQ_USER: 'u',
    DEMO_RABBITMQ_PASSWORD_FILE: '/p', DEMO_RABBITMQ_PORT: 'tcp://10.0.0.2:5672', DEMO_RABBITMQ_SERVICE_HOST: '10.0.0.2',
  };
  const opts = rabbitConnectOptions(env, () => 'x');
  assert.equal(opts.hostname, 'rmq');
  assert.equal(opts.port, 5673);
  assert.equal(opts.username, 'u');
});

test('rabbitConnectOptions: a missing or unreadable password file fails naming the variable only', () => {
  assert.throws(() => rabbitConnectOptions({}, () => 'x'), /DEMO_RABBITMQ_PASSWORD_FILE/);
  const unreadable = () => { throw Object.assign(new Error('nope'), { code: 'ENOENT' }); };
  assert.throws(() => rabbitConnectOptions({ DEMO_RABBITMQ_PASSWORD_FILE: '/p' }, unreadable), /DEMO_RABBITMQ_PASSWORD_FILE: cannot read the file \(ENOENT\)/);
  assert.throws(() => rabbitConnectOptions({ DEMO_RABBITMQ_PASSWORD_FILE: '/p' }, () => '\n'), /DEMO_RABBITMQ_PASSWORD_FILE: the file is empty/);
});
