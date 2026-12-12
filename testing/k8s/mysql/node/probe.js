// Node.js MySQL probe (specs/semconv-v1.45 SM11, design SV-D9): one run of
// five statements against a real MySQL through mysql2 (promise API), exported
// through the helper: CREATE TABLE (query), a parameterized INSERT and SELECT
// (execute: a server-side prepared statement), a duplicate-key INSERT (1062)
// and a parameterized statement with a syntax error (1064, its PREPARE fails).
// It runs as a Kubernetes Job (testing/k8s/mysql/probe.sh); `verify.py mysql`
// checks what reached Tempo, Loki and Prometheus.
//
// Environment: MYSQL_HOST, MYSQL_PORT, MYSQL_DATABASE, MYSQL_USER,
// MYSQL_PASSWORD_FILE (read once, never printed), and the standard OTEL_*
// variables. Exit 0 when every statement had the expected outcome and the
// telemetry flush succeeded, 1 otherwise.
'use strict';

const { setup, shutdown, getTracer } = require('@staffops/otel-helper');
const { sqlInstrumentation } = require('@staffops/otel-helper-sql');

// Before mysql2 is loaded (nodejs/HOW-TO.md, load order).
setup({ instrumentations: [sqlInstrumentation({ pg: false, mysql2: true })] });

const crypto = require('node:crypto');
const fs = require('node:fs');
const net = require('node:net');

// Span names and attribute that verify.py mysql looks for (testing/k8s/mysqlprobe.py).
const ROOT_SPAN = 'mysql.probe';
const STEP_SPAN = 'mysql.probe.step';
const STEP_KEY = 'probe.step';
const SCOPE = 'mysql-probe';
const TABLE = 'probe_node';

function settings() {
  const file = process.env.MYSQL_PASSWORD_FILE;
  if (!file) throw new Error('MYSQL_PASSWORD_FILE is not set');
  const port = process.env.MYSQL_PORT || '3307';
  if (!/^[0-9]{1,5}$/.test(port)) throw new Error('MYSQL_PORT must be a number');
  return {
    host: process.env.MYSQL_HOST || 'probe-mysql',
    port: Number(port),
    user: process.env.MYSQL_USER || 'probe',
    password: fs.readFileSync(file, 'utf8').replace(/[\r\n]+$/, ''),
    database: process.env.MYSQL_DATABASE || 'probe',
  };
}

// Waits for the server without the driver, so no connection span precedes the probe trace.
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

// A positive 62-bit key, new for every run (a rerun inserts a fresh row; the duplicate still hits 1062).
function randomId() {
  return (crypto.randomBytes(8).readBigUInt64BE() >> 2n).toString();
}

async function probe(cfg) {
  const mysql = require('mysql2/promise');
  const tracer = getTracer(SCOPE);
  const id = randomId();
  const insert = `INSERT INTO ${TABLE} (id, label) VALUES (?, ?)`;
  let failures = 0;
  await tracer.startActiveSpan(ROOT_SPAN, async (root) => {
    try {
      const conn = await mysql.createConnection(cfg);
      try {
        const step = (name, fn, want) => tracer.startActiveSpan(STEP_SPAN, { attributes: { [STEP_KEY]: name } },
          async (span) => {
            let got = null;
            try {
              await fn();
            } catch (err) {
              got = typeof err?.errno === 'number' ? err.errno : (err?.constructor?.name || 'Error');
            } finally {
              span.end();
            }
            if (got !== want) {
              console.error(`mysqlprobe: unexpected outcome step=${name} want=${want} got=${got}`);
              failures += 1;
            }
          });
        await step('create', () => conn.query(
          `CREATE TABLE IF NOT EXISTS ${TABLE} (id BIGINT PRIMARY KEY, label VARCHAR(64) NOT NULL)`), null);
        await step('insert', () => conn.execute(insert, [id, 'probe']), null);
        await step('select', async () => {
          const [rows] = await conn.execute(`SELECT label FROM ${TABLE} WHERE id = ?`, [id]);
          if (rows.length !== 1 || rows[0].label !== 'probe') throw new Error('select returned an unexpected row set');
        }, null);
        await step('duplicate', () => conn.execute(insert, [id, 'probe']), 1062);
        await step('syntax', () => conn.execute(`SELECT label FROM ${TABLE} WHERE id = ? GROUP BY BY`, [id]), 1064);
      } finally {
        await conn.end();
      }
    } finally {
      root.end();
    }
  });
  return failures;
}

async function main() {
  let failures = 0;
  try {
    const cfg = settings();
    await waitTcp(cfg.host, cfg.port);
    failures += await probe(cfg);
  } catch (err) {
    // Type only: no DSN, no driver text.
    console.error(`mysqlprobe: probe failed: ${err?.constructor?.name || 'Error'}`);
    failures += 1;
  }
  try {
    await shutdown(15_000);
  } catch (err) {
    console.error(`mysqlprobe: telemetry shutdown incomplete: ${err?.constructor?.name || 'Error'}`);
    failures += 1;
  }
  if (failures) {
    console.error(`mysqlprobe: done with ${failures} failure(s)`);
    return 1;
  }
  console.error('mysqlprobe: done');
  return 0;
}

// Exit explicitly once the flush is done: a handle left open must not keep the Job running.
main().then((code) => process.exit(code));
