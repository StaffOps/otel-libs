# @staffops/otel-helper-rabbitmq

RabbitMQ instrumentation for [`@staffops/otel-helper`](https://github.com/StaffOps/otel-libs/blob/main/nodejs/README.md):
the `amqplib` client, **2.2.1 to 2.4**, through the package's own
`InstrumentationBase` (contrib `@opentelemetry/instrumentation-amqplib` is not
used: it emits older semantic-convention keys, ends the process span at the
ack and keeps the user and the virtual host in `messaging.url`).

> **Not released yet (`0.3.0-rc.2`)**: the package is in the tree at the
> version of the other packages and is first published with the next Node.js
> release; until then install it from `npm pack` tarballs
> ([Installation](https://github.com/StaffOps/otel-libs/blob/main/nodejs/README.md#from-npm-pack-tarballs-an-unreleased-commit)).
> Install an exact version, the same as the core's (the peer dependency pins it).

```js
const { setup } = require('@staffops/otel-helper');
const { rabbitmqInstrumentation, withProcessSpan } = require('@staffops/otel-helper-rabbitmq');

setup({ instrumentations: [rabbitmqInstrumentation()] }); // or rabbitmqInstrumentation({ linkOnly: true })
const amqp = require('amqplib'); // after setup(): connect() records the broker address

const conn = await amqp.connect('amqp://user:password@rabbitmq.example.com/orders');
const ch = await conn.createConfirmChannel();
ch.publish('orders', 'orders.created', Buffer.from(body), { messageId }); // one send span, ended by the confirm

await ch.consume('billing', async (msg) => { // one process span per delivery
  await bill(msg);
  ch.ack(msg);
});

// A delivery from get() (or one handed on): wrap the handling yourself.
const msg = await ch.get('billing');
if (msg) await withProcessSpan(msg, () => bill(msg));
```

- Scope: spans, metrics and failure records are under
  `StaffOps.OtelHelper.RabbitMQ` with this package's version and the schema
  URL `https://opentelemetry.io/schemas/1.45.0`, the names Go and Python use.
  Semantic conventions v1.45 keys only: `OTEL_SEMCONV_STABILITY_OPT_IN`
  (`messaging`, `messaging/dup`) changes nothing in this package.
- **Send**: a PRODUCER span `publish {template}` for every `publish` /
  `sendToQueue`, promise and callback APIs. The template is yours
  (`withSendTemplate()`), else the exchange; on the default exchange (what
  `sendToQueue` uses) it is the routing key, which names the target queue
  (`publish jobs`), except for an empty key, a server-named queue (`amq.gen-*`)
  or the direct reply-to pseudo-queue (`amq.rabbitmq.reply-to*`), which keep
  `publish amq.default`: those names are per connection and would grow the
  metric series without bound. Keys: `messaging.system.name=rabbitmq`,
  `messaging.operation.name=publish`, `messaging.operation.type=send`,
  `messaging.destination.name` = `{exchange}:{routing key}` (else the one set,
  else `amq.default`), `messaging.destination.template` = that template,
  `rabbitmq.destination.routing_key`,
  `messaging.message.id` / `messaging.message.conversation_id` from the
  `messageId` / `correlationId` options, and `server.address` /
  `server.port` = the host and port of the URL (or object) given to
  `connect()`, never the resolved peer. The span ends when `publish` returns
  on a plain channel, and at the broker's confirm on a confirm channel: an ack
  is Unset, a nack is ERROR `error.type=broker-nack`, a confirm lost to a
  channel or connection close carries the close reason (`not-found`,
  `connection-forced`, `channel-error` when your code closed it), never
  `broker-nack`. A publish on a closed channel (amqplib's
  `IllegalOperationError`) carries the same close reason, `channel-error` when
  none was seen. There is no confirm timeout in Node.js (Go has one): a
  confirm-channel span stays open until the broker acks or nacks or the channel
  closes. A publish that throws is ERROR with the AMQP name of its code,
  else the error's type. A send failure writes no log record: the error is
  yours.
- **Headers**: the send span's context is injected with the global propagator
  (`OTEL_PROPAGATORS`; W3C `traceparent` + `baggage` by default) into a copy of
  `options.headers`: the propagator's keys are replaced, your other headers are
  kept, and your options object is never changed. Nothing else of the headers,
  and never the payload, is read into telemetry.
- **Process**: a CONSUMER span `process {queue}` around every `consume`
  callback, ended when the callback returns, throws, or the promise it returns
  settles (never at a later ack). It is a child of the creation context read
  from the message headers and links to it, plus to the span current at the
  delivery when that one is valid and different; with `linkOnly` its parent is
  the current context (a root without one) and it links to the creation
  context. The callback runs with the span current and the message's baggage.
  Keys: `messaging.operation.name=process`, `messaging.destination.name` =
  `{exchange}:{routing key}:{queue}` (empty parts left out, the routing key left
  out when it equals the queue part written: a reply on the default exchange to
  an anonymous or temporary queue keeps the routing key, so the name is the
  reply queue), `messaging.destination.template` = the queue,
  `rabbitmq.message.delivery_tag`, the ids, `server.*`. A server-named queue
  (`amq.gen-*`, or `assertQueue('')`) sets `messaging.destination.anonymous`, an
  `exclusive` or `autoDelete` queue declared through the instrumented channel
  `messaging.destination.temporary`; either leaves the queue out of the name
  (plain `process`), the destination and the template.
- **`withProcessSpan(message, fn, options?)`** gives the same span to a delivery
  that did not come through an automatic path: a `get()` result (its queue is
  known), or one handed on later (`options.queue`). Options: `queue`,
  `linkOnly`, `links` (extra `Link` / `SpanContext` items, added at start;
  invalid ones dropped), `template`, `anonymous`, `temporary`. Inside the
  automatic span of the same delivery it makes no second span. Without an
  enabled `rabbitmqInstrumentation()` it runs `fn` untraced. When `fn` returns
  a promise (or any thenable), `withProcessSpan` returns a native `Promise`
  that settles with it, not the same object.
- **Failures**: a callback that throws or rejects ends the span ERROR without a
  description, `error.type` = the D15 type (`Symbol.for('otel.error_type')`
  overrides it), and writes one ERROR record in the span's context (logger and
  scope `StaffOps.OtelHelper.RabbitMQ`: the message, `exception.*`,
  `messaging.system.name`, `messaging.destination.name`,
  `messaging.operation.name`, `error.type`), sampled or not. No `exception`
  event. An `AbortError` (your cancellation) leaves the span Unset with no
  record.
- **Settlement**: a `nack`, `reject` or `nackAll` of the delivery while its
  span is active sets `otelhelper.messaging.settlement` (`nack` / `reject`) and
  `otelhelper.messaging.requeue`, never the status: a deliberate dead-letter is
  not a failure. `nack(msg, true)` marks every active span of the channel up to
  that delivery tag; `nackAll()` every one. The package never acks, nacks or
  rejects on its own.
- **Metrics**, sampled or not, with the span current: `messaging.client.operation.duration`
  and `messaging.client.sent.messages` per publish, `messaging.client.consumed.messages`
  and `messaging.process.duration` per process span. They carry
  `messaging.destination.template` = the span's template (send), else the
  exchange (`amq.default` for a process span of an anonymous or temporary queue
  on the default exchange), never the composite destination, the queue of an
  anonymous queue, the delivery tag or the ids. Descriptions are the semantic
  conventions' briefs; the two counters are integer instruments. No exemplars
  in Node.js.
- **Outbox** (the send span under a context you stored): `storeContext()`
  returns `{ traceparent, tracestate?, baggage? }` to save with the outbox row;
  `withOutbox(stored, fn)` runs `fn` so that its publishes are children of the
  stored context, link to the span current at the call (the relay's), and
  inject their own context with the stored baggage. This deviates from the
  semantic conventions' custom creation context on purpose: consumers stay in
  the business trace. A map without a valid `traceparent` writes one
  diagnostics line per reason (`missing traceparent` / `malformed
  traceparent`): the first at once, then at most one every 5 minutes with the
  count since the last; never the map's values.
- **Send links and template**: `withSendLinks(links, fn)` adds links to every
  send span started in `fn`; `withSendTemplate(template, fn)` names them by
  `template` instead of the exchange. Each extra link can form an extra
  service-graph edge in the Collector's `servicegraph` connector.
- **Dead-letter queue depth**: `registerQueueDepth(connection, queues, { timeoutMs?, vhost? })`
  registers the observable gauge `otelhelper.rabbitmq.queue.messages`
  (`{message}`), one point per queue with `otelhelper.rabbitmq.queue.name` and
  `otelhelper.rabbitmq.vhost.name`: the ready count of a passive declare
  (`checkQueue`) on a channel of its own on your connection (a promise-API
  connection, recovering ones included). The virtual host is the one the
  package saw when the connection opened; when amqplib was loaded before
  `setup()` it saw none: pass `vhost`, else the points have no vhost attribute
  and one diagnostics line per gauge says so. It is the Collector receiver's
  `rabbitmq.message.current{state="ready"}` (queue and vhost as resource
  attributes there): relabel to union the two. Each collection is bounded by
  `timeoutMs` (2000, chosen, not measured): at the deadline the read is
  abandoned and its channel closed; while that read is still in flight later
  collections send nothing and each queue keeps its previous failure kind. A
  missing, refused, unread or connection-lost queue gets no new point, and one
  line per queue and change of failure kind names it (one info line when it is
  read again). **In Node.js the last value stays exported**: the SDK's
  cumulative temporality keeps the last point of a queue that was read once
  and then fails (Go drops it), so alert on the diagnostics line or on the
  receiver, not on the point disappearing. `unregister()` stops it. It never
  consumes, acknowledges, purges or declares a queue.

Caveats:

- **`messageId` and `correlationId` are exported** on spans: do not put
  business identifiers (customer ids, e-mail addresses) in them.
- **amqplib must be in the tested range** (2.2.1 to 2.4). For another version the
  package writes one diagnostics line and patches nothing; your app is not
  affected. The floor is 2.2.1, not 2.0: the package gives every confirm-channel
  publish its own callback, and before 2.2.1 amqplib's `waitForConfirms()`
  then resolved as a success after a close. What is tested: the unit, broker
  and parity tests run on amqplib 2.4.4; the install test also checks that
  every patch point is wrapped on 2.2.1, the floor.
- **Load order**: call `setup()` before your app requires `amqplib`. An amqplib
  loaded earlier is still traced, but `connect()` records the broker address
  only through the API entry points: a recovering connection
  (`connect(url, { recovery })`) then has no `server.*`.
- **Double instrumentation**: `setup()` refuses contrib
  `@opentelemetry/instrumentation-amqplib` passed next to this package. An
  amqplib function already wrapped by another instrumentation leaves that file
  unpatched, with one diagnostics line. eBPF-based injection (OBI) cannot be
  detected.
- `suppressTracing()` (from `@opentelemetry/core`) turns a publish made in that
  context into a plain call: no span, no header, no point.
- A mandatory message the broker returns (`Basic.Return`) on a confirm channel
  ends its send span ERROR at the confirm that follows with the reply code's
  name: `no-route` (312), `no-consumers` (313), else `_OTHER` (MX22, as Go,
  Python and .NET). The package adds one `'return'` listener to each confirm
  channel that publishes a mandatory message (never removed; the application's
  own listeners still receive every return) and matches the span id in the
  returned message's `traceparent` header, so a return without that header
  (propagators `none`, or a header the application removed) leaves the
  confirm's result. On a plain channel the span ends at the write and a later
  return does not change it.
- The record of an unsampled delivery, or of a trace the gateway's tail sampler
  drops, points at a trace the backend does not keep.

Exports (the 0.x API contract, [API stability](https://github.com/StaffOps/otel-libs/blob/main/nodejs/README.md#api-stability-0x)):
`rabbitmqInstrumentation(options?)`, `withProcessSpan(message, fn, options?)`,
`storeContext()`, `withOutbox(stored, fn)`, `withSendLinks(links, fn)`,
`withSendTemplate(template, fn)`, `registerQueueDepth(connection, queues, options?)`,
`VERSION`; types `RabbitMQInstrumentationOptions`, `RabbitMQInstrumentation`,
`ProcessSpanOptions`, `QueueDepth`, `QueueDepthOptions`.

Peer dependencies: `@staffops/otel-helper` (same version), `@opentelemetry/api`
`>=1.10.0 <1.11.0`. Node.js 22.15.0 or newer. License: Apache-2.0.
