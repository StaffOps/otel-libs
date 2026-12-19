'use strict';

const assert = require('node:assert/strict');
const { test } = require('node:test');

const { runSteps, stepsBudget } = require('../lib/bounds');
const { createKafkaConsumer } = require('../lib/kafka');
const { createRabbitConsumer, createRabbitSession } = require('../lib/rabbitmq');
const { rabbitNames } = require('../lib/brokers');
const {
  API_TIMEOUTS, MESSAGING_CLOSE_BUDGET_MS, MONGO_CLOSE_MS, WORKER_TIMEOUTS, apiCloseSteps, workerCloseSteps,
} = require('../lib/shutdown-plan');

const log = { info() {}, warn() {} };
const NAMES = rabbitNames('node');
const sum = (o) => Object.values(o).reduce((a, b) => a + b, 0);

/** A real session, never started: its close steps are no-ops here (their order is tested in rabbitmq.test.js). */
function recordedSession() {
  return createRabbitSession({ connect: async () => { throw new Error('unused'); }, confirm: true, names: NAMES, log, pause: async () => {} });
}

test('budgets: 1.5 s for the flush and close steps of each app; MongoDB close 1 s; timeouts frozen', () => {
  assert.equal(MESSAGING_CLOSE_BUDGET_MS, 1500);
  assert.equal(sum(API_TIMEOUTS), MESSAGING_CLOSE_BUDGET_MS);
  assert.equal(sum(WORKER_TIMEOUTS), MESSAGING_CLOSE_BUDGET_MS);
  assert.equal(MONGO_CLOSE_MS, 1000);
  assert.ok(Object.isFrozen(API_TIMEOUTS));
  assert.ok(Object.isFrozen(WORKER_TIMEOUTS));
});

test('api: producers flushed (RabbitMQ confirms, Kafka disconnect) before the RabbitMQ channel, then the connection', async () => {
  const events = [];
  const steps = apiCloseSteps({
    rabbitPublisher: { flush: async () => { events.push('rabbit.flush'); } },
    kafkaProducer: { disconnect: async () => { events.push('kafka.disconnect'); } },
    rabbitSession: recordedSession(),
  });
  assert.deepEqual(steps.map((s) => s.name), ['rabbitmq-confirms', 'kafka-producer-disconnect', 'rabbitmq-channel-close', 'rabbitmq-connection-close']);
  assert.deepEqual(steps.map((s) => s.timeoutMs), [300, 400, 300, 500]);
  assert.equal(stepsBudget(steps), MESSAGING_CLOSE_BUDGET_MS);
  await runSteps(steps, { log });
  assert.deepEqual(events, ['rabbit.flush', 'kafka.disconnect']);
});

test('worker: Kafka disconnect (its final commit is in stop()), gauge, then RabbitMQ channel before connection; sum 1.5 s', () => {
  const kafkaConsumer = createKafkaConsumer({ createConsumer() {}, admin() {}, topic: 't', log, handle() {} });
  const rabbitConsumer = createRabbitConsumer({ names: NAMES, handle() {}, log });
  const steps = workerCloseSteps({ kafkaConsumer, rabbitConsumer, rabbitSession: recordedSession() });
  assert.deepEqual(steps.map((s) => [s.name, s.timeoutMs]), [
    ['kafka-consumer-disconnect', 500],
    ['rabbitmq-gauge-unregister', 100],
    ['rabbitmq-channel-close', 400],
    ['rabbitmq-connection-close', 500],
  ]);
  assert.equal(stepsBudget(steps), MESSAGING_CLOSE_BUDGET_MS);
});
