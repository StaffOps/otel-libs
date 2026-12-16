// Shutdown order and budget of the messaging and MongoDB clients
// (specs/messaging-instrumentation MQ-D25 item 5; specs/mongodb-instrumentation
// MG-D10). In both apps: stop the server or the consumer (the current message and
// its commit finish), flush the producers, close the clients — RabbitMQ channels
// before their connection — then flush telemetry. Each flush or close has its own
// timeout, together at most 1.5 s; an overrun abandons that call and goes on.
'use strict';

/** What the flush and close steps of one app take at most, together (MQ-D25 item 5). */
const MESSAGING_CLOSE_BUDGET_MS = 1_500;

/** The pod's terminationGracePeriodSeconds (demo.sh), in ms. */
const POD_GRACE_MS = 15_000;

/** The api's HTTP server close (requests in flight finish), before the messaging steps. */
const API_SERVER_CLOSE_MS = 4_000;

/** The api's pause between the client closes and the telemetry flush, and its telemetry flush. */
const API_SETTLE_MS = 100;
const API_TELEMETRY_FLUSH_MS = 5_000;

/** Per-call timeouts (chosen, not measured); each app's sum is MESSAGING_CLOSE_BUDGET_MS. */
const API_TIMEOUTS = Object.freeze({ rabbitFlushMs: 300, kafkaDisconnectMs: 400, channelMs: 300, connectionMs: 500 });
// The worker's final Kafka commit runs in kafkaConsumer.stop(), inside the drive grace (kafkajs drops the group at stop()).
const WORKER_TIMEOUTS = Object.freeze({ disconnectMs: 500, gaugeMs: 100, channelMs: 400, connectionMs: 500 });

/** The Redis client close (api, worker) and the PostgreSQL pool end (backend): one step each. */
const STORE_CLOSE_MS = 300;

/** One bounded close step of a store client (Redis quit, pg pool end); errors are WARNs of runSteps. */
function storeCloseStep(name, close) {
  return { name, timeoutMs: STORE_CLOSE_MS, run: close };
}

/** The api's MongoDB-free steps: flush the producers (RabbitMQ confirms, Kafka disconnect), then close RabbitMQ. */
function apiCloseSteps({ rabbitPublisher, kafkaProducer, rabbitSession }) {
  const t = API_TIMEOUTS;
  return [
    { name: 'rabbitmq-confirms', timeoutMs: t.rabbitFlushMs, run: () => rabbitPublisher.flush() },
    // kafkajs sends at once (no linger): the disconnect is the flush.
    { name: 'kafka-producer-disconnect', timeoutMs: t.kafkaDisconnectMs, run: () => kafkaProducer.disconnect() },
    ...rabbitSession.closeSteps({ channelMs: t.channelMs, connectionMs: t.connectionMs }),
  ];
}

/** The worker's steps after its consumers stopped: the Kafka disconnect, the gauge, then RabbitMQ. */
function workerCloseSteps({ kafkaConsumer, rabbitConsumer, rabbitSession }) {
  const t = WORKER_TIMEOUTS;
  return [
    ...kafkaConsumer.closeSteps({ disconnectMs: t.disconnectMs }),
    ...rabbitConsumer.closeSteps({ gaugeMs: t.gaugeMs }),
    ...rabbitSession.closeSteps({ channelMs: t.channelMs, connectionMs: t.connectionMs }),
  ];
}

/** The backend's MongoDB close (MG-D10): after the PostgreSQL pool, before the telemetry flush. */
const MONGO_CLOSE_MS = 1_000;

module.exports = {
  API_SERVER_CLOSE_MS, API_SETTLE_MS, API_TELEMETRY_FLUSH_MS, API_TIMEOUTS, MESSAGING_CLOSE_BUDGET_MS, MONGO_CLOSE_MS, POD_GRACE_MS,
  STORE_CLOSE_MS, WORKER_TIMEOUTS, apiCloseSteps, storeCloseStep, workerCloseSteps,
};
