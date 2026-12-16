// demo-node-worker wiring: load driver (POST /orders to demo-node-api on the
// scenario cycle, root span demo.drive) and queue consumer (Redis Streams,
// CONSUMER span with a link to and parent = the producer). specs/demo-environment
// DE3c; DE-D5, DE-D6, DE-D7, DE-D8. The logic is in service.js (DE17 (b)).
// Settings from the environment only:
//   DEMO_API_URL (base URL, http://demo-node-api:8080), DEMO_REDIS_ADDR
//   (demo-redis:6379),
//   DEMO_REDIS_PASSWORD_FILE, DEMO_INTERVAL_SECONDS (5), DEMO_POLL_SECONDS (2),
//   DEMO_KAFKA_BOOTSTRAP (demo-kafka:9092), DEMO_RABBITMQ_HOST (demo-rabbitmq),
//   DEMO_RABBITMQ_PORT_AMQP (5672), DEMO_RABBITMQ_USER (demo),
//   DEMO_RABBITMQ_PASSWORD_FILE (required).
// It also consumes the Kafka and RabbitMQ hops of the api (specs/messaging-instrumentation
// MQ-D25 item 5: Kafka process + commit; RabbitMQ every tenth message nacked into the
// dead-letter queue, whose depth gauge it registers).
//
// Loaded by main.js after setup(): every
// instrumented library (redis, kafkajs, amqplib; fetch's undici) is required here, after setup().
'use strict';

const { getTracer, shutdown, startRootSpan } = require('@staffops/otel-helper');

const os = require('node:os');
const { createClient } = require('redis');
const kafkajs = require('kafkajs');
const amqplib = require('amqplib');
const { registerQueueDepth } = require('@staffops/otel-helper-rabbitmq');

const { runSteps, settleWithin } = require('../lib/bounds');
const { RABBIT_SOCKET_OPTIONS, kafkaBrokers, kafkaClientId, kafkaNames, rabbitConnectOptions, rabbitNames } = require('../lib/brokers');
const { LANG, envOr, parseHostPort, readSecretFile, secondsEnv } = require('../lib/config');
const { DEMO_SCOPE, errorTypeOf } = require('../lib/failure');
const { createStopper, onStopSignals } = require('../lib/lifecycle');
const { createDemoLogger } = require('../lib/logging');
const { createKafkaConsumer } = require('../lib/kafka');
const { streamKey } = require('../lib/messaging');
const { createRabbitConsumer, createRabbitSession } = require('../lib/rabbitmq');
const { storeCloseStep, workerCloseSteps } = require('../lib/shutdown-plan');
const { DRIVE_GRACE_MS, FLUSH_TIMEOUT_MS, createOrderEventHandlers, createWorker } = require('./service');

const env = process.env;
const log = createDemoLogger('demo-node-worker');
const REDIS = parseHostPort(envOr(env, 'DEMO_REDIS_ADDR', 'demo-redis:6379'), 6379, 'DEMO_REDIS_ADDR');
const STREAM = streamKey(LANG);

const redis = createClient({
  socket: { host: REDIS.host, port: REDIS.port, connectTimeout: 5_000 },
  password: readSecretFile(env, 'DEMO_REDIS_PASSWORD_FILE'),
});
redis.on('error', (err) => log.warn({ 'error.type': errorTypeOf(err) }, 'redis connection error'));

const worker = createWorker({
  tracer: getTracer(DEMO_SCOPE),
  startRootSpan,
  log,
  redis,
  stream: STREAM,
  consumer: os.hostname(),
  redisAddr: REDIS,
  // DEMO_API_URL is a base URL; /orders is appended to it (a base path is kept, DE-D7 r3.4).
  apiBase: envOr(env, 'DEMO_API_URL', `http://demo-${LANG}-api:8080`).replace(/\/+$/, ''),
  intervalMs: secondsEnv(env, 'DEMO_INTERVAL_SECONDS', 5) * 1000,
  pollMs: secondsEnv(env, 'DEMO_POLL_SECONDS', 2) * 1000,
});

const handlers = createOrderEventHandlers(log);

// Kafka (MQ-D25 items 1-3, 5): group demo-workers-node, client.id demo-node-worker, eachMessage
// (the package's process span) with a commit after each message; no auto topic creation.
const KAFKA = kafkaNames(LANG);
const kafka = new kafkajs.Kafka({ clientId: kafkaClientId(LANG, 'worker'), brokers: kafkaBrokers(env), logLevel: kafkajs.logLevel.NOTHING });
const kafkaConsumer = createKafkaConsumer({
  createConsumer: () => kafka.consumer({ groupId: KAFKA.group, allowAutoTopicCreation: false }),
  admin: () => kafka.admin(),
  topic: KAFKA.topic,
  log,
  handle: handlers.kafka,
});

// RabbitMQ (MQ-D25 items 1-3, 5): topology declared on every new channel; every tenth message
// nacked without requeue (dead-lettered); the dead-letter queue depth gauge on each connection.
const RABBIT = rabbitNames(LANG);
const rabbitOptions = rabbitConnectOptions(env);
const rabbitConsumer = createRabbitConsumer({ names: RABBIT, handle: handlers.rabbitmq, registerQueueDepth, log });
const rabbitSession = createRabbitSession({
  connect: () => amqplib.connect(rabbitOptions, RABBIT_SOCKET_OPTIONS),
  confirm: false,
  names: RABBIT,
  log,
  onOpen: rabbitConsumer.onOpen,
});

// Shutdown budget (pod grace 15 s): the consumers stop during the drive grace (7.5 s; the
// final Kafka commit, then the current message and its commit finish), the flush and close
// calls take at most 1.5 s together (channels before connections, MQ-D25 item 5), the Redis
// close 0.3 s, then the telemetry flush 5 s.
const { stop } = createStopper({
  drain: async () => {
    rabbitSession.stop();
    await Promise.all([
      worker.stop(DRIVE_GRACE_MS),
      settleWithin(() => kafkaConsumer.stop(), DRIVE_GRACE_MS),
      settleWithin(() => rabbitConsumer.stop(), DRIVE_GRACE_MS),
    ]);
    await runSteps([
      ...workerCloseSteps({ kafkaConsumer, rabbitConsumer, rabbitSession }),
      storeCloseStep('redis-close', () => redis.close()),
    ], { log });
    await shutdown(FLUSH_TIMEOUT_MS);
  },
});
onStopSignals(stop);

async function main() {
  // Both consumers start in the background (declaration loops with backoff, MQ-D25 item 2).
  void kafkaConsumer.start();
  void rabbitSession.start();
  await redis.connect();
  await worker.ensureGroup();
  log.info({ 'messaging.destination.name': STREAM }, 'demo worker started');
  // The first demo.drive waits for the api's /health 200 (Redis and backend
  // ready), probed with tracing suppressed (DE-D11 r3.6: start-up race).
  if (!(await worker.waitForApi())) return;
  log.info({}, 'api ready, driving orders');
  worker.startDriving();
  await worker.consumeLoop();
}

main().catch((err) => {
  log.error({ err }, 'demo worker failed');
  stop(1);
});
