// demo-node-api wiring (logic in service.js, DE17 (b)): HTTP server (express, POST /orders), Redis cache client and
// queue producer (node-redis through @staffops/otel-helper-redis), gRPC
// client of demo-node-backend. specs/demo-environment DE3c; span
// demo.order.accept, PRODUCER span (DE-D6), ADR-014 failure for the
// unhandled scenario through the helper's withSpan (DE-D8, A45). Settings from the environment only:
//   DEMO_HTTP_PORT (8080), DEMO_BACKEND_ADDR (demo-node-backend:50051),
//   DEMO_REDIS_ADDR (demo-redis:6379), DEMO_REDIS_PASSWORD_FILE (required),
//   DEMO_KAFKA_BOOTSTRAP (demo-kafka:9092), DEMO_RABBITMQ_HOST (demo-rabbitmq),
//   DEMO_RABBITMQ_PORT_AMQP (5672), DEMO_RABBITMQ_USER (demo),
//   DEMO_RABBITMQ_PASSWORD_FILE (required).
// The Kafka and RabbitMQ hops of an ok order (specs/messaging-instrumentation
// MQ-D25 item 4) are in lib/order-events.js, lib/kafka.js and lib/rabbitmq.js.
//
// Loaded by main.js after setup(): every
// instrumented library (express, @grpc/grpc-js, redis, kafkajs and amqplib) is required here, after setup().
'use strict';

const { getTracer, shutdown, withSpan } = require('@staffops/otel-helper');

// withSpan is the A45 span function (contract design D15); the published
// 0.3.0-rc.1 predates it (the pins are rc.2 now). Without it every failure would
// go unrecorded, so stop here instead.
if (typeof withSpan !== 'function') {
  throw new Error('@staffops/otel-helper has no withSpan (A45): build the demo image from the workspace '
    + '(the Dockerfile packs nodejs/packages over the published pins)');
}

const { randomUUID } = require('node:crypto');
const grpc = require('@grpc/grpc-js');
const protoLoader = require('@grpc/proto-loader');
const { createClient } = require('redis');
const kafkajs = require('kafkajs');
const amqplib = require('amqplib');
const { storeContext, withOutbox } = require('@staffops/otel-helper-rabbitmq');

const { loadOrderService } = require('../lib/assets');
const { runSteps } = require('../lib/bounds');
const { RABBIT_SOCKET_OPTIONS, kafkaBrokers, kafkaClientId, kafkaNames, rabbitConnectOptions, rabbitNames } = require('../lib/brokers');
const { healthClient, isServing } = require('../lib/health');
const { LANG, envOr, parseHostPort, portEnv, readSecretFile, runId } = require('../lib/config');
const { DEMO_SCOPE, errorTypeOf } = require('../lib/failure');
const { createStopper, onStopSignals } = require('../lib/lifecycle');
const { createDemoLogger } = require('../lib/logging');
const { KAFKA_CLIENT_TIMEOUTS, KAFKA_PRODUCER_RETRY, createKafkaSender } = require('../lib/kafka');
const { streamKey } = require('../lib/messaging');
const { createOrderEvents } = require('../lib/order-events');
const { createRabbitPublisher, createRabbitSession } = require('../lib/rabbitmq');
// Shutdown budget (pod grace 15 s): server close 4 s, messaging flush + close 1.5 s, telemetry 5 s.
const { API_SERVER_CLOSE_MS, API_SETTLE_MS, API_TELEMETRY_FLUSH_MS, apiCloseSteps, storeCloseStep } = require('../lib/shutdown-plan');
const { createApi } = require('./service');

const env = process.env;
const RUN = runId(env);
const HTTP_PORT = portEnv(env, 'DEMO_HTTP_PORT', 8080);
const BACKEND_ADDR = envOr(env, 'DEMO_BACKEND_ADDR', `demo-${LANG}-backend:50051`);
const REDIS = parseHostPort(envOr(env, 'DEMO_REDIS_ADDR', 'demo-redis:6379'), 6379, 'DEMO_REDIS_ADDR');
const STREAM = streamKey(LANG);
const BACKEND_DEADLINE_MS = 5_000;

const tracer = getTracer(DEMO_SCOPE);
const log = createDemoLogger('demo-node-api');

// Password as an option, never in a URL (no userinfo anywhere, DR12).
const redis = createClient({
  socket: { host: REDIS.host, port: REDIS.port, connectTimeout: 5_000 },
  password: readSecretFile(env, 'DEMO_REDIS_PASSWORD_FILE'),
});
redis.on('error', (err) => log.warn({ 'error.type': errorTypeOf(err) }, 'redis connection error'));

// Kafka (MQ-D25 items 1-3): client.id demo-node-api, no auto topic creation, acks from all.
// logLevel NOTHING: kafkajs logs error text; the demo logs failures by type only.
const KAFKA = kafkaNames(LANG);
// Timeouts and retries keep one send within 10 s (lib/kafka.js kafkaSendWorstCaseMs).
const kafka = new kafkajs.Kafka({
  clientId: kafkaClientId(LANG, 'api'),
  brokers: kafkaBrokers(env),
  logLevel: kafkajs.logLevel.NOTHING,
  ...KAFKA_CLIENT_TIMEOUTS,
  retry: KAFKA_PRODUCER_RETRY,
});
const kafkaProducer = kafka.producer({ allowAutoTopicCreation: false, retry: KAFKA_PRODUCER_RETRY });
let stopping = false;
const kafkaSender = createKafkaSender({ kafka, producer: kafkaProducer, topic: KAFKA.topic, log, isStopping: () => stopping });

// RabbitMQ (MQ-D25 items 1-3): one confirm channel, topology declared on every new channel,
// mandatory publishes with a message id each; the password is a connect() option, never a URL.
const RABBIT = rabbitNames(LANG);
const rabbitOptions = rabbitConnectOptions(env);
let rabbitSession;
const rabbitPublisher = createRabbitPublisher({ session: { current: () => rabbitSession.current() }, names: RABBIT, newId: () => randomUUID().replaceAll('-', '') });
rabbitSession = createRabbitSession({
  connect: () => amqplib.connect(rabbitOptions, RABBIT_SOCKET_OPTIONS),
  confirm: true,
  names: RABBIT,
  log,
  onOpen: async ({ channel }) => rabbitPublisher.attach(channel),
});

const { publishOrderEvents } = createOrderEvents({ tracer, log, kafka: kafkaSender, rabbit: rabbitPublisher, storeContext, withOutbox });

const OrderService = loadOrderService(grpc, protoLoader);
const backend = new OrderService(BACKEND_ADDR, grpc.credentials.createInsecure());
// grpc.health.v1 calls produce no span (the helper filters them, HOW-TO §3).
const backendHealth = healthClient(grpc, protoLoader, BACKEND_ADDR);
const HEALTH_TIMEOUT_MS = 1_000;

/** One PlaceOrder call with a deadline; resolves `{reply}` or `{code}` (never rejects). */
function placeOrder(order) {
  return new Promise((resolve) => {
    backend.PlaceOrder(order, { deadline: Date.now() + BACKEND_DEADLINE_MS }, (err, reply) => {
      resolve(err ? { code: err.code } : { reply });
    });
  });
}

const { app, setListening } = createApi({
  withSpan,
  tracer,
  log,
  redis,
  lang: LANG,
  stream: STREAM,
  redisAddr: REDIS,
  run: RUN,
  placeOrder,
  isBackendServing: () => isServing(backendHealth, 'demo.v1.OrderService', HEALTH_TIMEOUT_MS),
  publishOrderEvents,
  // Ready only after the first declaration of both topologies; latched (MQ-D25 item 2).
  isMessagingReady: () => kafkaSender.ready() && rabbitSession.ready(),
});

let server;
const { stop } = createStopper({
  drain: async () => {
    stopping = true;
    rabbitSession.stop();
    await new Promise((resolve) => {
      if (server === undefined) return resolve();
      server.close(() => resolve());
      setTimeout(resolve, API_SERVER_CLOSE_MS).unref();
      return undefined;
    });
    backend.close();
    backendHealth.close();
    // Flush the producers, then close the clients, channels before connections (MQ-D25 item 5).
    await runSteps([
      storeCloseStep('redis-close', () => redis.close()),
      ...apiCloseSteps({ rabbitPublisher, kafkaProducer, rabbitSession }),
    ], { log });
    await new Promise((resolve) => setTimeout(resolve, API_SETTLE_MS));
    await shutdown(API_TELEMETRY_FLUSH_MS);
  },
});
onStopSignals(stop);

async function main() {
  // Declaration loops run in the background with backoff; /health waits for both (latched).
  void kafkaSender.start();
  void rabbitSession.start();
  await redis.connect();
  server = app.listen(HTTP_PORT, '0.0.0.0', (err) => {
    if (err) return;
    setListening(true);
    log.info({ 'server.port': HTTP_PORT }, 'demo api listening');
  });
  server.on('error', (err) => {
    log.error({ err }, 'HTTP listen failed');
    stop(1);
  });
}

main().catch((err) => {
  log.error({ err }, 'demo api failed to start');
  stop(1);
});
