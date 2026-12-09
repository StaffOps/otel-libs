'use strict';
// A53 (ADR-014): a failed AWS call has a type-only exception event and one
// correlated ERROR record, sampled or not, retries included; through the real
// SDK v3 clients and the in-process fake. The text rules are the core's
// (otel-helper/test/credentials.test.cjs).
const test = require('node:test');
const assert = require('node:assert/strict');
const http = require('node:http');
const { InMemorySpanExporter, SimpleSpanProcessor } = require('@opentelemetry/sdk-trace');
const helper = require('@staffops/otel-helper');
const testing = require('@staffops/otel-helper/testing');
const { awsInstrumentation } = require('@staffops/otel-helper-aws');
const { awsRecordAttributes } = require('../dist/internal/record-attributes.js');
const { startAwsFake, CREDENTIALS, clientConfig } = require('./fixtures/aws-fake.cjs');
const { spansOf } = require('./fixtures/scenario.cjs');
const { captureRecords } = require('./fixtures/records.cjs');

const instrumentation = awsInstrumentation();

let exporter;
function start(env = {}, before = () => undefined) {
  for (const k of Object.keys(process.env)) if (k.startsWith('OTEL_')) delete process.env[k];
  Object.assign(process.env, { OTEL_SERVICE_NAME: 'svc', OTEL_HELPER_METRICS_PORT: '0' }, env);
  testing.reset();
  testing.setDiagnosticSink(() => undefined);
  before();
  exporter = new InMemorySpanExporter();
  helper.setup({ instrumentations: [instrumentation], spanProcessors: [new SimpleSpanProcessor({ exporter })] });
}
test.afterEach(async () => {
  await helper.shutdown().catch(() => undefined);
  testing.reset();
});

/** One call: its records, after the checks every call gets. `fails`: the span is ERROR. */
async function check(sampled, fails, fn) {
  exporter.reset();
  const { records, error } = await captureRecords(fn);
  assert.equal(error !== undefined, fails, String(error));
  for (const r of records) {
    assert.deepEqual([r.level, r.logger, r['exception.message']], ['ERROR', 'otel-helper', r.msg]);
    assert.ok(r['exception.stacktrace'].startsWith(`${r['exception.type']}: ${r.msg}`));
    for (const secret of Object.values(CREDENTIALS)) assert.ok(!JSON.stringify(r).includes(secret), JSON.stringify(r));
  }
  const spans = spansOf(exporter);
  if (!sampled) {
    assert.equal(spans.length, 0);
    return records;
  }
  assert.equal(spans.length, 1);
  const [span] = spans;
  assert.deepEqual(span.status, { code: fails ? 2 : 0 });
  assert.deepEqual(span.events.map((e) => [e.name, Object.keys(e.attributes)]), fails ? [['exception', ['exception.type']]] : []);
  for (const r of records) {
    const { traceId, spanId } = span.spanContext();
    assert.deepEqual([r.trace_id, r.span_id, r['error.type'], r['exception.type']], [traceId, spanId, span.attributes['error.type'], span.events[0].attributes['exception.type']]);
  }
  return records;
}

for (const sampled of [true, false]) {
  test(`A53 ${sampled ? 'sampled' : 'unsampled'}: one record per failed call`, async () => {
    const fake = await startAwsFake();
    let answer;
    const custom = http.createServer((req, res) => {
      req.resume();
      if (answer === undefined) return; // never answers
      res.writeHead(403, { 'content-type': 'application/x-amz-json-1.0', 'x-amzn-requestid': 'req-c' });
      res.end(JSON.stringify(answer));
    });
    await new Promise((resolve) => custom.listen(0, '127.0.0.1', resolve));
    const ddb = require('@aws-sdk/client-dynamodb');
    const s3 = require('@aws-sdk/client-s3');
    try {
      start(sampled ? {} : { OTEL_TRACES_SAMPLER: 'always_off' });
      const client = (url, extra) => new ddb.DynamoDBClient(clientConfig({ url }, extra));
      const D = client(fake.url);
      const get = (TableName, c = D, options = {}) => () => c.send(new ddb.GetItemCommand({ TableName, Key: { pk: { S: 'k' } } }), options);
      assert.deepEqual(await check(sampled, false, get('Orders')), []);
      assert.deepEqual(await check(sampled, false, get('ThrottledOnce')), [], 'a retry that succeeds');

      // The service quotes the item: the record has it (ADR-014), the span does not.
      const [quoting] = await check(sampled, true, () => D.send(new ddb.PutItemCommand({ TableName: 'Quoting', Item: { pk: { S: 'quoted-a53' } } })));
      assert.match(quoting.msg, /^One or more parameter values were invalid: .*quoted-a53/);
      const { 'aws.request_id': requestId, ...rest } = quoting;
      assert.match(requestId, /^req-\d+$/);
      assert.deepEqual(Object.fromEntries(Object.entries(rest).filter(([k]) => /^(rpc|db|http|error|aws)\./.test(k))), {
        'rpc.system': 'aws-api', 'rpc.service': 'DynamoDB', 'rpc.method': 'PutItem', 'db.system.name': 'aws.dynamodb', 'error.type': 'ValidationException', 'http.response.status_code': 400,
      });
      if (sampled) assert.ok(!JSON.stringify(spansOf(exporter).map((s) => [s.attributes, s.events])).includes('quoted-a53'));

      const before = fake.requests.length;
      assert.equal((await check(sampled, true, get('Throttled'))).length, 1, 'one record');
      assert.equal(fake.requests.length - before, 2, 'two attempts');

      const [missing] = await check(sampled, true, () => new s3.S3Client({ ...clientConfig(fake), forcePathStyle: true }).send(new s3.GetObjectCommand({ Bucket: 'b', Key: 'missing' })));
      assert.deepEqual([missing['error.type'], missing['http.response.status_code'], missing['db.system.name']], ['NoSuchKey', 404, undefined]);

      // The canonical request a service quotes has the session token and the key id.
      const customUrl = `http://127.0.0.1:${custom.address().port}`;
      answer = { __type: 'x#InvalidSignatureException', message: `The Canonical String should have been\n'POST\n/\nx-amz-security-token:${CREDENTIALS.sessionToken}\n' ${CREDENTIALS.accessKeyId}/20261208` };
      const [signature] = await check(sampled, true, get('T', client(customUrl)));
      assert.match(signature.msg, /x-amz-security-token:REDACTED\n' REDACTED\/20261208$/);

      const [refused] = await check(sampled, true, get('T', client('http://127.0.0.1:1')));
      assert.match(refused.msg, /ECONNREFUSED/);
      answer = undefined;
      const silent = client(customUrl, { maxAttempts: 1 });
      // A timeout is a failure; a call the application aborted is not.
      const [timedOut] = await check(sampled, true, get('T', silent, { abortSignal: AbortSignal.timeout(100) }));
      assert.equal(timedOut['exception.type'], 'TimeoutError');
      const controller = new AbortController();
      setTimeout(() => controller.abort(), 50);
      assert.deepEqual(await check(sampled, true, get('T', silent, { abortSignal: controller.signal })), []);
    } finally {
      custom.closeAllConnections();
      await new Promise((resolve) => custom.close(resolve));
      await fake.close();
    }
  });
}

/**
 * An application's no-op TracerProvider that returns one object for every
 * call, registered before setup(): the helper keeps it. The class is not the
 * API's (as with a second copy of `@opentelemetry/api`).
 */
function registerSharedSpan(t) {
  const api = require('@opentelemetry/api');
  const span = new (class AppSpan {
    isRecording() { return false; }
    spanContext() { return { traceId: '0af7651916cd43dd8448eb211c80319c', spanId: 'b7ad6b7169203331', traceFlags: 0 }; }
    setAttribute() { return this; }
    setAttributes() { return this; }
    setStatus() { return this; }
    addEvent() { return this; }
    updateName() { return this; }
    recordException() {}
    end() {}
  })();
  assert.ok(api.trace.setGlobalTracerProvider({ getTracer: () => ({ startSpan: () => span, startActiveSpan: (...args) => args.at(-1)(span) }) }));
  t.after(() => {
    api.trace.disable();
    assert.deepEqual(Reflect.ownKeys(span), [], 'nothing was assigned to the shared object');
  });
}

test('A53: thousands of calls without a recording span work, and a failed one still writes its record', async (t) => {
  // A request handler of the test: the SDK's middleware stack runs, the network does not.
  const { HttpResponse } = require('@smithy/core/protocols');
  const ddb = require('@aws-sdk/client-dynamodb');
  let n = 0;
  const requestHandler = {
    handle: async () => {
      const failed = n++ % 50 === 0;
      const body = failed ? { __type: 'x#ValidationException', message: 'bad' } : {};
      return { response: new HttpResponse({ statusCode: failed ? 400 : 200, headers: {}, body: Buffer.from(JSON.stringify(body)) }) };
    },
  };
  for (const [env, before] of [[{ OTEL_TRACES_EXPORTER: 'none' }], [{ OTEL_TRACES_SAMPLER: 'always_off' }], [{}, () => registerSharedSpan(t)]]) {
    start(env, before);
    n = 0;
    const client = new ddb.DynamoDBClient(clientConfig({ url: 'http://example.com' }, { requestHandler }));
    let failures = 0;
    const { records, error } = await captureRecords(async () => {
      for (let i = 0; i < 5000; i++) {
        await client.send(new ddb.ListTablesCommand({})).catch((err) => {
          if (err.name !== 'ValidationException') throw err;
          failures++;
        });
      }
    });
    assert.equal(error, undefined);
    assert.deepEqual([failures, records.length], [100, 100], JSON.stringify(env));
    await helper.shutdown();
  }
});

test('A53: the attributes of a record come from the start attributes and the error, and are bounded', () => {
  const err = Object.assign(new Error('x'), { name: 'n'.repeat(10_000), $metadata: { httpStatusCode: 1e9, requestId: 'r'.repeat(10_000) } });
  assert.deepEqual(awsRecordAttributes(err, { 'rpc.system': 'aws-api', 'error.type': 'mine', 'aws.request_id': 'mine', other: 'mine' }), { 'rpc.system': 'aws-api', 'error.type': '_OTHER' });
  assert.deepEqual(awsRecordAttributes(undefined, {}), { 'error.type': '_OTHER' });
});

test('A53: a response body is in no record: the SDK keeps it on the error, and V8 quotes it in a JSON error', async () => {
  start();
  const body = `{"Credentials":{"SecretAccessKey":"s3cr3t-a53","SessionToken":"t0k3n-a53"`;
  for (const [text, status] of [[body, 200], [body, 400], ['s3cr3t-a53', 200], ['s3cr3t-a53', 400]]) {
    const server = http.createServer((req, res) => {
      req.resume();
      res.writeHead(status, { 'content-type': 'application/x-amz-json-1.0' });
      res.end(text);
    });
    await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
    const ddb = require('@aws-sdk/client-dynamodb');
    try {
      const client = new ddb.DynamoDBClient(clientConfig({ url: `http://127.0.0.1:${server.address().port}` }, { maxAttempts: 1 }));
      const { records, error } = await captureRecords(() => client.send(new ddb.ListTablesCommand({})));
      assert.ok(error);
      assert.equal(records.length, 1);
      assert.ok(!/s3cr3t-a53|t0k3n-a53/.test(JSON.stringify(records)), JSON.stringify(records[0]));
    } finally {
      server.closeAllConnections();
      await new Promise((resolve) => server.close(resolve));
    }
  }
});
