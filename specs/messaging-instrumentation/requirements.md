# Messaging instrumentation (Kafka, RabbitMQ) — requirements

**Status**: r4.2 — reviewed, owner questions answered 2026-12-07 — ready for implementation. r3 was reviewed on
2026-12-05 (round 3: 5 MEDIUM, 1 LOW); r4 applies it. r2 was reviewed on
2026-12-05 (`observability`, round 2: 4 HIGH, 0 BLOCKING); r3 applies it. r1 was reviewed on
2026-12-04 (`spec-refuter`, `observability`; task MX1); r2 applies the
findings and the owner ruling of the same day that .NET spans are
helper-owned. Design: [design.md](design.md). Tasks:
[tasks.md](tasks.md). Versioning:
[ADR-017](../decisions/ADR-017-ship-new-opt-ins-in-the-next-minor.md) as
amended by [ADR-018](../decisions/ADR-018-0.3.0-scope-expansion.md) (design
MQ-D1). Contract tasks: A62 (Kafka), A63 (RabbitMQ) in
[`../config-contract-v0.3/tasks.md`](../config-contract-v0.3/tasks.md).

> *Corrected 2026-12-07 (r4.2, review J1; owner answers).* MQ20 did not say who
> declares the topology, could not tell the hops apart, allowed K8a to pass with a
> dead hop, and left out the outbox and the nack.
>
> *Amended 2026-12-07 (r4.1, owner answers Q1–Q11).* MQ20 is new (the demo
> leg, Q1), and "changes to the demo and the soak workload" leaves the
> out-of-scope list. MQ5 and MQ10 cite Q10, MQ12 cites Q2. The other answers
> confirm what the spec already required.
>
> *Corrected 2026-12-07 (r4, after review round 3).*
> 1. *MQ11: a Go publisher confirm lost to a close is never reported as a
>    broker nack, also with the client's automatic recovery, and an open send
>    span is bounded in time (MEDIUM-B).*
> 2. *MQ17: the first bullet excluded what the .NET RabbitMQ bullet requires;
>    the exception is stated, and "helper-configured factory" is defined
>    (MEDIUM-C, MEDIUM-E).*
> 3. *"Owner rulings applied" said ADR-018 does not yet hold the scope-name
>    convention and the .NET ruling; it does since its 2026-12-05 amendment
>    (LOW).*
>
> *Corrected 2026-12-05 (r3, after review round 2).*
> 1. *MQ1 and the R6 row: A64 task **SM2** owns the .NET 1.21 bump
>    (coordinator decision, HIGH-4). r2 said "A64 / SV-D1".*
> 2. *MQ17: for .NET RabbitMQ, the guarantee of no second injection holds on
>    helper-configured factories (a no-output propagator); elsewhere it is
>    warned (HIGH-3).*
> 3. *MQ19: the difference list adds MQ-D2/MQ-D3 (raw publish paths give no
>    span) and MQ-D17 (MEDIUM-6).*
>
> *Corrected 2026-12-04 (r2, after review round 1 and the owner ruling on
> .NET).* What r1 got wrong or changed:
> 1. *.NET used the ConfluentKafka alpha contrib and the native
>    RabbitMQ.Client 7.3 spans. The owner has ruled that .NET spans are
>    helper-owned, like Go, Python and Node.js. So the .NET-only exceptions are
>    gone: contrib `poll` spans not exported (MQ2), v1.44 → v1.45 key renames
>    (MQ5), links added after start (MQ9), the contrib meter (MQ10) and
>    upstream scopes (MQ16).*
> 2. *MQ1: the .NET core 1.21 bump is now a dependency on the semconv v1.45
>    migration (A64, `specs/semconv-v1.45/` SV-D1), not on the alpha.*
> 3. *MQ3/MQ5: RabbitMQ span names and metrics default to a low-cardinality
>    template (exchange for send, queue for process). The template is not
>    the full composite.
>    `messaging.destination.anonymous` / `temporary` are now emitted (review
>    observability H5).*
> 4. *MQ6: a duplicated `traceparent` header resolves "last wins", not
>    "first wins" (review H2 / observability M1).*
> 5. *MQ8: the invalid-stored-map diagnostics line is written once per process
>    per reason, with a count (review M11).*
> 6. *MQ10: each metric is recorded with its span current, so exemplars
>    point at it. Node.js metrics carry no exemplars, a recorded gap
>    (observability H2/H3).*
> 7. *MQ11: a fire-and-forget send whose delivery report fails marks the span
>    (review H1).*
> 8. *MQ14: the gauge has a helper-owned name. r1's reuse of the Collector
>    receiver's metric was wrong: that metric is a non-monotonic Sum with the
>    queue as a resource attribute (review M4, observability H4).*
> 9. *MQ15: "256 characters" is now defined as code points (review LOW).*
> 10. *MQ19: the list of allowed differences was incomplete (review H4). The
>     release-gate wording was wrong: today's gates do not fail on
>     `xfail:MX*` for Go, Python or Node.js (review B1).*
> 11. *The RabbitMQ client choice is not an owner ruling (ADR-018 R6 covers
>     Kafka only). It is now a design decision and an owner confirmation item
>     (review H5).*

## Owner rulings applied (2026-12-04)

Decided in the owner options round of 2026-12-04 and recorded in
[ADR-018](../decisions/ADR-018-0.3.0-scope-expansion.md); the numbers are the
ADR's. Two later rulings of the same day are listed below the table. This
spec answers none of them again.

| Ruling | Content used here |
|---|---|
| R2 | Kafka and RabbitMQ opt-in packages ship in `0.3.0`, in Go, Python, Node.js and .NET. |
| R3 | The helper owns the span shape (producer, consumer/process wrapper, header carrier, outbox API, links). R3 named the .NET upstreams as examples to use; the .NET ruling below supersedes that part. |
| R4 | The consumer/process span is a CHILD of the producer context AND links to it, by default (single message); a link-only option exists. |
| R5 | Outbox: the send span is a child of the stored context, plus a link to the relay's active span. |
| R6 | Kafka clients: Go franz-go, Python confluent-kafka, Node.js kafkajs, .NET Confluent.Kafka. *Amended 2026-12-04 (owner ruling on .NET, below):* the alpha `OpenTelemetry.Instrumentation.ConfluentKafka` is not used. The .NET core bump to 1.21.x stays, owned by A64 task SM2 (coordinator decision 2026-12-05); it is not an A62 task. RabbitMQ clients are not part of R6 (design MQ-D23; confirmed by the owner 2026-12-07, Q9). |
| R7 | `kafka.message.key` is not recorded by default (opt-in option). |
| R8 | RabbitMQ: a nack/reject marks the consumer span as error ONLY if the handler throws; a deliberate nack sets an attribute, no error. DLQ depth: an opt-in helper utility (observable gauge, passive declare on its own channel, never consumes); the application chooses the queues. |
| R9 | Instrumentation scope names: the helper's own, one per package, identical across the four languages, stable and documented. |
| R10 | Semantic conventions v1.45 everywhere (these packages included; the migration of the existing opt-ins is A64). |
| R14 | Final validation is a full combined four-language re-soak (K-cal, K8b + K8b-x, K-shut + K3 + K5, K8a at 30 h). |

Later rulings of 2026-12-04, recorded in ADR-018 by its amendment of
2026-12-05 (items 1 and 2):

- **Scope-name convention**: `StaffOps.OtelHelper.<Package>` for every opt-in
  package, identical in the four languages (MQ16).
- **.NET helper-owned**: the .NET Kafka and RabbitMQ spans are helper-owned,
  like Go, Python and Node.js. The ConfluentKafka alpha contrib and the
  native RabbitMQ.Client spans are not used and are turned off (design
  MQ-D2, MQ-D20).

## Context

No helper instruments Kafka or RabbitMQ today (checked 2026-12-04: no
messaging package under `go/ext/`, `python/staffops_otel_helper/ext/`,
`nodejs/packages/`, `dotnet/`). A lab that consumes the helpers needs, per
language:

- a CONSUMER span that is a child of the producer;
- `traceparent` and `baggage` in the message headers;
- publishing under a stored context (outbox relay), with links;
- a dead-letter queue depth metric;
- stable scope names;
- failures per ADR-014 / ADR-016;
- exemplars and log correlation.

No upstream instrumentation emits that shape in all four languages (design,
"Upstream instrumentations (reference)").

The repository rules apply here as they do to the database opt-ins:
- OpenTelemetry APIs only, export through the Collector, core stays light
  (AGENTS.md principles 1, 2 and "Packaging");
- failure status per [ADR-016](../decisions/ADR-016-application-span-failure-status.md)
  and contract design D15;
- exception detail in a correlated log per
  [ADR-014](../decisions/ADR-014-exception-detail-in-correlated-logs.md);
- no secrets in telemetry or diagnostics (AGENTS.md "Helper diagnostics").

## Scope

| Language | Kafka package (client) | RabbitMQ package (client) |
|---|---|---|
| Go | module `github.com/staffops/otel-libs/go/ext/otelkafka` (franz-go) | module `github.com/staffops/otel-libs/go/ext/otelrabbitmq` (amqp091-go) |
| Python | extra `staffops-otel-helper[kafka]`, module `staffops_otel_helper.ext.kafka` (confluent-kafka) | extra `staffops-otel-helper[rabbitmq]`, module `staffops_otel_helper.ext.rabbitmq` (pika, aio-pika) |
| Node.js | `@staffops/otel-helper-kafka` (kafkajs) | `@staffops/otel-helper-rabbitmq` (amqplib) |
| .NET | `StaffOps.OtelHelper.Kafka` (Confluent.Kafka; helper-owned spans, no contrib) | `StaffOps.OtelHelper.RabbitMQ` (RabbitMQ.Client ≥ 7.3.0; helper-owned spans, native tracing off) |

In every language the spans, metrics and records come from helper code
(design MQ-D2).

Requirement ids use the prefix `MQ`. `tools/trace_matrix.py` `ID_PATTERN`
(`tools/trace_matrix.py:62`, today `(?:SR|RT|JS|DN|DR|R|G|P)\d+`) does not
know it yet; task MX0 adds it.

Terms:
- *Creation context*: the span context the producer injected into the
  message headers.
- *Process span*: the CONSUMER span that covers the application's handler for
  one message.
- *Send span*: the PRODUCER span of one publish or produce call.
- *Relay*: application code that reads stored outbox rows and sends them.
- *Stored context*: `traceparent`, `tracestate` and `baggage`, saved with an
  outbox row by the helper's store function.

## Requirements

### MQ1 — Opt-in, core unchanged

- The core package of each language SHALL NOT depend on a Kafka or RabbitMQ
  client, nor on any messaging instrumentation package.
- Messaging spans, metrics and records SHALL appear only after the opt-in
  package's explicit entry point is used. Design MQ-D3 lists the entry points
  per language.
- .NET: the packages SHALL build on the core's OpenTelemetry 1.21.x line.
  A64 task SM2 (`specs/semconv-v1.45/`) moves the core to that line,
  `OpenTelemetry.Exporter.InMemory` and the demo lock files included. The messaging packages add no core dependency
  and no core code (design MQ-D19).

### MQ2 — Span kinds and names (semconv v1.45)

- WHEN the application sends one message through an instrumented producer
  THEN exactly one span of kind PRODUCER SHALL be created.
  - It SHALL carry `messaging.operation.type=send`.
  - It SHALL be named `{messaging.operation.name} {destination}` (design
    MQ-D6): Kafka `send {topic}`, RabbitMQ `publish {exchange or amq.default}`.
    *Corrected 2026-12-14 (MX14, owner ruling):* RabbitMQ `publish {template}`
    with the MQ5 send template, so a publish to the default exchange is
    `publish {routing key}` (`publish amq.default` for an empty key, an
    `amq.gen-` key or an `amq.rabbitmq.reply-to` key).
- WHEN the application processes one message through the helper's process
  wrapper (or an automatic process span of design MQ-D3) THEN exactly one span
  of kind CONSUMER SHALL be created.
  - It SHALL carry `messaging.operation.type=process` and
    `messaging.operation.name=process`.
  - It SHALL be named `process {topic}` (Kafka) or `process {queue}`
    (RabbitMQ). The name is plain `process` when the queue is server-named
    or unknown.
  - It SHALL cover the handler from its start until the handler returns,
    throws, or its promise/task settles. It SHALL NOT wait for a later
    acknowledgement.
- The helper SHALL NOT create create, receive or settle spans (design MQ-D5).
- *r1 bullet withdrawn 2026-12-04 (r2, .NET ruling):* "`.NET SHALL NOT
  export the ConfluentKafka contrib poll receive spans`". The contrib is no
  longer used.

### MQ3 — Common messaging attributes

- Every messaging span SHALL carry, set at span start:
  - `messaging.system.name` (`kafka` or `rabbitmq`);
  - `messaging.operation.name`;
  - `messaging.operation.type`;
  - `messaging.destination.name`;
  - `server.address` / `server.port` per design MQ-D6.
- WHEN a destination template applies (one given by the application, or the
  RabbitMQ default of MQ5) THEN `messaging.destination.template` SHALL be set.
  The template SHALL replace the destination in the span name and on the
  metrics.
- No pre-v1.45 messaging key SHALL be emitted, whatever
  `OTEL_SEMCONV_STABILITY_OPT_IN` holds (design MQ-D4). That covers
  `messaging.system`, `messaging.operation`, `messaging.destination` without
  suffix, `messaging.destination_kind`, `messaging.kafka.*`,
  `messaging.rabbitmq.*`, `messaging.url`, `messaging.protocol*`,
  `messaging.temp_destination` and `net.peer.*`.
- The schema URL of the helper's tracer and meter SHALL be
  `https://opentelemetry.io/schemas/1.45.0`.

### MQ4 — Kafka attributes

> **Corrected 2026-12-14 (MX14).** "The value is null" includes a kafkajs message without a value (`undefined`),
> which kafkajs sends as null (design MQ-D15 note of the same date).

- Send span:
  - `messaging.destination.name` = topic;
  - `messaging.destination.partition.id` (string) and `kafka.offset`, once
    the broker acknowledged the record;
  - `kafka.message.tombstone=true`, only when the value is null;
  - `messaging.client.id`, when the client has one configured.
- Process span:
  - `messaging.destination.name` = topic;
  - `messaging.consumer.group.name`, when the consumer belongs to a group;
  - `messaging.destination.partition.id` and `kafka.offset`;
  - `kafka.message.tombstone=true`, only when the value is null;
  - `messaging.client.id`, when configured.
- `kafka.message.key` follows MQ15. `kafka.cluster.id` SHALL NOT be emitted
  (design MQ-D6).

### MQ5 — RabbitMQ attributes

- Send span:
  - `messaging.destination.name` = `{exchange}:{routing key}` when both are
    non-empty, else the non-empty one, else `amq.default`;
  - `messaging.destination.template` = the exchange, or `amq.default` for
    the default exchange, unless the application gives a template;
    *Corrected 2026-12-14 (MX14, owner ruling):* for the default exchange the
    template is the routing key, which is the target queue; it stays
    `amq.default` for a routing key starting with `amq.gen-` or
    `amq.rabbitmq.reply-to`, and for an empty routing key. An application
    template still wins. The span name and the metrics follow the template
    (MQ2, MQ3, MQ10);
  - `rabbitmq.destination.routing_key`, when not empty;
  - `messaging.message.id` and `messaging.message.conversation_id`, when the
    message's `message_id` / `correlation_id` properties are set.
- Process span:
  - `messaging.destination.name` = `{exchange}:{routing key}:{queue}`. Empty
    parts are omitted, and the routing key is omitted when it equals the
    queue. *Corrected 2026-12-14 (MX14, review H1):* the routing key is omitted
    only when it equals the queue part actually emitted. For an anonymous or
    temporary queue the queue part is dropped, so the reply of an RPC through
    the default exchange (routing key = that queue) keeps the routing key as
    its name (SC45/rabbitmq.md:324), instead of having no name.
  - `messaging.destination.template` = the queue, unless the application
    gives a template.
  - `rabbitmq.destination.routing_key`, when not empty;
  - `rabbitmq.message.delivery_tag`;
  - `messaging.message.id` and `messaging.message.conversation_id`, when set.
- The message and conversation ids are on spans by default (owner, Q10,
  2026-12-07). The package documentation SHALL warn that an application that puts
  business identifiers in `message_id` or `correlation_id` exports them.
- WHEN the queue is server-named (`amq.gen-*`) or declared exclusive or
  auto-delete through the helper's knowledge of the consume call THEN
  `messaging.destination.anonymous=true` and/or
  `messaging.destination.temporary=true` SHALL be set. The queue part SHALL
  be omitted from the destination name and template, and the span name SHALL
  be `process` (design MQ-D6).
- WHEN the process span cannot know the queue (a delivery handed to the
  wrapper without it) THEN the queue part SHALL be omitted and the difference
  SHALL be documented.
- *r1 bullet withdrawn 2026-12-04 (r2, .NET ruling):* "the v1.44 keys
  RabbitMQ.Client 7.3 emits SHALL be renamed…". Native spans are not used.

### MQ6 — Header propagation

- WHEN a send span is created THEN the helper SHALL inject its context into
  the message headers with the global propagator.
  - `traceparent`, `tracestate` (when non-empty) and `baggage` (when
    non-empty) SHALL follow `OTEL_PROPAGATORS`. In .NET, baggage means
    OpenTelemetry `Baggage.Current`.
  - Existing values of these keys SHALL be replaced, with no duplicates left.
  - Other headers SHALL be kept.
  - A header map the caller owns SHALL NOT be mutated when the client API
    lets the helper copy it (design MQ-D7).
- WHEN a message is processed THEN the helper SHALL extract the creation
  context and baggage from its headers.
  - It SHALL accept string and byte values.
  - When a key is repeated, the **last** value SHALL win.
  - The handler SHALL run with the extracted baggage in its context.
- With `OTEL_PROPAGATORS=none` the helper SHALL inject nothing, and the
  process span SHALL have no creation parent or link.

### MQ7 — Process span parent and links (R4)

- By default, WHEN the extracted creation context is valid THEN the process
  span SHALL be a child of it AND SHALL carry a link to it.
- WHEN a valid ambient span is current at the wrapper call and differs from
  the creation context THEN the process span SHALL also link to the ambient
  span.
- WHEN the application selects the link-only option THEN the process span
  SHALL NOT use the creation context as parent. Its parent SHALL be the
  ambient context (a root when there is none), and it SHALL link to the
  creation context.
- WHEN no valid creation context is found THEN the process span SHALL be a
  child of the ambient context (a root when there is none), without a
  creation link.

### MQ8 — Outbox API (R5)

> **Corrected 2026-12-12 (owner ruling, MX5/MX6).** "One line per process per reason" and "a count
> since the last line" together allowed only a count of 1. The owner ruled on 2026-12-12: the first
> occurrence of a reason writes its line at once (count 1); after that, at most one line per reason
> every 5 minutes, carrying the count since the last line. The rule applies to all four languages.
> No line is written when the global propagator reads no `traceparent` (`OTEL_PROPAGATORS=none`;
> design MQ-D9).

- Each package SHALL provide:
  - a function that returns the current context as a string map
    (`traceparent`, `tracestate`, `baggage`), for storage with an outbox row;
  - a scope that declares a stored map for the sends made inside it (design
    MQ-D9).
- WHEN a message is sent inside that scope THEN the send span SHALL:
  - be a child of the stored context;
  - link to the span that was active when the scope was entered (the relay's
    span, when valid);
  - inject its own context into the headers;
  - carry the stored baggage into the headers.
- WHEN the stored map holds no valid context THEN the send span SHALL be a
  child of the current context and SHALL keep the relay link.
  - One diagnostics line SHALL be written per process per reason (missing
    `traceparent`, malformed `traceparent`).
  - The line SHALL carry a count of occurrences since the last line. The
    map's values SHALL NOT be printed.

### MQ9 — Extra links API

- The process wrapper SHALL accept extra span links, added at span start.
- Each package SHALL provide a way to add extra links to the send spans made
  within a scope (design MQ-D10), added at span start.
- An invalid span context passed as a link SHALL be ignored.
- *r1 bullet withdrawn 2026-12-04 (r2, .NET ruling):* links added after
  start to upstream spans. Every span is now started by the helper.

### MQ10 — Messaging metrics

- Every language SHALL record the following on the helper's MeterProvider,
  sampled or not, with the semconv advisory buckets for histograms:
  - `messaging.client.operation.duration` (histogram, `s`), per send, ending
    at the point design MQ-D24 defines;
  - `messaging.client.sent.messages` (counter, `{message}`), per message
    sent, failures included;
  - `messaging.client.consumed.messages` (counter, `{message}`), once per
    message given to a process span;
  - `messaging.process.duration` (histogram, `s`), per process span, equal to
    its duration.
- Each measurement SHALL be recorded while its send or process span is the
  current span, so that an exemplar names that span. Node.js metrics carry
  no exemplars today (`docs/site/library/overview.md` known gaps): this is a
  recorded difference.
- The attributes SHALL be those of design MQ-D14 and the same in the four
  languages.
- A metric SHALL NOT carry `messaging.destination.partition.id`,
  `kafka.offset`, `kafka.message.key`, `rabbitmq.message.delivery_tag`,
  message or conversation ids (owner, Q10, 2026-12-07), or any header value.

### MQ11 — Failure status and `error.type` (ADR-016)

- WHEN a send fails THEN the send span SHALL end with status ERROR, without
  description, and with `error.type` per design MQ-D11. A send fails when:
  - the client reports a failure for the record or message, including a
    delivery report in a fire-and-forget send; or
  - a RabbitMQ publisher confirm is a nack.
- WHEN the handler throws, rejects, panics or returns a Go `error` THEN the
  process span SHALL end with status ERROR, without description.
  - `error.type` SHALL be the language's D15 type, with the D15 override
    honored.
  - A Go panic SHALL be re-raised after the span ends.
- WHEN the failure is a cancellation by the caller (D15 rule) THEN the span
  SHALL stay Unset, without `error.type`. A timeout SHALL be a failure.
- On success the status SHALL stay Unset. The helper SHALL never set Ok.
- No span attribute, status description or event SHALL carry an exception
  message, a stack trace or broker error text.
- Go RabbitMQ, deferred confirms: a confirmation lost because the channel or
  connection closed SHALL be reported with the close reason, never as
  `broker-nack`, with or without the client's automatic recovery, except for
  the limits recorded in design MQ-D24. WHEN no confirmation arrives within the
  confirm timeout THEN the span SHALL end with ERROR and
  `error.type=confirm-timeout`.

### MQ12 — Exception detail in a correlated log (ADR-014)

- WHEN a process span fails (MQ11) THEN one ERROR log record SHALL be emitted:
  - on the D15 channel of the language;
  - in the process span's context, sampled or not;
  - exactly once per failed span;
  - with the exception message as body;
  - with `exception.type`, `exception.message`, `exception.stacktrace` (where
    the language has one), `messaging.system.name`,
    `messaging.destination.name`, `messaging.operation.name` and
    `error.type`.
- WHEN a send span fails THEN the helper SHALL mark the span only and write no
  record: the error is returned to the caller (owner, Q2, 2026-12-07; contract
  D15 amendment of 2026-11-19, client-span rule; design MQ-D11).
- An `exception` event on a messaging span, if present, SHALL carry only
  `exception.type`.
- The record SHALL NOT carry the message payload, the message key, or header
  values.

### MQ13 — RabbitMQ settlement rule (R8)

- WHEN the application nacks or rejects a delivery while its process span is
  active THEN:
  - the span SHALL get `otelhelper.messaging.settlement` = `nack` or `reject`;
  - the span SHALL get `otelhelper.messaging.requeue` (boolean);
  - its status SHALL NOT change.

  This applies to a nack or reject made through the helper's settlement
  functions, or through a client call the helper intercepts (design MQ-D12).
- The process span SHALL be ERROR only when the handler throws, rejects,
  panics or returns an error (MQ11), whether or not it also nacked.
- The helper SHALL NOT acknowledge, nack or reject a delivery on its own.

### MQ14 — Dead-letter queue depth gauge (R8)

> **Corrected 2026-12-14 (MX14).** Node.js: when the package did not see the connection open (amqplib loaded before
> `setup()`), the application passes the vhost (`registerQueueDepth(..., { vhost })`). Without it the points lack the
> vhost attribute and one diagnostics line per gauge says so (design MQ-D13).

> **Corrected 2026-12-12 (MX8).** Python: a pika call cannot be interrupted, so "abandoned, and its
> connection closed" happens in two steps. The collection stops waiting at the timeout (no point for the queues
> not read); the dedicated thread closes its connection when the abandoned call returns, and collections made
> in between have no point (design MQ-D13, MX8 note).

> **Corrected 2026-12-12 (MX6).** "Abandoned, and its channel or connection closed" does not hold for
> Go with amqp091-go `Config.Recovery`. A `Close()` on a channel while its connection is down makes
> every connection-recovery attempt fail, so the application's connection would never recover (design
> MQ-D13, MX6 note). With recovery, the Go gauge never closes its channel:
> - a timed-out declare keeps the channel busy, and later collections skip it until that declare
>   returns;
> - a channel the broker closed is read again after the library reopens it;
> - `Unregister` leaves the channel to close with the connection.
>
> Without recovery the requirement stands as written.

- Each RabbitMQ package SHALL provide an opt-in function that registers an
  observable gauge for the queues the application names (design MQ-D13):
  - name `otelhelper.rabbitmq.queue.messages`, unit `{message}`;
  - attributes `otelhelper.rabbitmq.queue.name` and
    `otelhelper.rabbitmq.vhost.name`;
  - value = ready messages.
- The gauge SHALL read each queue with a passive queue declare, on a channel
  (Python: a connection) of its own.
  - It SHALL never consume, acknowledge or modify a queue.
  - It SHALL bound each collection by a timeout. A call that does not return
    in time SHALL be abandoned, and its channel or connection closed.
- WHEN a queue does not exist, or the read fails or times out, THEN:
  - that queue SHALL have no data point for that collection;
  - one diagnostics line SHALL be written per queue and failure-kind change
    (no line per collection);
  - the channel SHALL be reopened on the next collection.
- Nothing SHALL be registered unless the application calls the function.

### MQ15 — Kafka message key opt-in (R7)

- By default, no span, metric or record SHALL carry `kafka.message.key`.
- WHEN the application enables the key option THEN send and process spans
  SHALL carry `kafka.message.key` for a key that decodes as valid UTF-8.
  - The key SHALL be cut to its first 256 Unicode code points, never
    splitting a code point.
  - A null key, or a key that is not valid UTF-8, SHALL leave it unset.
  - Metrics and records SHALL still not carry it.

### MQ16 — Instrumentation scope names (R9)

- Every messaging span and metric SHALL use the scope
  `StaffOps.OtelHelper.Kafka` or `StaffOps.OtelHelper.RabbitMQ`. This is the
  same string in the four languages (owner convention
  `StaffOps.OtelHelper.<Package>`, 2026-12-04).
  - The scope version SHALL be the package version.
  - The schema URL SHALL be the one in MQ3.
- No messaging span SHALL come from an upstream scope (MQ17 keeps upstream
  spans off).
- A change of a scope name SHALL be a breaking change, recorded in the
  CHANGELOG.

### MQ17 — No double instrumentation

- WHEN an upstream instrumentation of the same client is active in the
  process THEN, except for .NET RabbitMQ (below), the helper SHALL NOT also create spans for the same operations
  or inject headers a second time. Design MQ-D17 lists what each language
  detects.
  - The helper SHALL write one diagnostics line naming the upstream package.
  - Node.js: `setup()` rejects a raw upstream instance, as for `-redis`.
- .NET: the helper SHALL NOT subscribe the native `RabbitMQ.Client.*`
  sources or the ConfluentKafka contrib source.
  - On every RabbitMQ `ConnectionFactory` the helper configures (the
    application called `UseOtelHelper()` on it before its first connection),
    it SHALL set
    a no-output propagator in the native tracing options, so that native
    spans never write headers (design MQ-D20).
  - WHEN another component makes the native RabbitMQ sources emit THEN the
    helper's spans SHALL stay and one diagnostics line SHALL be written. On a factory the helper did not configure, the
    native injector can still overwrite `traceparent`; the line says so.
- A message SHALL never get two send spans or two process spans from the
  helper itself (wrapper and automatic path on one message).

### MQ18 — No secrets, no payload

- No span, metric, record or diagnostics line SHALL carry:
  - URL userinfo;
  - passwords, or SASL or TLS credentials;
  - the AMQP virtual host in URL form (`messaging.url`);
  - connection strings;
  - header values other than the propagation keys the propagator reads;
  - message payloads.
- `server.address` SHALL be a host name or IP only, never derived from a URL
  with its userinfo kept.
- The vhost SHALL appear only on the MQ14 gauge.

### MQ19 — Parity and validation

- The four languages SHALL emit the same span names, kinds, keys, values,
  status, links, record and metrics for the same message and failure. The
  only exceptions are the differences recorded in design MQ-D2/MQ-D3 (raw
  publish paths without a send span), MQ-D5, MQ-D6, MQ-D11, MQ-D12, MQ-D13,
  MQ-D14, MQ-D17 and MQ-D24 and, once shipped, in
  `docs/site/library/overview.md` "Known emitted-telemetry gaps".
- The `kafka_message` and `amqp_message` parity cases (design MQ-D21) SHALL
  pass in Go, Python (every CI leg), Node.js and .NET, against a real broker.
  The ≥ 90 % coverage gate SHALL be kept per package.
- At a `0.3.0` release tag, no messaging case SHALL be `xfail:MX*` or
  `skip:MX*`. The release gates of the four languages SHALL fail on such a
  status. Today only .NET's does; task MX4 extends the Go, Python and
  Node.js gates.

### MQ20 — Demo leg (owner, Q1, 2026-12-07)

- In every language the demo SHALL send and process one Kafka and one RabbitMQ
  message per successful order, through the opt-in packages (design MQ-D25), with
  destination names that differ per system.
- The RabbitMQ message SHALL be sent through the outbox API, and the worker SHALL
  nack every tenth one into a bounded dead-letter queue whose depth the gauge
  reports (owner, 2026-12-07).
- The applications SHALL declare the topology they use, at start and after a broker
  lost it. WHEN a broker pod is replaced THEN both hops SHALL resume in the four
  languages without an operator step.
- WHEN a broker does not confirm a message in time THEN the order SHALL still
  succeed, with one WARN record.
- `verify.py demo` SHALL check both hops, the nack and the gauge in every language.
- WHEN K8a is judged THEN every language and hop SHALL have sends and processes in
  every judged hour, and matching totals (design MQ-D25 item 7).
- WHEN a backing service restarts THEN in K8a it SHALL be a finding and the window
  SHALL stay valid only if the hops recover within the stated time and the
  application rules pass; in K-cal, K8b and K-shut the window SHALL be invalid
  (owner, 2026-12-07).
- The leg does not cover what design MQ-D25 item 10 lists (handler exceptions,
  broker errors, link-only and extra links among them); the MX15 probes do.
- The leg SHALL be deployed, checked and calibrated for the soak before A66
  starts, so that the 30 h K8a window runs with the packages loaded.

## Acceptance checklist

- [x] r4 reviewed and confirmation findings applied (2026-12-07); owner questions answered (MX2, 2026-12-07).
- [ ] .NET core on OTel 1.21.x through A64, with the messaging packages
      building on it (MX3).
- [ ] Eight packages implemented with tests (≥ 90 %), each refuted by an
      `observability` and a `dev` agent and code-reviewed (MX5–MX12, MX14).
- [ ] `kafka_message` and `amqp_message` cases passing in the four
      languages; release gates extended (MX4).
- [ ] k8s01 validation (`dev-otel-libs`: single-node Kafka in KRaft mode and
      a RabbitMQ), observed in Tempo, Loki and the metrics backend, including
      the cross-language ring, and scored per language by an observability
      reviewer (MX15).
- [ ] Demo leg running on k8s01 in the four languages, checked by `verify.py
      demo`, soak tooling recalibrated (MX18–MX21), before A66.
- [ ] Release plumbing for the new package counts (MX16).
- [ ] Docs: root README matrix, `CONSUMING.md`, per-language
      README/HOW-TO/TESTS, package READMEs, MkDocs pages, CHANGELOG (MX17,
      inside A50).

## Out of scope

- Batch processing spans (kafkajs `eachBatch`, confluent-kafka
  `consume(n)`, a span for many messages): promotion trigger in tasks.md.
- Receive and settle spans; Kafka transactions; RabbitMQ mandatory returns;
  RabbitMQ Streams and AMQP 1.0; confirm-nack mapping on pika
  `SelectConnection` (design MQ-D24).
- The .NET ConfluentKafka contrib, the native RabbitMQ.Client spans and
  `RabbitMQ.Client.OpenTelemetry` (owner ruling 2026-12-04).
- Other clients: sarama, segmentio/kafka-go, confluent-kafka-go, aiokafka,
  kafka-python, kombu/Celery, `@confluentinc/kafka-javascript`, MassTransit.
- Broker-side metrics beyond MQ14 (Collector `kafkametrics`,
  `rabbitmqreceiver`, RabbitMQ Prometheus plugin): platform concern.
- Demo checks of handler failures, broker errors and link-only: the MX15 probes
  cover them (design MQ-D25 item 10).
