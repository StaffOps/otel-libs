// Node.js MongoDB probe (specs/mongodb-instrumentation MT7, design MG-D8): one run of
// the MT7 calls against a real MongoDB replica set through the `mongodb` driver and
// @staffops/otel-helper-mongo, exported through the helper. Under one root span
// `mongo.probe`, each call group runs in a step span `mongo.probe.step` (attribute
// `probe.step`) and each failpoint is set in a control span `mongo.probe.control`
// (attribute `probe.control`) by one `configureFailPoint` command on `admin` through
// the same instrumented client. Steps: seed, find, cursor, retry_find,
// failpoint_error, duplicate_insert, duplicate_bulk, transaction, abort,
// change_stream, cancelled_find (AbortSignal after 200 ms), timeout ($where +
// maxTimeMS, code 50), sensitive. It runs as a Kubernetes Job
// (testing/k8s/mongo/probe.sh); `verify.py mongo` checks what reached Tempo, Loki
// and Prometheus.
//
// Environment: MONGO_URI (no credentials; never printed), MONGO_DATABASE
// (otelmongo_probe), PROBE_LANG (collection items_<lang>), PROBE_IDLE_SECONDS (10),
// PROBE_MAX_AWAIT_MS (1000), OTEL_SERVICE_NAME (also the client's appName and every
// failpoint's appName) and the standard OTEL_* variables. Exit 0 when every step had
// its expected outcome and the telemetry flush succeeded, 1 otherwise.
'use strict';

const { setup, shutdown, getTracer } = require('@staffops/otel-helper');
const { mongoInstrumentation } = require('@staffops/otel-helper-mongo');

// Before mongodb is loaded (nodejs/HOW-TO.md, load order).
setup({ instrumentations: [mongoInstrumentation()] });

const net = require('node:net');

// Span names and attributes that verify.py mongo looks for (testing/k8s/mongoprobe.py).
const ROOT_SPAN = 'mongo.probe';
const STEP_SPAN = 'mongo.probe.step';
const STEP_KEY = 'probe.step';
const CONTROL_SPAN = 'mongo.probe.control';
const CONTROL_KEY = 'probe.control';
const SCOPE = 'mongo-probe';
const OK = 'ok';
const CANCELLED = 'cancelled';

function settings() {
  const uri = process.env.MONGO_URI || '';
  if (!uri.startsWith('mongodb://')) throw new Error('MONGO_URI must be a mongodb:// connection string');
  const lang = process.env.PROBE_LANG || 'node';
  if (!/^[a-z0-9]{1,16}$/.test(lang)) throw new Error('PROBE_LANG must be 1-16 characters of [a-z0-9]');
  const idle = process.env.PROBE_IDLE_SECONDS || '10';
  const awaitMs = process.env.PROBE_MAX_AWAIT_MS || '1000';
  if (!/^[0-9]{1,4}$/.test(idle) || !/^[0-9]{1,6}$/.test(awaitMs)) {
    throw new Error('PROBE_IDLE_SECONDS and PROBE_MAX_AWAIT_MS must be whole numbers');
  }
  return {
    uri,
    database: process.env.MONGO_DATABASE || 'otelmongo_probe',
    collection: `items_${lang}`,
    app: (process.env.OTEL_SERVICE_NAME || `mongo-probe-${lang}`).slice(0, 128),
    idleMs: Number(idle) * 1000,
    maxAwaitMs: Number(awaitMs),
  };
}

// The first host:port of a mongodb:// string (no credentials in the probe's URI).
function firstHost(uri) {
  const hosts = uri.slice('mongodb://'.length).split('/')[0].split('?')[0].split('@').pop();
  const first = hosts.split(',')[0];
  const colon = first.lastIndexOf(':');
  if (colon < 0) return { host: first, port: 27017 };
  return { host: first.slice(0, colon), port: Number(first.slice(colon + 1)) };
}

// Waits for the server without the driver, so no driver activity precedes the probe trace.
async function waitTcp(host, port, limitMs = 120_000) {
  const deadline = Date.now() + limitMs;
  for (;;) {
    const ok = await new Promise((resolve) => {
      const sock = net.connect({ host, port, timeout: 3000 });
      sock.once('connect', () => { sock.destroy(); resolve(true); });
      sock.once('timeout', () => { sock.destroy(); resolve(false); });
      sock.once('error', () => resolve(false));
    });
    if (ok) return;
    if (Date.now() > deadline) throw new Error(`tcp ${host}:${port} not reachable`);
    await new Promise((r) => setTimeout(r, 2000));
  }
}

// The server code of a driver error (a bulk error: its first write error), the cancellation, else the type name.
function outcome(err) {
  if (err?.name === 'AbortError') return CANCELLED;
  const writeErrors = err?.writeErrors;
  const first = Array.isArray(writeErrors) ? writeErrors[0] : writeErrors;
  if (typeof first?.code === 'number') return first.code;
  if (typeof err?.code === 'number') return err.code;
  return err?.constructor?.name || 'Error';
}

async function probe(cfg) {
  const { MongoClient } = require('mongodb');
  const tracer = getTracer(SCOPE);
  let failures = 0;
  const check = (name, got, want) => {
    const wants = Array.isArray(want) ? want : [want];
    if (!wants.includes(got)) {
      console.error(`mongoprobe: unexpected outcome step=${name} want=${wants.join('|')} got=${got}`);
      failures += 1;
    }
  };
  const run = async (fn) => {
    try {
      await fn();
      return OK;
    } catch (err) {
      return outcome(err);
    }
  };

  await tracer.startActiveSpan(ROOT_SPAN, async (root) => {
    const client = new MongoClient(cfg.uri, { appName: cfg.app });
    try {
      const db = client.db(cfg.database);
      const coll = db.collection(cfg.collection);
      const admin = client.db('admin');

      const step = (name, fn, want) => tracer.startActiveSpan(STEP_SPAN, { attributes: { [STEP_KEY]: name } },
        async (span) => {
          let got;
          try {
            got = await run(fn);
          } finally {
            span.end();
          }
          check(name, got, want);
        });
      const control = (name, mode, data) => tracer.startActiveSpan(CONTROL_SPAN, { attributes: { [CONTROL_KEY]: name } },
        async (span) => {
          const command = { configureFailPoint: 'failCommand', mode };
          if (data) command.data = { ...data, appName: cfg.app };
          let got;
          try {
            got = await run(() => admin.command(command));
          } finally {
            span.end();
          }
          check(`control ${name}`, got, OK);
        });
      const expectDocs = async (cursor, n) => {
        const docs = await cursor.toArray();
        if (docs.length !== n) throw new Error(`expected ${n} documents, got ${docs.length}`);
      };
      const findOne = async () => {
        if ((await coll.findOne({ _id: 1 })) === null) throw new Error('document 1 not found');
      };

      // connect() sends only handshakes and monitoring, no operation span.
      await client.connect();
      await control('reset', 'off');
      await step('seed', async () => {
        await coll.deleteMany({});
        await coll.insertMany([1, 2, 3, 4, 5].map((id) => ({ _id: id, n: 0 })));
      }, OK);
      await step('find', () => expectDocs(coll.find({}).sort({ _id: 1 }), 5), OK);
      await step('cursor', () => expectDocs(coll.find({}).sort({ _id: 1 }).batchSize(2), 5), OK);
      await control('retry_find', { times: 1 },
        { failCommands: ['find'], blockConnection: true, blockTimeMS: 200, errorCode: 6 });
      await step('retry_find', findOne, OK);
      await control('failpoint_error', { times: 1 }, { failCommands: ['find'], errorCode: 2 });
      await step('failpoint_error', findOne, 2);
      await step('duplicate_insert', () => coll.insertOne({ _id: 1 }), 11000);
      await step('duplicate_bulk', () => coll.bulkWrite([
        { insertOne: { document: { _id: 6 } } },
        { updateOne: { filter: { _id: 6 }, update: { $set: { n: 1 } } } },
        { insertOne: { document: { _id: 1 } } },
      ], { ordered: true }), 11000);
      await step('transaction', async () => {
        const session = client.startSession();
        try {
          session.startTransaction();
          await coll.insertOne({ _id: 100 }, { session });
          await coll.updateOne({ _id: 100 }, { $set: { n: 1 } }, { session });
          await session.commitTransaction();
        } finally {
          await session.endSession();
        }
      }, OK);
      await step('abort', async () => {
        const session = client.startSession();
        try {
          session.startTransaction();
          await coll.insertOne({ _id: 200 }, { session });
          await session.abortTransaction();
        } finally {
          await session.endSession();
        }
      }, OK);
      await step('change_stream', async () => {
        // watch() is lazy: the aggregate goes out with the first tryNext().
        const stream = coll.watch([], { maxAwaitTimeMS: cfg.maxAwaitMs });
        let events = 0;
        try {
          const deadline = Date.now() + cfg.idleMs;
          while (Date.now() < deadline) {
            if ((await stream.tryNext()) !== null) events += 1;
          }
        } finally {
          await stream.close();
        }
        if (events) console.error(`mongoprobe: change_stream: ${events} unexpected change event(s)`);
      }, OK);
      await control('cancelled_find', { times: 1 },
        { failCommands: ['find'], blockConnection: true, blockTimeMS: 2000 });
      await step('cancelled_find', async () => {
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), 200);
        try {
          await coll.findOne({ _id: 1 }, { signal: controller.signal });
        } finally {
          clearTimeout(timer);
        }
      }, CANCELLED);
      await step('timeout', () => coll.find({ $where: 'sleep(200) || false' }, { maxTimeMS: 300 }).toArray(), 50);
      await control('sensitive', { times: 1 }, { failCommands: ['createUser'], errorCode: 2 });
      await step('sensitive', () => db.command({ createUser: 'probe_user', pwd: 'probe-test-only', roles: [] }), 2);
    } finally {
      try {
        await client.close();
      } finally {
        root.end();
      }
    }
  });
  return failures;
}

async function main() {
  let failures = 0;
  try {
    const cfg = settings();
    const { host, port } = firstHost(cfg.uri);
    await waitTcp(host, port);
    failures += await probe(cfg);
  } catch (err) {
    // Type only: no URI, no driver text.
    console.error(`mongoprobe: probe failed: ${err?.constructor?.name || 'Error'}`);
    failures += 1;
  }
  try {
    await shutdown(15_000);
  } catch (err) {
    console.error(`mongoprobe: telemetry shutdown incomplete: ${err?.constructor?.name || 'Error'}`);
    failures += 1;
  }
  if (failures) {
    console.error(`mongoprobe: done with ${failures} failure(s)`);
    return 1;
  }
  console.error('mongoprobe: done');
  return 0;
}

// Exit explicitly once the flush is done: a handle left open must not keep the Job running.
main().then((code) => process.exit(code));
