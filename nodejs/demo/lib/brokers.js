// Names and connection settings of the demo's Kafka, RabbitMQ and MongoDB legs
// (specs/messaging-instrumentation MQ-D25 item 1; specs/mongodb-instrumentation
// MG-D10). Settings come from the environment only; the RabbitMQ password from a
// file, never logged and never put in a URL (DE-D13, DR12). The Kubernetes
// service-link variables (DEMO_KAFKA_PORT, DEMO_RABBITMQ_PORT, *_SERVICE_HOST)
// collide with these names and are never read.
'use strict';

const { envOr, portEnv, readSecretFile } = require('./config');

/** Kafka topic (one partition, replication 1) and consumer group of a language. */
function kafkaNames(lang) {
  return { topic: `demo.${lang}.orders.kafka`, group: `demo-workers-${lang}` };
}

/** Kafka client.id of a role (`api`, `worker`). */
function kafkaClientId(lang, role) {
  return `demo-${lang}-${role}`;
}

/** Messages the dead-letter queue keeps (x-max-length); it has no consumer. */
const DLQ_MAX_LENGTH = 10;

/**
 * RabbitMQ names of a language: a direct exchange and a queue of the same name bound with
 * the routing key `order`, the queue dead-lettering to a fanout exchange, and the
 * dead-letter queue (same name as that exchange) bound to it.
 */
function rabbitNames(lang) {
  const base = `demo.${lang}.orders.rabbitmq`;
  return { exchange: base, queue: base, routingKey: 'order', dlx: `${base}.dlq`, dlq: `${base}.dlq` };
}

/** MongoDB database and collection of a language (the database name differs from PostgreSQL's demo_<lang>). */
function mongoNames(lang) {
  return { database: `demo_mongo_${lang}`, collection: 'orders' };
}

/** The Kafka bootstrap servers: DEMO_KAFKA_BOOTSTRAP, a comma-separated host:port list. */
function kafkaBrokers(env) {
  return envOr(env, 'DEMO_KAFKA_BOOTSTRAP', 'demo-kafka:9092').split(',').map((b) => b.trim()).filter((b) => b !== '');
}

/**
 * The amqplib connect() object (never a URL: no userinfo anywhere): DEMO_RABBITMQ_HOST,
 * DEMO_RABBITMQ_PORT_AMQP, DEMO_RABBITMQ_USER, DEMO_RABBITMQ_PASSWORD_FILE (required), vhost `/`.
 */
function rabbitConnectOptions(env, readFile) {
  return {
    protocol: 'amqp',
    hostname: envOr(env, 'DEMO_RABBITMQ_HOST', 'demo-rabbitmq'),
    port: portEnv(env, 'DEMO_RABBITMQ_PORT_AMQP', 5672),
    username: envOr(env, 'DEMO_RABBITMQ_USER', 'demo'),
    password: readSecretFile(env, 'DEMO_RABBITMQ_PASSWORD_FILE', readFile),
    vhost: '/',
    heartbeat: 30,
  };
}

/** amqplib's socket options: a connection attempt that does not finish in 5 s fails (and is retried with backoff). */
const RABBIT_SOCKET_OPTIONS = Object.freeze({ timeout: 5_000 });

/** The MongoDB connection string: DEMO_MONGO_URI (no credentials in the demo). */
function mongoUri(env) {
  return envOr(env, 'DEMO_MONGO_URI', 'mongodb://demo-mongo:27017/?replicaSet=demo');
}

module.exports = {
  DLQ_MAX_LENGTH, RABBIT_SOCKET_OPTIONS, kafkaBrokers, kafkaClientId, kafkaNames, mongoNames, mongoUri, rabbitConnectOptions, rabbitNames,
};
