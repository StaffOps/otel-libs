// The api's messaging send path of an `ok` order (specs/messaging-instrumentation
// MQ-D25 item 4): a plain Kafka send, and a RabbitMQ publish through the outbox —
// demo.order.accept stores its context with the package's storeContext(), and the
// INTERNAL span demo.outbox.relay publishes inside withOutbox(), so the send span is a
// child of demo.order.accept and links to demo.outbox.relay (MQ-D9). Both hops run at
// the same time under one bound of 2 s; a failure, a return or the bound is one WARN
// record per hop in the demo's own logger ("order event not published",
// messaging.system.name, error.type; the bound is TimeoutError), and the order is still
// answered 201. demo.outbox.relay stays Unset on a failure: the send span carries the
// error (cross-language decision of MX19). The store is a variable, not a table.
'use strict';

const { SpanKind } = require('@opentelemetry/api');

const { deadline, settleWithin } = require('./bounds');
const { errorTypeOf } = require('./failure');
const { kafkaErrorType } = require('./kafka');

/** The one bound of both hops (MQ-D25 item 4; chosen, not measured). */
const PUBLISH_BOUND_MS = 2_000;

/** The message body of both hops: the order id and the scenario, as the Redis entry. */
function orderEventBody(order) {
  return Buffer.from(JSON.stringify({ order_id: order.order_id, scenario: order.scenario }));
}

/**
 * @param {object} deps
 *   `{ tracer, log, kafka: { send(body) }, rabbit: { publish(body) }, storeContext(), withOutbox(stored, fn),
 *      boundMs = PUBLISH_BOUND_MS, timers = globalThis }`
 * @returns `publishOrderEvents(order)`: resolves once both hops settled or the bound passed; never rejects.
 */
function createOrderEvents(deps) {
  const { tracer, log, kafka, rabbit, storeContext, withOutbox, boundMs = PUBLISH_BOUND_MS, timers = globalThis } = deps;

  /** The outbox relay: its own INTERNAL span, the publish inside the stored context's outbox scope. */
  function relay(stored, body) {
    return tracer.startActiveSpan('demo.outbox.relay', { kind: SpanKind.INTERNAL }, async (span) => {
      try {
        await withOutbox(stored, () => rabbit.publish(body));
      } finally {
        // Unset on a failure too: the publish span carries the error, the WARN below is the record.
        span.end();
      }
    });
  }

  async function publishOrderEvents(order) {
    const body = orderEventBody(order);
    // Stored in demo.order.accept (the active span): the outbox row's context.
    const stored = storeContext();
    const bound = deadline(boundMs, timers);
    try {
      // error.type as the helper's send span names it: the Kafka protocol name, the AMQP reply name.
      const hops = [
        ['kafka', () => kafka.send(body, { expired: bound.expired }), kafkaErrorType],
        ['rabbitmq', () => relay(stored, body), errorTypeOf],
      ];
      const outcomes = await Promise.all(hops.map(([, fn]) => settleWithin(fn, boundMs, { expired: bound.expired })));
      outcomes.forEach((outcome, i) => {
        if (outcome.ok) return;
        log.warn({ 'messaging.system.name': hops[i][0], 'error.type': hops[i][2](outcome.error) }, 'order event not published');
      });
      return outcomes.map((outcome, i) => ({ system: hops[i][0], ok: outcome.ok }));
    } finally {
      bound.cancel();
    }
  }

  return { publishOrderEvents, relay };
}

module.exports = { PUBLISH_BOUND_MS, createOrderEvents, orderEventBody };
