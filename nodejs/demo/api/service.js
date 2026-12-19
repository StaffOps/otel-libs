// demo-node-api logic (specs/demo-environment DE3c; DE-D6, DE-D7, DE-D8): the
// express app (POST /orders in demo.order.accept, GET /health), the quote
// cache and the PRODUCER span around XADD. Collaborators are injected so the
// logic is unit-tested with fakes (DE17 (b)); app.js wires the real Redis
// client, gRPC clients and listener.
'use strict';

const http = require('node:http');
const { SpanStatusCode, context: contextApi } = require('@opentelemetry/api');
const express = require('express');

const { DemoUnhandledError } = require('../lib/errors');
const { errorTypeOf, markPropagated } = require('../lib/failure');
const { httpStatusForGrpc } = require('../lib/grpc-status');
const { injectCarrier, producerSpan, quoteKey } = require('../lib/messaging');
const { parseOrderBody } = require('../lib/orders');

const QUOTE_TTL_SECONDS = 30;
const STREAM_MAXLEN = 1000;

/**
 * @param {object} deps
 *   `{ withSpan, tracer, log, redis, lang, stream, redisAddr: {host, port}, run,
 *      placeOrder(order) -> Promise<{reply} | {code}>, isBackendServing() -> Promise<boolean>,
 *      publishOrderEvents?(order) -> Promise (the Kafka and RabbitMQ hops, lib/order-events.js),
 *      isMessagingReady?() -> boolean (both topologies declared once, latched) }`
 * @returns {{ app: import('express').Express, setListening(value: boolean): void }}
 */
function createApi(deps) {
  const { withSpan, tracer, log, redis, lang, stream, redisAddr, run, placeOrder, isBackendServing } = deps;
  const { publishOrderEvents, isMessagingReady = () => true } = deps;
  let listening = false;

  /**
   * The customer's cached quote; a miss computes and caches it for 30 s. A
   * cache failure is not fatal: one WARN, the order goes on (DE-D7 r3.5).
   */
  async function refreshQuote(customer) {
    try {
      const key = quoteKey(lang, customer);
      if ((await redis.get(key)) !== null) return;
      await redis.set(key, JSON.stringify({ customer, tier: 'standard' }), { expiration: { type: 'EX', value: QUOTE_TTL_SECONDS } });
    } catch (err) {
      log.warn({ 'error.type': errorTypeOf(err) }, 'quote cache unavailable');
    }
  }

  /**
   * PRODUCER span around XADD, the current context injected into the message
   * fields; the entry carries order_id and scenario only besides the
   * propagation fields (DE-D6, DE-D7 r3.5). A failed publish is not fatal: the
   * span is ERROR without an event of its own, one WARN after it ends, and the
   * answer stays 201.
   */
  async function publish(order) {
    const { name, options } = producerSpan(stream, redisAddr);
    const failure = await tracer.startActiveSpan(name, options, async (span) => {
      try {
        const fields = { ...injectCarrier(contextApi.active()), order_id: order.order_id, scenario: order.scenario };
        const id = await redis.xAdd(stream, '*', fields, { TRIM: { strategy: 'MAXLEN', strategyModifier: '~', threshold: STREAM_MAXLEN } });
        span.setAttribute('messaging.message.id', String(id));
        return undefined;
      } catch (err) {
        span.setStatus({ code: SpanStatusCode.ERROR });
        return err;
      } finally {
        span.end();
      }
    });
    if (failure !== undefined) log.warn({ 'error.type': errorTypeOf(failure) }, 'order event not published');
  }

  /**
   * The work of POST /orders in demo.order.accept, run by the helper's withSpan
   * (contract design D15). The unhandled scenario throws here: withSpan marks
   * the span (status ERROR without description, error.type DemoUnhandledError,
   * no exception event), writes the one ERROR record with the message and the
   * stack in its context, ends it, and only then rethrows for express to answer
   * 500 (DE-D7 r3.4: end the span before re-raising).
   */
  function accept(order) {
    return withSpan('demo.order.accept', async (span) => {
      if (order.scenario === 'unhandled') throw new DemoUnhandledError(`boom unh-${run}`);
      await refreshQuote(order.customer);
      const placed = await placeOrder(order);
      if (placed.code !== undefined) {
        // The backend owns the failure (its span and record name it): ERROR
        // without description, error.type = the answered HTTP status (as the
        // worker's demo.drive), no event, no record here (DE-D8 note of
        // 2026-11-17); 422 / 409 for the business codes, 502 for any other (r3.5).
        const status = httpStatusForGrpc(placed.code);
        markPropagated(span, status);
        return { status, body: { detail: http.STATUS_CODES[status] } };
      }
      await publish(order);
      // The Kafka and RabbitMQ hops (MQ-D25 item 4): ok only, bounded, never fail the order.
      if (order.scenario === 'ok' && publishOrderEvents !== undefined) await publishOrderEvents(order);
      return { status: 201, body: { order_id: placed.reply.order_id, status: placed.reply.status } };
    }, { tracer, attributes: { 'demo.scenario': order.scenario, 'order.id': order.order_id } });
  }

  const app = express();
  app.use(express.json({ limit: '16kb' }));

  // 200 only when the listener is up, Redis is connected, the messaging topology
  // was declared once (latched, MQ-D25 item 2) and the backend's grpc.health.v1
  // answers SERVING; else 503 (DE-D7 r3.5, DE-D11 r3.6).
  app.get('/health', async (_req, res) => {
    const ready = listening && redis.isReady && isMessagingReady() && (await isBackendServing());
    res.status(ready ? 200 : 503).json({ status: ready ? 'ok' : 'starting' });
  });

  app.post('/orders', async (req, res) => {
    const parsed = parseOrderBody(req.body);
    if (parsed.error) {
      res.status(400).json({ detail: parsed.error });
      return;
    }
    const out = await accept(parsed.order);
    res.status(out.status).json(out.body);
  });

  app.use((_req, res) => {
    res.status(404).json({ detail: 'Not Found' });
  });

  // Final error handler: maps an escaped error to 500 (a malformed body to its
  // 4xx) with a fixed text. It logs nothing: the owning span already wrote the
  // ERROR record (DE-D8), and express's default handler would print the stack
  // to stderr outside any span.
  app.use((err, _req, res, next) => {
    const status = Number.isInteger(err?.status) && err.status >= 400 && err.status < 500 ? err.status : 500;
    if (res.headersSent) return next(err);
    res.status(status).json({ detail: http.STATUS_CODES[status] ?? 'Error' });
  });

  return { app, setListening: (value) => { listening = value; } };
}

module.exports = { createApi };
