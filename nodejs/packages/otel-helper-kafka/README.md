# @staffops/otel-helper-kafka

Kafka instrumentation for [`@staffops/otel-helper`](https://github.com/StaffOps/otel-libs/blob/main/nodejs/README.md):
the `kafkajs` client, **2.0 to 2.2**, through the package's own
`InstrumentationBase` (contrib `@opentelemetry/instrumentation-kafkajs` is not
used: it emits older semantic-convention keys, puts the error text on the span
and has no consumer group).

> **Not released yet (`0.3.0-rc.2`)**: the package is in the tree at the
> version of the other packages and is first published with the next Node.js
> release; until then install it from `npm pack` tarballs
> ([Installation](https://github.com/StaffOps/otel-libs/blob/main/nodejs/README.md#from-npm-pack-tarballs-an-unreleased-commit)).
> Install an exact version, the same as the core's (the peer dependency pins it).

```js
const { setup } = require('@staffops/otel-helper');
const { kafkaInstrumentation, withProcessSpan } = require('@staffops/otel-helper-kafka');

setup({ instrumentations: [kafkaInstrumentation()] }); // options below
const { Kafka } = require('kafkajs'); // after setup(): the constructor records the brokers

const kafka = new Kafka({ clientId: 'orders-api', brokers: ['kafka.example.com:9092'] });
const producer = kafka.producer();
await producer.send({ topic: 'orders', messages: [{ value: JSON.stringify(order) }] }); // one send span

const consumer = kafka.consumer({ groupId: 'billing' });
await consumer.run({ eachMessage: async ({ message }) => bill(message) }); // one process span per message

// eachBatch: wrap each message yourself (the consumer gives the group, client id and address).
await consumer.run({
  eachBatch: async ({ batch }) => {
    for (const message of batch.messages) {
      await withProcessSpan({ topic: batch.topic, partition: batch.partition, message }, () => bill(message), { consumer });
    }
  },
});
```

Options of `kafkaInstrumentation({ ... })` (invalid values throw a `TypeError`):

| Option | Default | Effect |
|---|---|---|
| `recordMessageKey` | `false` | `kafka.message.key` on send and process spans: a key that decodes as UTF-8, cut to its first 256 code points; never on metrics or records. Keys often carry business identifiers |
| `linkOnly` | `false` | every process span is link-only (below); `withProcessSpan(..., { linkOnly })` overrides it per call |
| `destinationTemplate` | none | `(topic) => template`: the span name and the metrics use the template (`messaging.destination.template`), the span keeps the topic in `messaging.destination.name`. For topic-per-tenant schemes |

One per process: every call returns an instrumentation of the same shared
state, and the last call's options apply.

## What it records

Scope `StaffOps.OtelHelper.Kafka` (the name Go, Python and .NET use) with this
package's version and the schema URL `https://opentelemetry.io/schemas/1.45.0`,
on spans and metrics. TraceQL: `{ instrumentation.name = "StaffOps.OtelHelper.Kafka" }`.
Keys are semantic conventions **v1.45 only** (`messaging.system.name`, not
`messaging.system`): `OTEL_SEMCONV_STABILITY_OPT_IN` is ignored by this package.

- **Send span** (PRODUCER), one per `producer.send()` / `sendBatch()` call,
  transactions included: `send {topic}`, `messaging.operation.name=send`,
  `messaging.destination.name`, `server.address` / `server.port` (the first
  broker of the client's `brokers` list: the configured address, not the
  broker that answered; port 9092 when absent; none for a `brokers` function),
  `messaging.client.id` (when `clientId` is set), and, once the broker
  acknowledged a call of one message, `messaging.destination.partition.id` and
  `kafka.offset`; `kafka.message.tombstone=true` for a `null` value. A call of
  several messages is **one** span with `messaging.batch.message_count` (no
  partition, offset, tombstone or key; Go, Python and .NET give one span per
  record); a call over several topics is named `send` without a destination.
  The span ends when the call's promise settles, the client's retries included
  (kafkajs sends at once: there is no linger).
- **Process span** (CONSUMER), one per message given to an `eachMessage`
  handler (automatic) or to `withProcessSpan()`: `process {topic}`,
  `messaging.operation.name=process`, `messaging.consumer.group.name`,
  partition, offset, the client's address and client id. It covers the
  handler until it returns, throws or its promise settles, not a later commit.
  Each automatic span starts from the root context, not from the context
  `consumer.run()` was called in: a span or baggage active at `run()` is not
  linked, not a parent (link-only) and not seen by the handler.
  `eachBatch` handlers get no automatic span: call `withProcessSpan()` per
  message. `withProcessSpan()` inside the automatic span of the same message
  reuses it (no second span).
- **Header propagation**: the global propagator (`OTEL_PROPAGATORS`, W3C
  `traceparent` and `baggage` by default) writes the send span's context into
  a **copy** of each message and of its headers (your message objects are not
  changed); an existing `traceparent`, `tracestate` or `baggage` is replaced,
  other headers are kept. On the consumer side a repeated header (kafkajs
  gives an array) is read by its **last** value, string or Buffer. With
  `OTEL_PROPAGATORS=none` nothing is written and the process span has no
  creation parent or link.
- **Parent and links of the process span**: by default it is a **child of the
  creation context** (the send span) and links to it, plus a link to the span
  current at the handler call when that one is different. This is not the
  semconv default; it keeps producer and consumer in one trace, and both
  service-graph builders draw the edge (the Collector `servicegraph` connector
  through the link, Tempo's metrics-generator through the parent). Link-only
  (`linkOnly: true`): the parent is the current context (a root without one)
  and the creation context is a link only, the semconv default. A long chain of
  consumers grows one trace; a message consumed long after it was sent (more
  than the Collector's 2 s or Tempo's 10 s wait) or a send and process split by
  tail sampling loses the edge. Each extra link can form an extra Collector
  edge.
- **Metrics**, recorded sampled or not, with the semconv advisory buckets:
  `messaging.client.operation.duration` (per send call, until the promise
  settles), `messaging.client.sent.messages` (every message of a call,
  failures included), `messaging.client.consumed.messages` (once per message
  given to a process span; a message you never hand to one is not counted)
  and `messaging.process.duration` (equal to the process span). Attributes:
  `messaging.system.name`, `messaging.operation.name` (and `.type` on the
  operation duration), the topic or the template, the consumer group on the two
  consumer metrics, `server.*`, `error.type` on failure. Never the partition,
  offset, key, client id or a header value. **No exemplars**: Node.js metrics
  carry none today (a recorded difference with Go, Python and .NET).
  `OTEL_HELPER_DISABLED_METRICS` can drop any of the four.
- **A failed send** (the promise rejects or the call throws) ends ERROR
  without a description, with `error.type` = the Kafka protocol error name of
  the kafkajs protocol error found by walking the error's `.cause` chain
  (`MESSAGE_TOO_LARGE` for code 10; the names Go's franz-go uses, also in
  Python and .NET), else the error's D15 type (`KafkaJSConnectionError`, …).
  No log record: the error is yours to log. The `messaging.client.sent.messages`
  point carries the same `error.type`.
- **A failed handler** ends ERROR without a description, with `error.type` =
  its D15 type (a `Symbol.for('otel.error_type')` property wins), and writes one
  ERROR record in the span's context, sampled or not: the message as body,
  `exception.type`, `exception.message`, `exception.stacktrace`,
  `messaging.system.name`, `messaging.destination.name`,
  `messaging.operation.name`, `error.type` (logger and scope
  `StaffOps.OtelHelper.Kafka`; select records by `messaging.system.name` and
  `error.type`). The error is rethrown to kafkajs. An `AbortError` (your
  cancellation) is not a failure; a timeout is.
- **Never recorded**: payloads, header values other than the propagation
  keys, the key (unless `recordMessageKey`), SASL and TLS settings, broker
  userinfo, broker error text.

## Outbox and extra links

```js
const { storeContext, withOutbox, withSendLinks } = require('@staffops/otel-helper-kafka');

// In the request: store the context with the outbox row.
await db.insert({ payload, otel: storeContext() }); // { traceparent, tracestate?, baggage? }

// In the relay: send each row inside its stored context.
for (const row of rows) {
  await withOutbox(row.otel, () => producer.send({ topic: 'orders', messages: [{ value: row.payload }] }));
}

// Extra links on every send span inside the scope (an API Link or a SpanContext).
await withSendLinks([someSpan.spanContext()], () => producer.send({ topic: 'audit', messages }));
```

Inside `withOutbox(stored, fn)` a send span is a **child of the stored
context**, links to the relay's current span, injects its own context and the
stored baggage, so the consumer joins the original business trace. This
deviates from semconv's "custom creation context" (which injects the stored
context unchanged and only links to it). A map without a valid `traceparent`:
the sends are children of the current context and keep the relay link, and one
diagnostics line names the reason (`missing traceparent` / `malformed
traceparent`): the first at once, then at most one per reason every five
minutes with the count since the last line. The map's values are never printed.
`withProcessSpan(payload, fn, { links })` adds extra links to a process span (a
`payload` that is not an object throws a `TypeError`).
Invalid span contexts are dropped.

## Caveats

- **Load order**: create the instrumentation (or call `setup()`) **before** the
  app requires `kafkajs`. The `Kafka` class is replaced by a subclass that
  records `brokers` and `clientId` (kafkajs keeps them in a closure); a `Kafka`
  class read from the module earlier still gets spans, without `server.*` and
  `messaging.client.id`.
- **Paths without a span**: admin calls, and a send or consume inside a
  context that suppresses tracing (`suppressTracing` of `@opentelemetry/core`).
  A message from `eachBatch` you do not pass to `withProcessSpan()`.
- **Another instrumentation**: `setup()` refuses contrib
  `@opentelemetry/instrumentation-kafkajs` passed next to this package. A
  `Kafka.prototype.producer` / `consumer` already wrapped by another
  instrumentation (shimmer `__wrapped`) is not patched, with one diagnostics
  line; zero-code eBPF instrumentation that injects at the socket level is not
  detectable.
- **kafkajs version**: outside 2.0 to 2.2 (a pre-release included) the package
  writes one diagnostics line and patches nothing; your app is not affected.
  The package's tests and the parity cases run on 2.2.4; on 2.0.0 and 2.1.0
  (the same patch points, read in their tarballs) CI checks that the install
  patches them.
  kafkajs had no release since 2023-02-27 (2.2.4).
- **Bundled apps**: a bundler that inlines kafkajs (no `node_modules/kafkajs`
  at run time) bypasses the patches. ES module apps that import kafkajs get
  the patched prototype methods (kafkajs is CommonJS); that the replaced `Kafka`
  class reaches an ES `import { Kafka }` (and so `server.*`) is not verified
  yet.

Exports (the 0.x API contract, [API stability](https://github.com/StaffOps/otel-libs/blob/main/nodejs/README.md#api-stability-0x)):
`kafkaInstrumentation(options?)`, `withProcessSpan(payload, fn, options?)`,
`storeContext()`, `withOutbox(stored, fn)`, `withSendLinks(links, fn)`,
`VERSION`; types `KafkaInstrumentationOptions`, `KafkaInstrumentation`,
`ProcessOptions`, `MessagePayload`, `LinkInput`.

Peer dependencies: `@staffops/otel-helper` (same version), `@opentelemetry/api`
`>=1.10.0 <1.11.0`. Node.js 22.15.0 or newer. License: Apache-2.0.
