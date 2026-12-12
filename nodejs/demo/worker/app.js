// demo-node-worker wiring: load driver (POST /orders to demo-node-api on the
// scenario cycle, root span demo.drive) and queue consumer (Redis Streams,
// CONSUMER span with a link to and parent = the producer). specs/demo-environment
// DE3c; DE-D5, DE-D6, DE-D7, DE-D8. The logic is in service.js (DE17 (b)).
// Settings from the environment only:
//   DEMO_API_URL (base URL, http://demo-node-api:8080), DEMO_REDIS_ADDR
//   (demo-redis:6379),
//   DEMO_REDIS_PASSWORD_FILE, DEMO_INTERVAL_SECONDS (5), DEMO_POLL_SECONDS (2).
//
// Loaded by main.js after setup(): every
// instrumented library (redis; fetch's undici) is required here, after setup().
'use strict';

const { getTracer, shutdown, startRootSpan } = require('@staffops/otel-helper');

const os = require('node:os');
const { createClient } = require('redis');

const { LANG, envOr, parseHostPort, readSecretFile, secondsEnv } = require('../lib/config');
const { DEMO_SCOPE, errorTypeOf } = require('../lib/failure');
const { createStopper, onStopSignals } = require('../lib/lifecycle');
const { createDemoLogger } = require('../lib/logging');
const { streamKey } = require('../lib/messaging');
const { FLUSH_TIMEOUT_MS, createWorker } = require('./service');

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

// Shutdown budget: drives in flight at most 8 s, then the flush at most 5 s (pod grace 15 s).
const { stop } = createStopper({
  drain: async () => {
    await worker.stop();
    await redis.close().catch(() => {});
    await shutdown(FLUSH_TIMEOUT_MS);
  },
});
onStopSignals(stop);

async function main() {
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
