'use strict';
// Parity fixture runner for Node.js (design D-JS12; ADR-008; format and
// semantics: parity/README.md). Port of python/tests/test_parity.py; the
// schema, matcher and well-formedness rules mirror it and
// go/parity_match_test.go.
//
// Each case in parity/cases.json is one test. Status `pass` must pass;
// `xfail:<task>` must fail on a behavior mismatch (strict: an unexpected pass
// fails, so the task that fixes the behavior flips the status);
// `skip:<reason>` is skipped. Fixture or adapter errors (unknown kind, expect
// key outside the snapshot schema, unmapped code key, a helper API still
// pending, driver crash) fail whatever the status.
//
// Every case runs in its own process (driver.cjs): OTel globals are set-once.
// Non-export cases run concurrently (at most min(8, 2 x CPUs) children), then
// export cases one at a time (they share the fake receiver's request log).
//
//   node --test "test/parity/*.test.cjs"            # from nodejs/ (npm run test:parity)
//   node --test --test-name-pattern='export.grpc_plaintext' "test/parity/*.test.cjs"
//
// The quoted glob matters: `node --test test/parity/` fails on Node 22/24.
//
// Environment: FAKEOTLP_* (testing/README.md), PARITY_REQUIRE_FAKEOTLP (a
// receiver-dependent case fails instead of skipping), PARITY_MONGO_URI and
// PARITY_REQUIRE_MONGO (mongo_command cases, design MG-D8: without the URI they
// skip, or fail when required), PARITY_KAFKA_BOOTSTRAP / PARITY_REQUIRE_KAFKA and
// PARITY_RABBITMQ_URI / PARITY_REQUIRE_RABBITMQ (kafka_message / amqp_message cases,
// design MQ-D21, the same rule), PARITY_RELEASE (release
// gate: no `xfail:…` and only recorded-difference skips left for nodejs), PARITY_CASES (fixture path).

const test = require('node:test');
const { describe } = require('node:test');
const assert = require('node:assert/strict');
const { spawnSync } = require('node:child_process');
const fs = require('node:fs');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const tls = require('node:tls');
const {
  CASES_PATH, PERMANENT_SKIPS, SCHEMA, BROKER_GATES, NeedsReceiver,
  loadCases, parseFixture, nodeStatus, pendingAtRelease, validateCase, receiver, expand, destIps, childEnv, runCase, matchExpect, verdict,
} = require('./harness.cjs');

// ── tests ───────────────────────────────────────────────────────────────

const CASES = loadCases();

const CASE_TIMEOUT_MS = 150_000; // above the 120 s child timeout, so the harness reports first
const NON_EXPORT_CONCURRENCY = Math.min(8, os.availableParallelism() * 2);
const TASKS_PATH = process.env.PARITY_TASKS
  || path.resolve(path.dirname(CASES_PATH), '..', 'specs', 'nodejs-otel-helper', 'tasks.md');

async function runParityCase(t, c) {
  // A malformed case fails before a child is spawned for it.
  const errs = validateCase(c);
  assert.deepEqual(errs, [], `fixture error (fails regardless of status): ${errs.join('; ')}`);
  const snap = await runCase(c);
  const v = verdict(c, snap);
  if (v.skip) {
    t.skip(v.skip);
    return;
  }
  if (v.xfail) t.diagnostic(`expected failure (${nodeStatus(c)}): ${v.xfail}`);
  assert.ok(v.ok, v.reason);
}

function caseTest(c) {
  const status = nodeStatus(c);
  const options = status.startsWith('skip:') ? { skip: status } : { timeout: CASE_TIMEOUT_MS };
  test(c.id, options, (t) => runParityCase(t, c));
}

// mongo_command cases share the server's single failCommand failpoint (MG-D8), so they run one at a time too.
// The messaging cases share the broker's fixed topics and queues (MQ-D21, MX4): one at a time as well.
const SERIAL_KINDS = new Set(['export', 'mongo_command', 'kafka_message', 'amqp_message']);

describe('parity: non-export cases (concurrent)', { concurrency: NON_EXPORT_CONCURRENCY }, () => {
  for (const c of CASES.filter((x) => !SERIAL_KINDS.has(x.kind))) caseTest(c);
});

describe('parity: export cases (serial, shared receiver log)', { concurrency: 1 }, () => {
  for (const c of CASES.filter((x) => x.kind === 'export')) caseTest(c);
});

describe('parity: mongo_command cases (serial, shared failpoint)', { concurrency: 1 }, () => {
  for (const c of CASES.filter((x) => x.kind === 'mongo_command')) caseTest(c);
});

describe('parity: kafka_message and amqp_message cases (serial, shared broker)', { concurrency: 1 }, () => {
  for (const c of CASES.filter((x) => x.kind === 'kafka_message' || x.kind === 'amqp_message')) caseTest(c);
});

describe('parity fixture', () => {
  test('is well formed (ids unique, every case valid)', () => {
    const ids = CASES.map((c) => c.id);
    assert.equal(new Set(ids).size, ids.length, 'duplicate case ids');
    const problems = Object.fromEntries(CASES.map((c) => [c.id, validateCase(c)]).filter(([, e]) => e.length));
    assert.deepEqual(problems, {});
  });

  test('every nodejs skip names its task (skip:B<n>-<reason>) or a recorded difference', () => {
    const bad = CASES.map((c) => [c.id, nodeStatus(c)])
      .filter(([, s]) => s.startsWith('skip:') && !/^skip:B\d+[a-z]?-[A-Za-z0-9._-]+$/.test(s) && !PERMANENT_SKIPS.has(s));
    assert.deepEqual(bad, []);
  });

  test('every skip:B<n> names a task that exists in specs/nodejs-otel-helper/tasks.md', () => {
    // Task ids are the first token of each table row ("| B4a Endpoints… |").
    const ids = new Set([...fs.readFileSync(TASKS_PATH, 'utf8').matchAll(/^\| (B\d+[a-z]?) /gm)].map((m) => m[1]));
    assert.ok(ids.size > 0, `no task ids found in ${TASKS_PATH}`);
    const unknown = CASES.map((c) => [c.id, nodeStatus(c), /^skip:(B\d+[a-z]?)-/.exec(nodeStatus(c))?.[1]])
      .filter(([, , task]) => task !== undefined && !ids.has(task));
    assert.deepEqual(unknown, []);
  });

  test('every code key in the fixture maps to a setup() option', () => {
    const { mapOptions } = require('./driver.cjs');
    for (const c of CASES) assert.doesNotThrow(() => mapOptions(c.code), c.id);
  });

  test('release gate: no nodejs case still xfail or skipped pending a task', { skip: process.env.PARITY_RELEASE ? false : 'set PARITY_RELEASE=1 for the release gate' }, () => {
    assert.deepEqual(pendingAtRelease(CASES), []); // SM1
  });
});

describe('parity harness (matcher and schema are test infrastructure)', () => {
  const base = { id: 'x', env: {}, code: {}, status: { go: 'pass', python: 'pass', dotnet: 'xfail:phase-c', nodejs: 'skip:B3-resolver' } };

  test('release gate statuses: every xfail and every skip that is not a recorded difference (SM1)', () => {
    const statuses = {
      'xfail:A51': true, 'xfail:SM5': true, 'xfail:MT6': true, 'xfail:MX5': true, 'xfail:SFT6': true, 'xfail:phase-b': true,
      'skip:B4a-resolver': true, 'skip:SM5': true, 'skip:MT6-driver': true, 'skip:MX5-broker': true, 'skip:SFT6-no-api': true, 'skip:phase-b': true,
      'skip:no-rpc-status-yet': true, 'skip:pending-SM5': true,
      pass: false, 'skip:no-upstream-rpc-metrics': false, 'skip:no-upstream-node-bin-padding': false,
      'skip:case-sensitive-languages': false, 'skip:python-only-variable': false,
      'skip:mongo-helper-span-scope': false, 'skip:no-upstream-node-exemplars': false, 'skip:kafkajs-acks0-no-partition': false, 'skip:dotnet-mongo-no-getmore-link': true,
    };
    for (const [status, pending] of Object.entries(statuses)) {
      assert.deepEqual(pendingAtRelease([{ id: 'x', status: { go: 'pass', nodejs: status } }]), pending ? [`x: ${status}`] : [], status);
      assert.deepEqual(pendingAtRelease([{ id: 'x', status: { go: status, nodejs: 'pass' } }]), [], status);
    }
  });

  test('span attribute keys map attribute names to values or matchers (SM1)', () => {
    const attrs = { 'rpc.status_code': 'OK', 'rpc.system': { absent: true } };
    for (const [kind, key, value, valid] of [
      ['grpc_server', 'server_span_attrs', attrs, true],
      ['grpc_server', 'client_span_attrs', attrs, true],
      ['http_server', 'server_span_attrs', attrs, true],
      ['http_server', 'resource_schema_url', 'https://example.com/1', true],
      ['http_server', 'client_span_attrs', attrs, false],
      ['grpc_server', 'resource_schema_url', 'https://example.com/1', false],
      ['resolve', 'server_span_attrs', attrs, false],
      ['grpc_server', 'server_span_attrs', 'OK', false],
      ['grpc_server', 'server_span_attrs', null, false],
      ['grpc_server', 'server_span_attrs', {}, false],
      ['http_server', 'server_span_attrs', { not_contains: 'x' }, false],
    ]) {
      const errs = validateCase({ ...base, kind, expect: { [key]: value } });
      assert.equal(errs.length === 0, valid, `${kind} ${key} ${JSON.stringify(value)}: ${errs.join('; ')}`);
    }
  });

  test('mongo_command schema (MT3, design MG-D8): malformed values are fixture errors, never an xfail', () => {
    const mg = { ...base, kind: 'mongo_command', status: { go: 'pass', python: 'pass', dotnet: 'pass', nodejs: 'pass' } };
    const goodInput = { scenario: 'find_one', retry_reads: false, metric_target: true, parent: 'none', client_timeout_ms: 300, failpoint: { mode: { times: 1 }, data: { failCommands: ['find'], errorCode: 6 } } };
    const goodExpect = {
      span_names: ['find items'], app_span_attribute_keys: [], record_count: 1,
      spans: { 0: {
        name: 'find items', kind: 'CLIENT', scope: { prefix: 'StaffOps.' }, status: 'ERROR', status_description: '', server_address: 'configured',
        status_code_consistent: true, attributes: { 'error.type': { absent: true } }, event_names: ['otelhelper.db.attempt_failed'],
        events: { 0: { name: 'otelhelper.db.attempt_failed', attributes: { 'error.type': '6' } } }, links: ['span:0', 'app'], parent: 'app', duration_s: { gte: 0.2 },
      } },
      records: { 0: { scope: 's', severity: 'ERROR', body: '', context: 'none', attributes: { 'exception.message': '' } } },
      metric: { scope: 's', unit: 's', count: 1, series: { 0: { count: 1, exemplar: 'span:0', server_address: 'absent', attributes: { 'db.namespace': { absent: true } } } } },
    };
    assert.deepEqual(validateCase({ ...mg, input: goodInput, expect: goodExpect }), []);
    assert.deepEqual(validateCase({ ...mg, input: { scenario: 'find', failpoint: { mode: 'alwaysOn', data: { failCommands: ['find'] } } }, expect: {} }), []);
    assert.deepEqual(validateCase({ ...mg, input: { scenario: 'operation_name_table' }, expect: { operation_names: { find: 'find' } } }), []);
    assert.deepEqual(validateCase({ ...mg, expect: {}, input: { scenario: 'find', failpoint: { mode: { times: 2 }, data: {
      failCommands: ['find'], closeConnection: false, errorCode: 0, blockConnection: true, blockTimeMS: 0, errorLabels: ['RetryableWriteError'],
      writeConcernError: { code: 91 }, errorExtraInfo: {}, failInternalCommands: false } } } }), []);
    for (const [input, expect] of [
      [{}, {}],
      [{ scenario: 'fnd' }, {}],
      [{ scenario: 1 }, {}],
      [{ scenario: 'find', failpoint: { mode: { times: 0 }, data: { failCommands: ['find'] } } }, {}],
      [{ scenario: 'find', failpoint: { mode: { times: 1 }, data: { failCommands: [] } } }, {}],
      [{ scenario: 'find', failpoint: { mode: 'off', data: { failCommands: ['find'] } } }, {}],
      [{ scenario: 'find', failpoint: { mode: { times: 1 } } }, {}],
      [{ scenario: 'find', failpoint: { mode: { times: 1 }, data: { failCommands: ['find'], appName: 'a' } } }, {}],
      [{ scenario: 'find', failpoint: { mode: { times: 1 }, data: { failCommands: ['find'], errorCod: 2 } } }, {}],
      [{ scenario: 'find', failpoint: { mode: { times: 1 }, data: { failCommands: ['find'], errorCode: -1 } } }, {}],
      [{ scenario: 'find', failpoint: { mode: { times: 1 }, data: { failCommands: ['find'], closeConnection: 1 } } }, {}],
      [{ scenario: 'find', client_timeout_ms: 0 }, {}],
      [{ scenario: 'find', client_timeout_ms: 1.5 }, {}],
      [{ scenario: 'find', retry_reads: 'false' }, {}],
      [{ scenario: 'find', parent: 'local' }, {}],
      [{ scenario: 'find', scope: 'x' }, {}],
      [{ scenario: 'find' }, { span_names: 'find items' }],
      [{ scenario: 'find' }, { app_span_attribute_keys: ['b', 'a'] }],
      [{ scenario: 'find' }, { record_count: -1 }],
      [{ scenario: 'find' }, { record_count: true }],
      [{ scenario: 'find' }, { operation_names: { find: 'find' } }],
      [{ scenario: 'operation_name_table' }, { operation_names: { find: 1 } }],
      [{ scenario: 'find' }, { spans: [{ name: 'x' }] }],
      [{ scenario: 'find' }, { spans: {} }],
      [{ scenario: 'find' }, { spans: { first: { name: 'x' } } }],
      [{ scenario: 'find' }, { spans: { '01': { name: 'x' } } }],
      [{ scenario: 'find' }, { spans: { 0: { nmae: 'x' } } }],
      [{ scenario: 'find' }, { spans: { 0: { status: 'Error' } } }],
      [{ scenario: 'find' }, { spans: { 0: { kind: 'client' } } }],
      [{ scenario: 'find' }, { spans: { 0: { server_address: 'configured_address' } } }],
      [{ scenario: 'find' }, { spans: { 0: { parent: 'span:x' } } }],
      [{ scenario: 'find' }, { spans: { 0: { parent: 'none' } } }],
      [{ scenario: 'find' }, { spans: { 0: { links: 'span:0' } } }],
      [{ scenario: 'find' }, { spans: { 0: { links: ['root'] } } }],
      [{ scenario: 'find' }, { spans: { 0: { attributes: {} } } }],
      [{ scenario: 'find' }, { spans: { 0: { attributes: { absent: true } } } }],
      [{ scenario: 'find' }, { spans: { 0: { name: { value: 'x' } } } }],
      [{ scenario: 'find' }, { spans: { 0: { status_code_consistent: 'true' } } }],
      [{ scenario: 'find' }, { spans: { 0: { event_names: [1] } } }],
      [{ scenario: 'find' }, { spans: { 0: { events: { 0: { time: 1 } } } } }],
      [{ scenario: 'find' }, { records: { 0: { context: 'parent' } } }],
      [{ scenario: 'find' }, { records: { 0: { trace_id: 'x' } } }],
      [{ scenario: 'find' }, { metric: { points: 1 } }],
      [{ scenario: 'find' }, { metric: { absent: true } }],
      [{ scenario: 'find' }, { metric: { series: { 0: { exemplar: 'root' } } } }],
      [{ scenario: 'find' }, { metric: { series: { 0: { attributes: [] } } } }],
      [{ scenario: 'find' }, { sampled: true }],
    ]) {
      assert.notDeepEqual(validateCase({ ...mg, input, expect }), [], JSON.stringify({ input, expect }));
    }
    // The gate: without PARITY_MONGO_URI the case is not spawned; it skips, or fails under PARITY_REQUIRE_MONGO.
    assert.deepEqual(verdict({ ...mg, input: { scenario: 'find' }, expect: {} }, { _needs_mongo: 'PARITY_MONGO_URI' }, { requireMongo: false }).ok, true);
    assert.deepEqual(verdict({ ...mg, input: { scenario: 'find' }, expect: {} }, { _needs_mongo: 'PARITY_MONGO_URI' }, { requireMongo: true }).ok, false);
  });

  test('scope_filter schema (SF9, design SF-D8): malformed values are fixture errors, never an xfail', () => {
    const sf = { ...base, kind: 'scope_filter' };
    const goodInput = { scope: 'a/b.c', obtain: 'before_setup', parent: 'remote', explicit_context: true, subscribe: false, library_meter: true };
    const goodExpect = { span_names: ['parity-child', 'parity-parent'], child_parent: 'not_recorded', injected_parent: 'root', metric_names: ['parity.lib.calls'] };
    assert.deepEqual(validateCase({ ...sf, input: goodInput, expect: goodExpect }), []);
    assert.deepEqual(validateCase({ ...sf, code: { disabled_tracers: ['', 'x'] }, expect: { span_names: [] } }), []);
    for (const [code, input, expect] of [
      [{ disabled_tracers: 'parity.lib' }, {}, {}],
      [{ disabled_tracers: [1] }, {}, {}],
      [{}, { scope: '' }, {}],
      [{}, { scope: 1 }, {}],
      [{}, { obtain: 'later' }, {}],
      [{}, { parent: 'Local' }, {}],
      [{}, { subscribe: 'true' }, {}],
      [{}, { scenario: 'root' }, {}],
      [{}, {}, { span_names: ['parity-parent', 'parity-child'] }],
      [{}, {}, { span_names: ['parity-child', 'parity-child'] }],
      [{}, {}, { span_names: ['parity-libary'] }],
      [{}, {}, { span_names: { absent: true } }],
      [{}, {}, { child_parent: 'lib' }],
      [{}, {}, { injected_parent: 'not_recorded' }],
      [{}, {}, { metric_names: ['parity.lib.calls'] }],
      [{}, { library_meter: true }, { metric_names: ['b', 'a'] }],
      [{}, { library_meter: true }, { metric_names: [] }],
      [{}, {}, { sampled: true }],
    ]) {
      assert.notDeepEqual(validateCase({ ...sf, code, input, expect }), [], JSON.stringify({ code, input, expect }));
    }
    // The code key is checked in every kind, and the driver refuses a malformed value as an adapter error.
    assert.notDeepEqual(validateCase({ ...base, kind: 'resolve', code: { disabled_tracers: {} }, expect: {} }), []);
    const { mapOptions } = require('./driver.cjs');
    assert.throws(() => mapOptions({ disabled_tracers: 'parity.lib' }), /unsupported code key\(s\) disabled_tracers/);
    assert.deepEqual(mapOptions({ disabled_tracers: [] }), { disabledTracers: [] });
  });

  test('driver: an undefined attribute stays in the snapshot as null (the OTLP exporter sends its key)', () => {
    const { spanAttrs } = require('./driver.cjs');
    const exporter = { getFinishedSpans: () => [{ kind: 1, attributes: { a: undefined, b: 5, c: 'x' } }] };
    const snap = {};
    spanAttrs(snap, 'server_span_attrs', exporter, 1);
    spanAttrs(snap, 'client_span_attrs', exporter, 2);
    const read = JSON.parse(JSON.stringify(snap)); // as the runner reads it
    assert.deepEqual(read, { server_span_attrs: { a: null, b: 5, c: 'x' } });
    assert.ok(matchExpect({ server_span_attrs: { a: { absent: true } } }, read).length);
  });

  test('operators', () => {
    const snap = { a: 'unknown_service:node', n: 3, log: 'x OTEL_FOO y', diagnostics: 'OTEL_FOO\nOTEL_FOO' };
    assert.deepEqual(matchExpect({ a: { prefix: 'unknown_service' }, n: 3, warning: 'OTEL_FOO' }, snap), []);
    assert.deepEqual(matchExpect({ b: { absent: true } }, snap), []);
    assert.ok(matchExpect({ a: { absent: false } }, {}).length);
    assert.deepEqual(matchExpect({ a: { all: [{ regex: 'node$' }, { not_contains: 'go' }] } }, snap), []);
    assert.deepEqual(matchExpect({ warning_count: { OTEL_FOO: 2 } }, snap), []);
    assert.ok(matchExpect({ warning_count: { OTEL_FOO: 1 } }, snap).length);
    assert.ok(matchExpect({ a: { not_contains: 'node' } }, snap).length);
    assert.ok(matchExpect({ a: { regex: '(' } }, snap).length); // bad regex → mismatch, not a crash
    assert.ok(matchExpect({ n: 4 }, snap).length);
    assert.ok(matchExpect({ warning: ['OTEL_FOO', 'OTEL_BAR'] }, snap).length);
    assert.deepEqual(matchExpect({ r: { 'service.name': 'x' } }, { r: { 'service.name': 'x', other: 'y' } }), []);
    assert.ok(matchExpect({ r: { 'service.name': 'x' } }, { r: 'flat' }).length);
    assert.deepEqual(matchExpect({ l: ['a', 'b'] }, { l: ['a', 'b'] }), []);
    assert.ok(matchExpect({ l: ['a', 'b'] }, { l: ['b', 'a'] }).length);
    assert.ok(matchExpect({ s: true }, { s: 1 }).length);
    assert.deepEqual(matchExpect({ t: { lte: 500, gte: 1 } }, { t: 499 }), []);
    assert.ok(matchExpect({ t: { lte: 500 } }, { t: 9999 }).length);
    assert.ok(matchExpect({ t: { gte: 1 } }, { t: '5' }).length);
    // Text matchers apply to strings only (no JSON/str() form of other values).
    assert.ok(matchExpect({ o: { regex: 'k' } }, { o: { k: 1 } }).length);
    assert.ok(matchExpect({ n: { prefix: '3' } }, { n: 3 }).length);
    assert.ok(matchExpect({ n: { not_contains: 'x' } }, { n: 3 }).length);
    assert.deepEqual(matchExpect({ n: { not_contains: 'x' } }, {}), []);
    // Regexes compile in Unicode mode; inline flags are not part of the dialect.
    assert.ok(matchExpect({ a: { regex: '(?i)UNKNOWN' } }, snap).length);
    assert.deepEqual(matchExpect({ a: { regex: '^\\p{L}+_' } }, snap), []);
  });

  test('an unexpected error fails unless expected', () => {
    assert.deepEqual(matchExpect({}, { error: 'boom' }), ['unexpected error: boom']);
    assert.deepEqual(matchExpect({ error: 'boo' }, { error: 'boom' }), []);
    assert.ok(matchExpect({ error: 'zzz' }, { error: 'boom' }).length);
    assert.ok(matchExpect({ error: { absent: true } }, { error: 'boom' }).length);
  });

  test('received', () => {
    const snap = { received: { traces: [{ port: 4318, path: '/v1/traces' }], metrics: [] } };
    assert.deepEqual(matchExpect({ received: { traces: { port: 4318 }, metrics: { absent: true } } }, snap), []);
    assert.ok(matchExpect({ received: { metrics: {} } }, snap).length);
    assert.ok(matchExpect({ received: { traces: { port: 443 } } }, snap).length);
    assert.ok(matchExpect({ received: { traces: { absent: true } } }, snap).length);
    assert.ok(matchExpect({ received: { logs: {} } }, {}).length);
  });

  test('response_status is an integer literal from 200 to 599 (D16, 2026-11-18)', () => {
    const literals = { 200: true, 404: true, 500: true, 599: true, 199: false, 600: false, '500.0': false, '5e2': false, '"500"': false, true: false };
    for (const [literal, valid] of Object.entries(literals)) {
      const c = parseFixture(`{"cases": [{"id": "x", "kind": "http_server", "env": {}, "code": {}, "expect": {}, "status": {"go": "pass", "python": "pass", "dotnet": "pass", "nodejs": "pass"}, "input": {"requests": ["/"], "response_status": ${literal}}}]}`).cases[0];
      assert.equal(validateCase(c).length === 0, valid, literal);
    }
  });

  test('mongo_command integers are integer literals as written (MG-D8, MT3 review fix 2026-12-10)', () => {
    const mongo = (input) => parseFixture(`{"cases": [{"id": "x", "kind": "mongo_command", "env": {}, "code": {}, "expect": {}, "status": {"go": "pass", "python": "pass", "dotnet": "pass", "nodejs": "pass"}, "input": ${input}}]}`).cases[0];
    assert.deepEqual(validateCase(mongo('{"scenario": "find", "client_timeout_ms": 300, "failpoint": {"mode": {"times": 1}, "data": {"failCommands": ["find"], "errorCode": 2, "blockTimeMS": 10}}}')), []);
    for (const input of [
      '{"scenario": "find", "failpoint": {"mode": {"times": 1.0}, "data": {"failCommands": ["find"]}}}',
      '{"scenario": "find", "client_timeout_ms": 3e2}',
      '{"scenario": "find", "failpoint": {"mode": {"times": 1}, "data": {"failCommands": ["find"], "errorCode": 2.0}}}',
    ]) {
      assert.notDeepEqual(validateCase(mongo(input)), [], input);
    }
  });

  test('messaging schema (MX4, design MQ-D21): malformed values are fixture errors, never an xfail', () => {
    // The same rows as the Go, Python and .NET schema tests; parsed as fixture text, so integer literals are
    // checked as written (extra_links 1.0).
    const mq = (kind, input, expect) => parseFixture(`{"cases": [{"id": "x", "kind": "${kind}", "env": {}, "code": {}, "status": {"go": "pass", "python": "pass", "dotnet": "pass", "nodejs": "pass"}, "input": ${input}, "expect": ${expect}}]}`).cases[0];
    const k = 'kafka_message';
    const a = 'amqp_message';
    const good = [
      [k, `{"scenario": "handler_failure", "parent": "none", "process_parent": "consumer", "link_only": true,
            "extra_links": 0, "template": "t", "error_type": "e", "handler_error": "cancelled",
            "preset_traceparent": false, "sentinels": true, "message_key": "k", "key_option": true}`,
      `{"span_names": ["send t"], "record_count": 0,
        "message_headers": ["baggage", "traceparent", "traceparent"], "handler_baggage": {"absent": true},
        "dump": {"not_contains": "secret"},
        "spans": {"0": {"name": "send t", "kind": "PRODUCER", "scope": "s", "schema_url": "u", "status": "ERROR",
          "status_description": "", "server_address": "configured", "attributes": {"error.type": "x"},
          "event_names": [], "links": ["span:0", "extra:1", "consumer", "stored"], "parent": "stored"}},
        "records": {"0": {"severity": "ERROR", "body": "b", "context": "span:1", "attributes": {"error.type": "x"}}},
        "metrics": {"messaging.process.duration": {"scope": "s", "schema_url": "u", "unit": "s", "count": 1,
          "series": {"0": {"count": 1, "value": {"gte": 0}, "exemplar": "none", "server_address": "absent",
            "attributes": {"error.type": "x"}}}}}}`],
      [a, '{"scenario": "nack", "settlement": "reject", "requeue": true, "queue": "temporary", "exchange": "default"}',
        '{"metrics": {"otelhelper.rabbitmq.queue.messages": {"series": {"0": {"value": 3}}}}}'],
      [a, '{"scenario": "queue_depth", "missing_queue": false}', '{}'],
      [k, '{"scenario": "outbox_relay", "stored_context": "missing_traceparent"}', '{}'],
      [k, '{"scenario": "send_fire_and_forget", "oversize": true}', '{}'],
      [k, '{"scenario": "send_then_process", "duplicate_traceparent": true}', '{}'],
      [k, '{"scenario": "send_fire_and_forget", "no_ack": true}', '{}'],
      [k, '{"scenario": "send_then_process", "tombstone": true}', '{}'],
      [a, '{"scenario": "closed_channel"}', '{}'],
      [a, '{"scenario": "returned_message"}', '{}'],
    ];
    for (const [kind, input, expect] of good) assert.deepEqual(validateCase(mq(kind, input, expect)), [], input + expect);
    const stp = '{"scenario": "send_then_process"}';
    const bad = [
      [k, '{}', '{}'],
      [k, '{"scenario": "nack"}', '{}'],
      [a, '{"scenario": "send_fire_and_forget"}', '{}'],
      [k, '{"scenario": "send_then_process", "queue": "named"}', '{}'],
      [a, '{"scenario": "send_then_process", "key_option": true}', '{}'],
      [k, '{"scenario": "send_then_process", "parent": "local"}', '{}'],
      [k, '{"scenario": "send_then_process", "link_only": "true"}', '{}'],
      [k, '{"scenario": "send_then_process", "extra_links": -1}', '{}'],
      [k, '{"scenario": "send_then_process", "extra_links": 1.0}', '{}'],
      [k, '{"scenario": "send_then_process", "template": ""}', '{}'],
      [k, '{"scenario": "send_then_process", "error_type": "e"}', '{}'],
      [k, '{"scenario": "handler_failure", "handler_error": "timeout"}', '{}'],
      [k, '{"scenario": "send_then_process", "stored_context": "valid"}', '{}'],
      [a, '{"scenario": "handler_failure", "requeue": true}', '{}'],
      [a, '{"scenario": "send_then_process", "settlement": "nack"}', '{}'],
      [k, stp, '{"metric": {"count": 1}}'],
      [k, stp, '{"spans": {"0": {"links": ["extra:x"]}}}'],
      [k, stp, '{"spans": {"0": {"parent": "extra:0"}}}'],
      [k, stp, '{"spans": {"0": {"duration_s": 1}}}'],
      [k, stp, '{"records": {"0": {"scope": "s"}}}'],
      [k, stp, '{"records": {"0": {"context": "stored"}}}'],
      [k, stp, '{"metrics": {}}'],
      [k, stp, '{"metrics": {"otelhelper.rabbitmq.queue.messages": {"count": 1}}}'],
      [k, stp, '{"metrics": {"messaging.process.duration": {"points": 1}}}'],
      [k, stp, '{"metrics": {"messaging.process.duration": {"series": {"0": {"exemplar": "root"}}}}}'],
      [k, stp, '{"message_headers": ["traceparent", "baggage"]}'],
      [k, stp, '{"message_headers": "traceparent"}'],
      [k, stp, '{"handler_baggage": {"value": "1"}}'],
      [k, stp, '{"dump": "x"}'],
      [k, stp, '{"dump": {"text": "x"}}'],
      [k, stp, '{"record_count": -1}'],
      [k, stp, '{"span_names": "send"}'],
      [k, '{"scenario": "closed_channel"}', '{}'],
      [k, '{"scenario": "returned_message"}', '{}'],
      [a, '{"scenario": "send_then_process", "tombstone": true}', '{}'],
      [k, '{"scenario": "send_then_process", "no_ack": true}', '{}'],
      [k, '{"scenario": "handler_failure", "tombstone": true}', '{}'],
      [k, '{"scenario": "send_fire_and_forget", "no_ack": "yes"}', '{}'],
    ];
    for (const [kind, input, expect] of bad) assert.notDeepEqual(validateCase(mq(kind, input, expect)), [], kind + input + expect);
  });

  test('messaging gate (MX4, design MQ-D21): no broker address, no child; with PARITY_REQUIRE_* that is a failure', async () => {
    const status = { go: 'pass', python: 'pass', dotnet: 'pass', nodejs: 'xfail:MX9' };
    const kafka = { id: 'kafka.x', kind: 'kafka_message', env: {}, code: {}, input: { scenario: 'send_then_process' }, expect: { span_names: [] }, status };
    const amqp = { ...kafka, id: 'amqp.x', kind: 'amqp_message', status: { ...status, nodejs: 'xfail:MX10' } };
    const env = { PATH: process.env.PATH ?? '' };
    for (const [c, gate] of [[kafka, BROKER_GATES.kafka_message], [amqp, BROKER_GATES.amqp_message]]) {
      const missing = await runCase(c, { env });
      assert.deepEqual(missing, { _needs_broker: c.kind });
      assert.equal(verdict(c, missing, { env: {} }).ok, true);
      assert.match(String(verdict(c, missing, { env: {} }).skip), new RegExp(gate.address));
      assert.equal(verdict(c, missing, { env: { [gate.require]: '1' } }).ok, false);
      // Both kinds have their runner since MX9 / MX10 (2026-12-12): with an address a case talks to the broker,
      // so the placeholders' setup errors are gone.
    }
  });

  test('schema rejects fixture typos', () => {
    assert.ok(validateCase({ ...base, kind: 'bogus', expect: {} }).length);
    assert.ok(validateCase({ ...base, kind: 'toString', expect: {} }).length);
    assert.ok(validateCase({ ...base, kind: 'resolve', expect: { resorce: {} } }).length);
    assert.ok(validateCase({ ...base, kind: 'export', expect: { received: { trace: {} } } }).length);
    assert.ok(validateCase({ ...base, kind: 'export', expect: { received: { traces: { prot: 'grpc' } } } }).length);
    assert.ok(validateCase({ ...base, kind: 'export', expect: { received: { traces: 'x' } } }).length);
    assert.deepEqual(validateCase({ ...base, kind: 'resolve', expect: { resource: {} } }), []);
    assert.ok(validateCase({ ...base, kind: 'resolve', expect: { log: { regex: 'x', contians: 'y' } } }).length);
    assert.ok(validateCase({ ...base, kind: 'resolve', expect: { log: { all: 'x' } } }).length);
    assert.ok(validateCase({ ...base, kind: 'resolve', expect: { log: { lte: '1' } } }).length);
    assert.ok(validateCase({ ...base, kind: 'resolve', expect: { log: { regex: '(' } } }).length);
    assert.ok(validateCase({ ...base, kind: 'export', expect: { received: 'nope' } }).length);
    assert.ok(validateCase({ ...base, kind: 'resolve', expect: { warning_count: { x: '1' } } }).length);
    assert.ok(validateCase({ ...base, kind: 'resolve', expect: { warning: [1] } }).length);
    assert.ok(validateCase({ ...base, kind: 'resolve', expect: [] }).length);
    assert.ok(validateCase({ ...base, kind: 'resolve', expect: {}, stauts: {} }).length);
    assert.ok(validateCase({ ...base, kind: 'resolve', expect: {}, status: { ...base.status, 'python@sdk>=x': 'pass' } }).length);
    assert.deepEqual(validateCase({ ...base, kind: 'resolve', expect: {}, status: { ...base.status, 'python@sdk>=1.45': 'pass' } }), []);
    assert.ok(validateCase({ ...base, kind: 'resolve', expect: {}, status: { ...base.status, nodejs: 'skip:' } }).length);
    assert.ok(validateCase({ ...base, kind: 'resolve', expect: {}, status: { ...base.status, 'nodejs@node>=26': 'skip:x' } }).length);
    const noEnv = { ...base };
    delete noEnv.env;
    assert.ok(validateCase({ ...noEnv, kind: 'resolve', expect: {} }).length);
    assert.ok(validateCase({ ...base, kind: 'sampler', expect: {}, input: { scenario: 1 } }).length);
    assert.ok(validateCase({ ...base, kind: 'sampler', expect: {}, input: { bogus: 'x' } }).length);
    assert.ok(validateCase({ ...base, kind: 'http_server', expect: {}, input: { requests: [1] } }).length);
    assert.ok(validateCase({ ...base, kind: 'http_server', expect: {}, input: { child_span: 'yes' } }).length);
  });

  test('verdict: strict xfail, hard failures, receiver skips', () => {
    const c = { ...base, kind: 'resolve', expect: { resource: { 'service.name': 'a' } } };
    const okSnap = { resource: { 'service.name': 'a' } };
    const badSnap = { resource: { 'service.name': 'b' } };
    const xfail = { ...c, status: { ...c.status, nodejs: 'xfail:B3' } };
    const pass = { ...c, status: { ...c.status, nodejs: 'pass' } };
    assert.equal(verdict(pass, okSnap).ok, true);
    assert.equal(verdict(pass, badSnap).ok, false);
    assert.equal(verdict(xfail, okSnap).ok, false); // unexpected pass
    assert.equal(verdict(xfail, badSnap).ok, true);
    assert.equal(verdict(xfail, { adapter_error: 'x' }).ok, false); // never satisfies an xfail
    assert.equal(verdict(xfail, { adapter_pending: 'x' }).ok, false);
    assert.equal(verdict(xfail, { _crash: 'x' }).ok, false);
    assert.equal(verdict({ ...xfail, kind: 'bogus' }, badSnap).ok, false);
    assert.equal(verdict(pass, { _needs: 'FAKEOTLP_HOST' }, { requireReceiver: true }).ok, false);
    assert.ok(verdict(pass, { _needs: 'FAKEOTLP_HOST' }, { requireReceiver: false }).skip);
  });

  test('placeholders, receiver requirements and child env', async () => {
    const recv = receiver({ FAKEOTLP_HOST: 'h', FAKEOTLP_HOST_TLS: 't', FAKEOTLP_HOST_IPV6: '[::1]', FAKEOTLP_CA: '/ca' });
    assert.deepEqual(
      expand({ a: 'https://{receiver_tls}', b: ['{receiver}:1', '[{receiver_ipv6}]'], c: '{receiver_ca}', d: 1 }, recv),
      { a: 'https://t', b: ['h:1', '[[::1]]'], c: '/ca', d: 1 },
    );
    assert.equal(expand('plain', null), 'plain');
    assert.throws(() => expand('{receiver}', null), NeedsReceiver);
    assert.throws(() => expand('{receiver_tls}', receiver({ FAKEOTLP_HOST: 'h' })), /FAKEOTLP_HOST_TLS/);
    assert.throws(() => expand('{receiver_ipv6}', receiver({ FAKEOTLP_HOST: 'h' })), /FAKEOTLP_HOST_IPV6/);
    const saved = { ...process.env };
    try {
      process.env.OTEL_SERVICE_NAME = 'leak';
      process.env.SERVICE_NAME = 'leak';
      process.env.ENVIRONMENT = 'leak';
      process.env.OTEL_HELPER_METRICS_PORT = '9464';
      const env = await childEnv({ kind: 'resolve', env: { OTEL_EXPORTER_OTLP_ENDPOINT: 'http://{receiver}:4317' } }, recv);
      assert.equal(env.OTEL_SERVICE_NAME, undefined);
      assert.equal(env.SERVICE_NAME, undefined);
      assert.equal(env.ENVIRONMENT, undefined);
      assert.equal(env.OTEL_HELPER_METRICS_PORT, '0');
      assert.equal(env.OTEL_EXPORTER_OTLP_ENDPOINT, 'http://h:4317');
      const override = await childEnv({ kind: 'resolve', env: { OTEL_HELPER_METRICS_PORT: '9999' } }, null);
      assert.equal(override.OTEL_HELPER_METRICS_PORT, '9999');
      await assert.rejects(childEnv({ kind: 'export', env: {} }, null), NeedsReceiver);
    } finally {
      for (const k of Object.keys(process.env)) if (!(k in saved)) delete process.env[k];
      Object.assign(process.env, saved);
    }
    const local = receiver({ FAKEOTLP_HOST: '127.0.0.1', FAKEOTLP_HOST_TLS: '', FAKEOTLP_HOST_IPV6: '[::1]' });
    assert.equal(await destIps(local), '127.0.0.1,::1');
    assert.deepEqual(await runCase({ id: 'x', kind: 'export', env: {}, code: {} }, { env: {} }), { _needs: 'FAKEOTLP_HOST' });
  });

  test('driver: reports pending helper APIs, adapter errors and crashes', async () => {
    const env = { PATH: process.env.PATH ?? '' };
    // Every helper API the kinds use exists since B8; the pending report is checked on the guard itself.
    const driverGuard = require('./driver.cjs');
    assert.throws(() => driverGuard.need({}, ['createLogger'], 'B8'), /@staffops\/otel-helper has no createLogger\(\) yet \(task B8\)/);
    // setup() exists since B3: a resolve case runs and reports the resource.
    const resolved = await runCase({ id: 'r', kind: 'resolve', env: { OTEL_SERVICE_NAME: 'svc' }, code: {}, expect: {} }, { env });
    assert.equal(resolved.resource?.['service.name'], 'svc', JSON.stringify(resolved));
    const unknownKind = await runCase({ id: 'k', kind: 'bogus', env: {}, code: {} }, { env });
    assert.match(String(unknownKind.adapter_error), /unknown kind/);
    const driverModule = require('./driver.cjs');
    assert.throws(() => driverModule.mapOptions({ bogus_key: 1, service_name: 's' }), /unsupported code key\(s\) bogus_key/);
    assert.deepEqual(driverModule.mapOptions({ service_name: 's', debug: 1, health_paths: ['/h'] }), { debug: true, healthPaths: ['/h'], serviceName: 's' });
    assert.equal(driverModule.grpcTimeoutMs('1500m'), 1500);
    assert.equal(driverModule.grpcTimeoutMs('2S'), 2000);
    assert.equal(driverModule.grpcTimeoutMs('x'), undefined);
    assert.equal(driverModule.signalOf('grpc', '/opentelemetry.proto.collector.trace.v1.TraceService/Export'), 'traces');
    assert.equal(driverModule.signalOf('http', '/otlp/v1/metrics'), 'metrics');
    assert.equal(driverModule.signalOf('http', '/x'), 'other');
    assert.deepEqual(Object.keys(driverModule.KINDS).sort(), Object.keys(SCHEMA).sort());
    // Every kind is wired, never "unknown kind": kinds whose helper API exists
    // run (no adapter status); the others report the task that adds it.
    // http_server/grpc_server run since B7 (metricsHandler); their spans and metrics since B6; logging since B8.
    // mongo_command: without PARITY_MONGO_URI in `env` the harness does not spawn it (_needs_mongo); with it, the
    // MT6 placeholder answers a setup error, never adapter_pending (MG-D8, MT3).
    // kafka_message / amqp_message: the same, with PARITY_KAFKA_BOOTSTRAP / PARITY_RABBITMQ_URI (MQ-D21, MX4; their
    // runners since MX9 / MX10, 2026-12-12; the gate itself is checked in the messaging gate test).
    const runnable = new Set(['resolve', 'sampler', 'propagation', 'fork', 'metrics_scrape', 'metrics_listener', 'http_server', 'grpc_server', 'logging', 'scope_filter', 'mongo_command', 'kafka_message', 'amqp_message']);
    for (const kind of Object.keys(SCHEMA)) {
      if (kind === 'export') continue; // needs the receiver; covered by the export check below
      const res = await runCase({ id: kind, kind, env: {}, code: {}, input: { scenario: 'root', requests: [], method: '/x' } }, { env });
      if (runnable.has(kind)) {
        assert.equal(res.adapter_pending, undefined, `${kind}: ${JSON.stringify(res)}`);
        assert.equal(res.adapter_error, undefined, `${kind}: ${JSON.stringify(res)}`);
        assert.equal(res._crash, undefined, `${kind}: ${JSON.stringify(res)}`);
      } else {
        assert.match(String(res.adapter_pending), /task B\d/, `${kind}: ${JSON.stringify(res)}`);
      }
    }
    // Sink metadata: helper_log = origin helper (any level); diagnostics = warn and above (any origin).
    assert.deepEqual(driverModule.classify({ origin: 'helper', level: 'warn' }), { diagnostics: true, helperLog: true });
    assert.deepEqual(driverModule.classify({ origin: 'helper', level: 'info' }), { diagnostics: false, helperLog: true });
    assert.deepEqual(driverModule.classify({ origin: 'diag', level: 'error' }), { diagnostics: true, helperLog: false });
    assert.deepEqual(driverModule.classify({ origin: 'diag', level: 'debug' }), { diagnostics: false, helperLog: false });
    assert.deepEqual(driverModule.classify(undefined), { diagnostics: false, helperLog: false });
    // The driver is not a test file: without its two arguments it refuses to run.
    const usage = spawnSync(process.execPath, [driverModule.DRIVER], { encoding: 'utf8' });
    assert.equal(usage.status, 2);
    assert.match(usage.stderr, /usage: node driver\.cjs <case\.json> <out\.json>/);
    const crash = await runCase({ id: 'c', kind: 'resolve', env: { NODE_OPTIONS: '--require=/nonexistent-parity-preload.cjs' }, code: {} }, { env });
    assert.match(String(crash._crash), /driver crashed/);
    // An unexpected harness exception is reported as a crash, never thrown into node:test.
    assert.match(String((await runCase(null))._crash), /^harness error: TypeError/);
  });

  test('driver: export kind talks to the receiver admin API and reports what it received', { skip: process.env.FAKEOTLP_ADMIN ? false : 'needs FAKEOTLP_ADMIN' }, async () => {
    // No exporters before B4: nothing reaches the receiver, but the snapshot is built.
    const res = await runCase({ id: 'e', kind: 'export', env: { OTEL_SERVICE_NAME: 'svc' }, code: {}, expect: {} });
    assert.equal(res.adapter_pending, undefined, JSON.stringify(res));
    assert.deepEqual(res.received?.traces, [], JSON.stringify(res));
  });
});

// D-JS14 F5: Node 26 refuses an IP literal as TLS ServerName, so the Node legs
// address the receivers by DNS name (testing/README.md). This proves, on every
// Node version, that the names resolve to the receiver addresses and that the
// receiver certificate carries them as SANs.
describe('fake receiver addressing (D-JS14 F5)', { skip: process.env.FAKEOTLP_HOST ? false : 'needs FAKEOTLP_HOST' }, () => {
  function handshake(host, port) {
    const ca = fs.readFileSync(process.env.FAKEOTLP_CA);
    return new Promise((resolve, reject) => {
      const opts = { host, port, ca, ALPNProtocols: ['h2', 'http/1.1'] };
      if (!net.isIP(host)) opts.servername = host;
      const sock = tls.connect(opts, () => {
        const ok = sock.authorized;
        const err = sock.authorizationError;
        sock.end();
        resolve({ ok, err });
      });
      sock.on('error', reject);
      sock.setTimeout(10_000, () => sock.destroy(new Error(`TLS handshake with ${host}:${port} timed out`)));
    });
  }

  test('TLS receivers verify against the fixture CA by the configured host', { skip: process.env.FAKEOTLP_CA ? false : 'needs FAKEOTLP_CA' }, async () => {
    for (const [host, port] of [[process.env.FAKEOTLP_HOST, 14317], [process.env.FAKEOTLP_HOST_TLS, 4317]]) {
      assert.ok(host, 'FAKEOTLP_HOST / FAKEOTLP_HOST_TLS must be set');
      const { ok, err } = await handshake(host, port);
      assert.ok(ok, `${host}:${port}: ${err}`);
    }
  });

  test('TLS receivers are addressed by DNS name under PARITY_REQUIRE_FAKEOTLP', { skip: process.env.PARITY_REQUIRE_FAKEOTLP ? false : 'needs PARITY_REQUIRE_FAKEOTLP' }, () => {
    for (const v of ['FAKEOTLP_HOST', 'FAKEOTLP_HOST_TLS']) assert.equal(net.isIP(process.env[v] ?? ''), 0, `${v}=${process.env[v]} must be a DNS name`);
  });
});

