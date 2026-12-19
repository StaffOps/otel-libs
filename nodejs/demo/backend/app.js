// demo-node-backend wiring (logic in service.js, DE17 (b)): gRPC server (demo.v1.OrderService) with a PostgreSQL
// client (pg through @staffops/otel-helper-sql). specs/demo-environment
// DE3c; span demo.order.process, custom metrics (DE-D9), ADR-014 failures
// through the helper's withSpan (DE-D8, A45). Settings from the environment only (DE-D2, DE-D13):
//   DEMO_GRPC_PORT (50051), DEMO_PG_HOST (demo-postgres, host[:port]),
//   DEMO_PG_DB (demo_node), DEMO_PG_USER (demo_node), DEMO_PG_PASSWORD_FILE
//   (required), DEMO_SCHEMA_FILE (default
//   /etc/otel-libs-demo/schema.sql, baked into the image),
//   DEMO_MONGO_URI (mongodb://demo-mongo:27017/?replicaSet=demo). Serves
//   grpc.health.v1.Health next to demo.v1.OrderService.
// An ok order is also written to and read from MongoDB, best effort under 1 s
// (specs/mongodb-instrumentation MG-D10, lib/mongo.js).
//
// Loaded by main.js after setup(): every
// instrumented library (pg, mongodb and @grpc/grpc-js) is required here, after setup().
'use strict';

const { getMeter, getTracer, shutdown, withSpan } = require('@staffops/otel-helper');

// withSpan is the A45 span function (contract design D15); the published
// 0.3.0-rc.1 predates it (the pins are rc.2 now). Without it every failure would
// go unrecorded, so stop here instead.
if (typeof withSpan !== 'function') {
  throw new Error('@staffops/otel-helper has no withSpan (A45): build the demo image from the workspace '
    + '(the Dockerfile packs nodejs/packages over the published pins)');
}

const { ValueType } = require('@opentelemetry/api');
const grpc = require('@grpc/grpc-js');
const protoLoader = require('@grpc/proto-loader');
const pg = require('pg');
const { MongoClient } = require('mongodb');

const { loadOrderService, readSchema } = require('../lib/assets');
const { runSteps } = require('../lib/bounds');
const { mongoNames, mongoUri } = require('../lib/brokers');
const { healthHandlers, healthServiceDefinition } = require('../lib/health');
const { LANG, envOr, parseHostPort, portEnv, readSecretFile, runId } = require('../lib/config');
const { DEMO_SCOPE, errorTypeOf } = require('../lib/failure');
const { CODE } = require('../lib/grpc-status');
const { createStopper, onStopSignals } = require('../lib/lifecycle');
const { createDemoLogger } = require('../lib/logging');
const { createMongoMirror, mongoClientOptions } = require('../lib/mongo');
const { MONGO_CLOSE_MS, storeCloseStep } = require('../lib/shutdown-plan');
const { createBackend } = require('./service');

const env = process.env;
const RUN = runId(env);
const GRPC_PORT = portEnv(env, 'DEMO_GRPC_PORT', 50051);
const PG = parseHostPort(envOr(env, 'DEMO_PG_HOST', 'demo-postgres'), 5432, 'DEMO_PG_HOST');

const tracer = getTracer(DEMO_SCOPE);
const meter = getMeter(DEMO_SCOPE);
const log = createDemoLogger('demo-node-backend');

// DE-D9: integer counter and a seconds histogram with the shared boundaries.
const processed = meter.createCounter('demo.orders.processed', {
  valueType: ValueType.INT,
  unit: '{order}',
  description: 'Orders processed by the demo backend',
});
const duration = meter.createHistogram('demo.order.duration', {
  unit: 's',
  description: 'Time spent processing one order in the demo backend',
  advice: { explicitBucketBoundaries: [0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5] },
});

// The password stays in memory: the pool gets it as an option, never in a
// connection string, and nothing logs the pool's configuration.
const pool = new pg.Pool({
  host: PG.host,
  port: PG.port,
  database: envOr(env, 'DEMO_PG_DB', `demo_${LANG}`),
  user: envOr(env, 'DEMO_PG_USER', `demo_${LANG}`),
  password: readSecretFile(env, 'DEMO_PG_PASSWORD_FILE'),
  max: 4,
  connectionTimeoutMillis: 5_000,
  idleTimeoutMillis: 30_000,
});
pool.on('error', (err) => log.warn({ 'error.type': errorTypeOf(err) }, 'idle database connection failed'));

// MongoDB (MG-D10): no credentials in the demo; the driver connects on first use, so a
// MongoDB outage never blocks the start. The URI is never logged.
const MONGO = mongoNames(LANG);
const mongo = new MongoClient(mongoUri(env), mongoClientOptions('demo-node-backend'));
const { mirror } = createMongoMirror({ collection: () => mongo.db(MONGO.database).collection(MONGO.collection), log });

const backend = createBackend({
  withSpan, tracer, pool, run: RUN, log, processed, duration, readSchema, mirror,
});

const OrderService = loadOrderService(grpc, protoLoader);
const server = new grpc.Server();
server.addService(OrderService.service, backend.handlers);
// Bound only after the schema is applied, so SERVING means ready.
server.addService(healthServiceDefinition(grpc, protoLoader), healthHandlers(
  (service) => (service === '' || service === 'demo.v1.OrderService' ? 'SERVING' : undefined),
  CODE.NOT_FOUND,
));

const { stop } = createStopper({
  drain: async () => {
    await new Promise((resolve) => {
      server.tryShutdown(() => resolve());
      setTimeout(() => { server.forceShutdown(); resolve(); }, 4_000).unref();
    });
    await runSteps([
      storeCloseStep('postgres-pool-end', () => pool.end()),
      { name: 'mongodb-close', timeoutMs: MONGO_CLOSE_MS, run: () => mongo.close() },
    ], { log });
    await shutdown(5_000);
  },
});
onStopSignals(stop);

async function main() {
  await backend.applySchema();
  await new Promise((resolve, reject) => {
    server.bindAsync(`0.0.0.0:${GRPC_PORT}`, grpc.ServerCredentials.createInsecure(), (err) => (err ? reject(err) : resolve()));
  });
  log.info({ 'server.port': GRPC_PORT }, 'demo backend listening');
}

main().catch((err) => {
  log.error({ err }, 'demo backend failed to start');
  stop(1);
});
