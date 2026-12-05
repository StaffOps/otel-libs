// demo-node-api wiring (logic in service.js, DE17 (b)): HTTP server (express, POST /orders), Redis cache client and
// queue producer (node-redis through @staffops/otel-helper-redis), gRPC
// client of demo-node-backend. specs/demo-environment DE3c; span
// demo.order.accept, PRODUCER span (DE-D6), ADR-014 failure for the
// unhandled scenario through the helper's withSpan (DE-D8, A45). Settings from the environment only:
//   DEMO_HTTP_PORT (8080), DEMO_BACKEND_ADDR (demo-node-backend:50051),
//   DEMO_REDIS_ADDR (demo-redis:6379), DEMO_REDIS_PASSWORD_FILE (required).
//
// Loaded by main.js after setup(): every
// instrumented library (express, @grpc/grpc-js and redis) is required here, after setup().
'use strict';

const { getTracer, shutdown, withSpan } = require('@staffops/otel-helper');

// withSpan is the A45 span function (contract design D15); the published
// 0.3.0-rc.1 predates it (the pins are rc.2 now). Without it every failure would
// go unrecorded, so stop here instead.
if (typeof withSpan !== 'function') {
  throw new Error('@staffops/otel-helper has no withSpan (A45): build the demo image from the workspace '
    + '(the Dockerfile packs nodejs/packages over the published pins)');
}

const grpc = require('@grpc/grpc-js');
const protoLoader = require('@grpc/proto-loader');
const { createClient } = require('redis');

const { loadOrderService } = require('../lib/assets');
const { healthClient, isServing } = require('../lib/health');
const { LANG, envOr, parseHostPort, portEnv, readSecretFile, runId } = require('../lib/config');
const { DEMO_SCOPE, errorTypeOf } = require('../lib/failure');
const { createStopper, onStopSignals } = require('../lib/lifecycle');
const { createDemoLogger } = require('../lib/logging');
const { streamKey } = require('../lib/messaging');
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
});

let server;
const { stop } = createStopper({
  drain: async () => {
    await new Promise((resolve) => {
      if (server === undefined) return resolve();
      server.close(() => resolve());
      setTimeout(resolve, 4_000).unref();
      return undefined;
    });
    backend.close();
    backendHealth.close();
    await redis.close().catch(() => {});
    await new Promise((resolve) => setTimeout(resolve, 100));
    await shutdown(5_000);
  },
});
onStopSignals(stop);

async function main() {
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
