# Messaging instrumentation (Kafka, RabbitMQ) — design

**Status**: r4.3 — reviewed, owner questions answered 2026-12-07; MQ-D25 corrected 2026-12-16 after the MX18 confirmation review (to re-confirm before MX18 code). Requirements:
[requirements.md](requirements.md). Tasks: [tasks.md](tasks.md). Contract
tasks A62 (Kafka) and A63 (RabbitMQ). Scope decision:
[ADR-018](../decisions/ADR-018-0.3.0-scope-expansion.md) (owner rulings
R1–R14 of 2026-12-04), plus two later rulings of that day: the scope-name
convention and helper-owned .NET spans. requirements.md "Owner rulings
applied" lists the rulings this spec uses; this design does not reopen them.

> *Corrected 2026-12-16 (r4.3, MX18 confirmation review of MQ-D25 and MG-D10: 0 BLOCKING, 2 HIGH,
> 5 MEDIUM, 7 LOW).* MQ-D25 items 1, 2, 5–9 and "Tools to change" are corrected; the item's note
> says what was wrong. The MongoDB server start (HIGH-1) is corrected in MG-D10.
>
> *Corrected 2026-12-07 (r4.2, review J1 of the demo leg, .NET re-check J2; owner
> answers).* MQ-D25 is rewritten; its note says what was wrong. MQ-D24 cites
> `Activity.cs` at v11.0.0, the version the .NET 1.21 bump brings. The last branch
> references are at release tags; three AMQPGO lines were at a commit after v1.17.0.
>
> *Amended 2026-12-07 (r4.1, owner answers Q1–Q11).* MQ-D25 is new: the demo
> leg (Q1), recorded without a completed review. Q2–Q11 confirm the choices
> already made; the decisions they touch say so, and the options not taken are
> listed as rejected. MQ-D19: the semconv side of the .NET 1.21 bump is aligned
> (MX2 (c) closed).
>
> *Corrected 2026-12-07 (r4).* Review round 3 confirmed the four round-2
> HIGHs as fixed and found 5 MEDIUM and 1 LOW. What r3 got wrong:
> - MQ-D24: the .NET delivery handler restored the saved activity even when it
>   was already stopped, which the runtime refuses (MEDIUM-A).
> - MQ-D11, MQ-D24: the Go "channel is closed" test fails with
>   `Config.Recovery`, where a lost confirm resolves after the channel is open
>   again. Now a close-generation rule and a confirm timeout, Q11 (MEDIUM-B).
>   MQ-D13: closing the Go gauge channel can block connection recovery (found
>   while applying MEDIUM-B).
> - MQ-D2, MQ-D3, MQ-D6, MQ-D20: the .NET RabbitMQ entry points had no usable
>   names or timing (MEDIUM-C).
> - MQ-D17: the choice did not allow for its own .NET RabbitMQ row (MEDIUM-E).
> - MQ-D19: what the coordinator still has to align (MEDIUM-D, task MX2 (c)).
>
> *Corrected 2026-12-05 (r3).* Review round 2 (`observability`, at tags:
> Confluent.Kafka v2.16.0, RabbitMQ.Client v7.3.0, amqp091-go v1.17.0,
> kotel v1.7.1, dotnet/runtime v10.0.0) found 4 HIGH, 0 BLOCKING. Changes:
> - MQ-D2, MQ-D3, MQ-D6: .NET Kafka builders subclass the Confluent builders
>   (HIGH-1); MQ-D6 adds a .NET RabbitMQ channel → address registry
>   (MEDIUM-1); MQ-D2/MQ-D3 record that raw publish paths give no span
>   (MEDIUM-6).
> - MQ-D24: .NET `Produce(…, handler)` activity lifecycle across threads
>   (HIGH-2); Confluent.Kafka delivery-report modes (MEDIUM-3); Go deferred
>   confirm on channel close (MEDIUM-2).
> - MQ-D20: the native RabbitMQ injector is replaced by a no-output
>   propagator, unconditionally, on helper-configured factories. The r2 spike
>   is answered (HIGH-3).
> - MQ-D19: A64 task SM2 owns the .NET 1.21 bump (HIGH-4, coordinator
>   decision).
> - MQ-D13: abandon-on-timeout marked (not verified); Python gauge uses a
>   dedicated thread (MEDIUM-4).
> - RMQN re-cited at tag v7.3.0 (MEDIUM-7); LOW items applied in MQ-D4,
>   MQ-D11, MQ-D12, MQ-D21, MQ-D22.
> tasks.md has the disposition per finding.
>
> *Corrected 2026-12-04 (r2).* Review round 1 (`spec-refuter`,
> `observability`, task MX1) and the owner ruling that .NET spans are
> helper-owned changed:
> - MQ-D2: .NET rows rewritten.
> - MQ-D5: no .NET poll filter.
> - MQ-D6: RabbitMQ default templates, anonymous/temporary, server-address
>   sources.
> - MQ-D7: last-wins carriers, .NET baggage.
> - MQ-D8: justification per backend.
> - MQ-D10: no links after start.
> - MQ-D11: AMQP lower-hyphen names, error unwrapping.
> - MQ-D12: Go interception through `Acknowledger`.
> - MQ-D13: helper-owned gauge name, abandon-on-timeout.
> - MQ-D14: exemplar rule, Node.js gap.
> - MQ-D15: key definition.
> - MQ-D16: no upstream scopes.
> - MQ-D17: .NET rows.
> - MQ-D19: the 1.21 bump comes from A64, not the alpha.
> - MQ-D20: replaced — r1's ".NET outbox with upstream suppressed" became
>   ".NET upstream tracing off".
> - MQ-D21: release gates, KRaft environment, deterministic error bytes.
> - MQ-D22: ring, service names, Collector settings, capacity.
> - New MQ-D23 (RabbitMQ clients) and MQ-D24 (send-span end points).
>
> Each changed decision carries its own dated note saying what r1 said.
> tasks.md has the disposition per finding.

Upstream facts were read on 2026-12-04 at the refs below: the research notes
of that day, plus the review round's own reads where marked *review*. Line
numbers belong to those refs. Anything not verified is marked **(not
verified)** and has a task that verifies it before code depends on it. Task
MX1 re-cited the branch refs at release tags (RMQN 2026-12-05, the others
2026-12-07).

Abbreviations:

- **SC45** = `https://github.com/open-telemetry/semantic-conventions/tree/v1.45.0/docs/messaging`
  (`kafka.md`, `rabbitmq.md`, `messaging-spans.md`, `messaging-metrics.md`).
  **REG45** = `…/v1.45.0/docs/registry/attributes/messaging.md`. Every SC45
  line cited here was checked on 2026-12-04.
- **KOTEL** = `twmb/franz-go` tag `plugin/kotel/v1.7.1`, `plugin/kotel/`; **FRANZ** =
  tag `v1.22.4`, `pkg/kgo/`. *Re-cited 2026-12-07 (r4.2):* r1 read `master` @
  `8112c51a2c`; the cited files are identical at the tags.
- **PYC** = `open-telemetry/opentelemetry-python-contrib` tag `v0.67b0`,
  `instrumentation/`; **CKPY** = `confluentinc/confluent-kafka-python` v2.16.2.
- **JSC** = `open-telemetry/opentelemetry-js-contrib` tags
  `instrumentation-kafkajs-v0.35.1` and `instrumentation-amqplib-v0.73.1`,
  `packages/` (*re-cited 2026-12-07, r4.2*: r1 read `main` @ `4e854ee4b0`; the cited
  files are identical at the tags); **KJS** = `tulios/kafkajs` v2.2.4.
- **NETK** = `open-telemetry/opentelemetry-dotnet-contrib` tag
  `Instrumentation.ConfluentKafka-0.6.0-alpha.2`,
  `src/OpenTelemetry.Instrumentation.ConfluentKafka/` (reference only: not
  used, see MQ-D20).
- **RMQN** = `rabbitmq/rabbitmq-dotnet-client` tag **v7.3.0** (`fc008a42fb`),
  `projects/RabbitMQ.Client/` (reference only: native tracing is turned off,
  see MQ-D20). *Re-cited 2026-12-05 (r3):* r1/r2 cited `main` @ `fc517c109b`;
  every RMQN line below is now at the tag (review round 2, MEDIUM-7).
- **CKNET** = `confluentinc/confluent-kafka-dotnet` tag v2.16.0,
  `src/Confluent.Kafka/`; **DNR** = `dotnet/runtime` tag v11.0.0 (*2026-12-07,
  r4.2*: was v10.0.0; OpenTelemetry 1.21 brings DiagnosticSource 11.0.0),
  `src/libraries/System.Diagnostics.DiagnosticSource/src/System/Diagnostics/`.
- **AMQPGO** = `rabbitmq/amqp091-go` tag v1.17.0 (*2026-12-07, r4.2*: `0a1ddb338f`,
  read for r1, is 40 commits after the tag).
- **SGC** = `open-telemetry/opentelemetry-collector-contrib` v0.165.0,
  `connector/servicegraphconnector/`; **TSG** = Tempo metrics-generator
  `modules/generator/processor/servicegraphs/servicegraphs.go`.

## Semantic conventions v1.45 for messaging (reference)

Every messaging span and attribute is **Development**. Only `error.type`,
`server.*` and `network.peer.*` are Stable (SC45/kafka.md:7, and the
IMPORTANT box in rabbitmq.md).

| Item | Rule | Source |
|---|---|---|
| Key renames in v1.45 | `messaging.system` → `messaging.system.name`; `messaging.kafka.*` → `kafka.*`; `messaging.rabbitmq.*` → `rabbitmq.*` | semconv `CHANGELOG.md` v1.45.0 (#4250, #4004); REG45:107-130 (deprecated rows) |
| Operation types and kinds | `send` is PRODUCER when its context is the creation context, else CLIENT; `receive` CLIENT; `process` CONSUMER; `settle` CLIENT | SC45/messaging-spans.md:229-254; kafka.md:181,430,560,679 |
| Span name | `{messaging.operation.name} {destination}`. The destination is the template, else the name when the destination is neither temporary nor anonymous, else `server.address:server.port`. It is omitted when no low-cardinality value exists | SC45/messaging-spans.md:197-227 |
| Producer context | a custom creation context SHOULD NOT be modified; otherwise the Send span's context is injected. The Send span SHOULD link to the injected creation context | SC45/messaging-spans.md:263-282 |
| Consumer context | links to the creation context are the default; no span for prefetched messages until they are forwarded | SC45/messaging-spans.md:298-326 |
| Creation context as parent | only for single messages, and only MAY. It SHOULD be documented and MAY be configurable. It is NOT RECOMMENDED by default inside another span; if done inside a valid ambient context, the ambient context SHOULD be a link. The opt-in example: a child of the creation context, with two links | SC45/messaging-spans.md:334-363 |
| Kafka process attributes | `messaging.consumer.group.name` (cond. required, if applicable), `messaging.destination.name` (topic), `messaging.destination.partition.id`, `kafka.offset`, `kafka.message.key` (string form, or omitted), `kafka.message.tombstone` (only when true), `messaging.client.id`, `kafka.cluster.id` (Recommended), `server.*` | SC45/kafka.md:541-640 (key :636, tombstone :617) |
| Kafka `error.type` examples | `UNKNOWN_TOPIC_OR_PARTITION`, `KAFKA_STORAGE_ERROR`, `NOT_ENOUGH_REPLICAS` | SC45/kafka.md:191 |
| RabbitMQ send destination | `{exchange}:{routing key}`, else the non-empty one, else `amq.default` | SC45/rabbitmq.md:95-99 |
| RabbitMQ receive/process destination | `{exchange}:{routing key}:{queue}`, empty parts omitted, routing key omitted when equal to the queue | SC45/rabbitmq.md:218-223, 344-349 |
| RabbitMQ keys | `rabbitmq.destination.routing_key` (if not empty), `rabbitmq.message.delivery_tag` (receive/process, when available), `messaging.message.id`, `messaging.message.conversation_id`, `messaging.destination.anonymous` / `.temporary` (cond. required when applicable) | SC45/rabbitmq.md:76-87, 205-210, 329-338 |
| RabbitMQ `error.type` examples | `amqp:decode-error`, `amqp:resource-limit-exceeded`, `connection-forced` (lower-hyphen AMQP names) | SC45/rabbitmq.md:77 |
| Settle span | `ack` / `nack` / `settle` CLIENT spans; v1.45 has no settlement attribute for the process span | SC45/rabbitmq.md:419-501; REG45:17-32 |
| Metrics | `messaging.client.operation.duration` (histogram `s`, not for processing); `messaging.client.sent.messages` (counter); `messaging.client.consumed.messages` (counter, once per delivery); `messaging.process.duration` (histogram `s`, MUST for `process`, SHOULD equal the span duration); buckets `[0.005 … 10]` | SC45/messaging-metrics.md:51-66, 172-183, 266-280, 365-380 |
| Metric destination | `messaging.destination.name` only if it is known to be low-cardinality; otherwise `messaging.destination.template` MAY be used | SC45/messaging-metrics.md note [4] (~:116) |
| `error.type` | predictable, low cardinality, with a documented list | SC45/messaging-metrics.md notes (~:88-112) |
| Migration | instrumentations on ≤ v1.24 keep their default and offer `OTEL_SEMCONV_STABILITY_OPT_IN=messaging[/dup]` | SC45/kafka.md:24-51 |

## Upstream instrumentations (reference)

*Note 2026-12-04 (r2):* none of these produces the helper's spans, in any
language. The table explains why (MQ-D2, MQ-D20), and MQ-D17 guards against
the ones a process might also load.

| | Kafka | RabbitMQ |
|---|---|---|
| **Go** | franz-go `kotel`: semconv v1.18 keys; names `<topic> publish/receive/process` (KOTEL/tracer.go:11,226,245,299); a receive span per record at prefetch (:277-309); a process span only through `WithProcessSpan`, as a child of the receive span (:206-227); `LinkSpans()` = link only (:75-79); errors via `SetStatus(Error, err.Error())` + `RecordError` (:264-266 at tag `plugin/kotel/v1.7.1`; r2 cited :266-269 at `master`); non-semconv metrics (meter.go:113-216). The sarama contrib was removed in go-contrib 0.44.0 (2023); confluent-kafka-go needs cgo and has no official instrumentation | amqp091-go has **no** OTel code, go-contrib has no amqp module, and issue #43 is open (AMQPGO). `amqp.Table` = `map[string]any`; string and `[]byte` values are valid (AMQPGO/types.go:414-418) |
| **Python** | contrib `confluent-kafka`: legacy v1.11 keys; a consumer span named `recv`; a `process` span left open until the next `poll()` (PYC/…confluent_kafka/__init__.py:379-430, utils.py:110-137); SDK defaults put the message on the span; no metrics | contrib `pika` / `aio-pika` 0.67b0: ~v1.11 keys; CONSUMER `receive` spans; the producer overwrites any stored context in the headers; `temp_destination=True` on every publish; the blocking `consume()` span ends before processing (PYC/…pika/utils.py:98-135, :176-177, :248-253); SDK defaults put message and stack on the span; no metrics |
| **Node.js** | `@opentelemetry/instrumentation-kafkajs` 0.35.1: pre-v1.45 keys, no consumer group (JSC/instrumentation-kafkajs/src/semconv.ts:23-137); the `eachMessage` process span is a child of the producer, with no link (src/instrumentation.ts:402-461); the status carries the message (:775-806); four semconv metrics on old keys. kafkajs 2.2.4's last release was 2023-02-27 | `@opentelemetry/instrumentation-amqplib` 0.73.1 (0.71.0 on the core's `~0.300` line): old keys, plus `messaging.url` with user and vhost kept (src/utils.ts:68-69,130-210); the consume span ends at ack, not at handler end (src/amqplib.ts:154-191, 666-706); handler exceptions are not recorded (:463-465); a nack = ERROR with description (:672-687); parent **or** link (:404-416); no metrics |
| **.NET** | Confluent.Kafka has no tracing. Contrib ConfluentKafka 0.6.0-alpha.2: v1.45 keys; `error.type` = `Error.Code.ToString()`; `Consume()` → CLIENT `poll` spans; `UseCreationContextAsParent`; key recorded; no `messaging.process.duration`; needs core 1.21.0 (NETK; r1 MQ-D2/MQ-D19). *Review round 1:* the send side does not set partition/offset after ack, and a fire-and-forget failure does not mark the span (spec H1) — **not used** (owner ruling 2026-12-04) | RabbitMQ.Client 7.3.0 has native `ActivitySource`s `RabbitMQ.Client.Publisher`, `.Subscriber`, `.Connection` (RMQN/Impl/RabbitMQActivitySource.cs:55-65): keys still `messaging.system` / `messaging.rabbitmq.*` (:26-35), `messaging.destination.anonymous` emitted (:29), destination in span names by default (ConnectionTracingOptions.cs:55); deliver = child of the publisher **and** a link; exception message and stack on the span; the deliver span cannot carry the queue (issue #2055, not re-checked at the tag: the native spans are unused, so nothing depends on it); no metrics. *Review round 1:* the publish side has no metric path (B2), and native baggage handling is questionable (H6) — native tracing **turned off** (owner ruling 2026-12-04) |

No upstream covers MQ2–MQ18 in any language.

## MQ-D1 — Release in `0.3.0` under ADR-017 and ADR-018 → [ADR-018](../decisions/ADR-018-0.3.0-scope-expansion.md)

**Choice.** The packages ship in `0.3.0` of each language line (ADR-018 R2).
That is ADR-017's "next minor of its own language line": `0.3.0` is not yet
final in any language (Python `0.3.0rc3`, `python/pyproject.toml:7`; Node.js
and .NET are at release candidates).

- **Go**: `ext/otelkafka` and `ext/otelrabbitmq` mirror the core version and
  are first tagged with `go/v0.3.0` (ADR-017 owner ruling 3). Both require the
  core module (MQ-D3), so the core tag comes first, as for `ext/otelsql`.
- **Python**: `[kafka]` and `[rabbitmq]` are extras of the `0.3.0` wheel.
- **Node.js and .NET**: the packages join their lockstep sets. Node.js grows
  by two packages and .NET by two (on top of MongoDB's, ADR-018 R1). That
  changes the exactly-N checks (`nodejs/ci/version.mjs`, `verify-sums`;
  `.github/workflows/ci.yml:658-663, 853-858, 919`: "exactly the five
  StaffOps.OtelHelper* packages").

**Justification.** ADR-017 already decides how a new opt-in ships. ADR-018
(R2) picks `0.3.0` and amends ADR-017 for this release.

**Trade-offs.** `0.3.0` grows late in its cycle, and the final validation
(R14) covers more code.

**When it would be wrong.** The packages are not ready when the rest of
`0.3.0` is. Then they move to the next minor per ADR-017, unchanged.

**Reversal action.** Drop the packages from the `0.3.0` sets (counts, CI
lists, extras), keep the code on the branch, and ship in `0.4.0`. Record it
in CHANGELOG and here. After publication, ADR-017 lists the steps that
cannot be undone (Go tags, npm names, GitHub Releases).

## MQ-D2 — The helper owns the span shape in all four languages

> *Corrected 2026-12-04 (r2, owner ruling on .NET).* r1 used the .NET
> ConfluentKafka alpha contrib, built with `AsInstrumentedProducerBuilder` /
> `AsInstrumentedConsumerBuilder` and `UseCreationContextAsParent=true`. It
> also used the native RabbitMQ.Client 7.3 `Publisher` / `Subscriber`
> sources. r1 normalized both with new rules in the .NET core sanitizer (key
> renames, `deliver` → `process`, exception-detail removal, contrib `poll`
> spans not exported) and kept upstream scopes. The owner then ruled .NET
> helper-owned like the other three, so none of that remains. With no
> sanitizer rules, review finding M7 (core scope growth) is moot.

**Choice.** Per language and system (R3, R6, the .NET ruling):

| | Client | Upstream | What the helper writes |
|---|---|---|---|
| Go Kafka | franz-go (`github.com/twmb/franz-go/pkg/kgo`) | none; own `kgo` hooks (`HookProduceRecordBuffered` / `HookProduceRecordUnbuffered`); no `kotel` dependency | send span from `Record.Context`, header carrier, process wrapper, outbox, links, failure, metrics |
| Go RabbitMQ | amqp091-go ≥ v1.17.0 | none (none exists) | `Dial` / `DialConfig` wrappers (configured address, MQ-D6), `Publish` over `Channel.PublishWithContext` and `PublishWithDeferredConfirm` over `PublishWithDeferredConfirmWithContext` (AMQPGO/channel.go:1914,1984, *review* M3), `Consume` wrapper (queue per consumer tag, wrapped `Acknowledger`), process wrapper, settlement, gauge |
| Python Kafka | confluent-kafka (a C extension: instances cannot be patched) | none; contrib not used | producer factory/proxy built from the producer configuration (MQ-D24: chains `on_delivery`), consumer proxy (group and bootstrap known), `process()` context manager / decorator |
| Python RabbitMQ | pika (blocking and select connections) and aio-pika | none; contrib not used | own patches of `basic_publish` (pika) and `Exchange.publish` (aio-pika); an automatic process span around callbacks registered with `basic_consume` / `Queue.consume` (the queue is known from the call); `process()` for the blocking `consume()` generator and `queue.iterator()` |
| Node.js Kafka | kafkajs 2.x | none; own `InstrumentationBase` patching the `Kafka` constructor (to capture `brokers`, *review* M2), `Kafka.prototype.producer` / `consumer` | send spans for `send()` / `sendBatch()`, an automatic process span for `eachMessage`, `withProcessSpan()` for `eachBatch` users, outbox, links, failure, metrics |
| Node.js RabbitMQ | amqplib 2.x | none; own `InstrumentationBase` patching `connect`, `Channel.publish` / `sendToQueue` / `consume` / `nack` / `reject` / `nackAll`, `ConfirmChannel.publish` | the process span ends when the handler settles (not at ack); handler errors recorded; settlement interception; gauge |
| .NET Kafka | Confluent.Kafka 2.x | none: the contrib is **not** referenced | builder **subclasses** `OtelHelperProducerBuilder<K,V>(ProducerConfig, KafkaOptions?)` and `OtelHelperConsumerBuilder<K,V>(ConsumerConfig, KafkaOptions?)`, whose `Build()` returns decorators. They subclass because `ProducerBuilder.Config` / `ConsumerBuilder.Config` are `internal protected` (CKNET/ProducerBuilder.cs:65, ConsumerBuilder.cs:32), so an extension method cannot read `bootstrap.servers`, `client.id`, `group.id` or `dotnet.producer.enable.delivery.reports`, and `IConsumer` exposes no group id. The contrib does the same (NETK/InstrumentedProducerBuilder.cs:13,44). r2 proposed `BuildWithOtelHelper` extensions (review round 2, HIGH-1). The producer decorator starts the send span, injects into a copy of the headers, and covers `ProduceAsync` (until the delivery result) and `Produce(…, handler)` (the handler wrapped: partition/offset after ack, ERROR on a failed report; *review* H1). `ProcessAsync(consumeResult, handler)` gives the process span. Metrics, outbox, links, record |
| .NET RabbitMQ | RabbitMQ.Client ≥ 7.3.0 | none: the native sources are **not** subscribed, and their propagation is kept off (MQ-D20) | `factory.UseOtelHelper()` and `connection.CreateOtelHelperChannelAsync(...)` (MQ-D20, MQ-D6). `IChannel` extensions `PublishAsync(...)` (send span, copied headers with the OTel propagator and `Baggage.Current`, publisher confirms when the channel tracks them; *review* B2/H6). A consumer decorator `OtelHelperAsyncConsumer(inner, queue)` gives the process span around `HandleBasicDeliverAsync`, plus the R8 attribute, metric and record. `NackAsync` / `RejectAsync` extensions, outbox, links, gauge |

**Paths that give no span** (*added 2026-12-05, r3, review round 2
MEDIUM-6*). Send spans are automatic only where the helper can hook the
client:
- Go Kafka: a `kgo.Client` built with `ClientOpts()`.
- Python Kafka: a producer from `kafka_producer` / `instrument_producer`.
- Python RabbitMQ and both Node.js packages: automatic once instrumented.

Calls that bypass the helper give **no send span and no propagation**:
- Go `Channel.PublishWithContext` called directly, instead of
  `otelrabbitmq.Publish`;
- a raw confluent-kafka `Producer`;
- .NET `IChannel.BasicPublishAsync` called directly, instead of the
  `PublishAsync` extension;
- `ProduceAsync` on a producer built without the helper's builder.

This is recorded in MQ19 and in each README.

**Justification.** Every upstream emits an older key generation, a different
process-span parent, error text on the span, and no metrics or non-semconv
ones (reference table). Fixing them costs more than owning the span, and
owning it is what R3 asks. The .NET ruling makes the shape, scope and
failure path the same code design in the four languages: no alpha
dependency, no sanitizer rules, and no exceptions in MQ2/MQ9/MQ16.

**Trade-offs.** Eight helper-owned instrumentations to maintain. The .NET
packages give up the contrib's future fixes. Apps that already wire
RabbitMQ.Client tracing see it disappear when they adopt the helper
(documented; MQ-D17 warns).

**When it would be wrong.** An upstream reaches v1.45 keys with the R4 shape
and ADR-014 errors, and it is cheaper to wrap than to own.

**Reversal action.** For that package, replace the helper's span creation by
a wrapper over the upstream. Keep the entry points and the parity cases, and
record attribute changes in CHANGELOG.

**Alternatives.**
- Wrap and normalize every upstream (the SQL/Redis pattern): rejected. The
  process-span boundary (Python blocking `consume()`, Node.js ack-ended
  spans) cannot be fixed by attribute rules.
- The .NET upstreams (r1): superseded by the owner ruling.

## MQ-D3 — Package names, layout and entry points

> **Corrected 2026-12-12 (MX11 review M3).** The messaging scopes of the two .NET packages have one shape, so an
> application moves between them without surprises: `KafkaMessaging` and `RabbitMQMessaging` both have
> `IReadOnlyDictionary<string, string> StoreContext()`, `IDisposable BeginOutbox(IReadOnlyDictionary<string, string>?
> stored)` (null is a map without a trace context: the same fallback and diagnostics line as an empty map; RabbitMQ threw
> `ArgumentNullException` before) and `BeginSendLinks(IEnumerable<ActivityLink>? links)` plus a
> `BeginSendLinks(params ActivityLink[]? links)` overload (null adds no link; RabbitMQ had only the `params` form, which
> threw on null, and returned `Dictionary` from `StoreContext`). The MX12 note above lists the earlier RabbitMQ shapes.

> **Corrected 2026-12-12 (MX12).** .NET RabbitMQ, final names (`StaffOps.OtelHelper.RabbitMQ`, namespace of the same
> name). Range `RabbitMQ.Client [7.3.0,8.0.0)`: 7.3.0 is the only 7.3 release on nuget.org (index read 2026-12-12),
> the first with `ConnectionTracingOptions.Propagator` and `PublishReturnException.ReplyCode`; no advisory on 7.x or
> on its net8.0 dependencies; the cap is the next major (it can change `IChannel`). Entry points (extension methods of
> `OtelRabbitMQExtensions` unless named): `AddOtelHelperRabbitMQ(Action<RabbitMQOptions>?)` (`LinkOnly`,
> process-wide, the last call wins); `ConnectionFactory.UseOtelHelper()`; `IConnection.CreateOtelHelperChannelAsync(options?,
> ct)`; `IChannel.WithServerAddress(host, port)`; `IChannel.PublishAsync(exchange, routingKey, mandatory, properties?,
> body, ct)` and `PublishAsync(exchange, routingKey, body, ct)`; `IChannel.ProcessAsync(RabbitMQDelivery, Func<CancellationToken,
> Task>, RabbitMQProcessOptions?, ct)` (`RabbitMQDelivery.FromGet` / `FromDeliver`; options `Queue`, `LinkOnly`, `Links`,
> `Template`, `Anonymous`, `Temporary`); `OtelHelperAsyncConsumer(inner, queue, options?)`; `IChannel.NackAsync` /
> `RejectAsync`; `RabbitMQMessaging.StoreContext()`, `BeginOutbox(stored)`, `BeginSendLinks(params ActivityLink[])`,
> `BeginSendTemplate(template)` (disposable scopes on `AsyncLocal`); `RabbitMQQueueDepth.Register(connection,
> virtualHost, queues, timeout?)` → `Unregister()` / `Dispose()`. The table's `MessagingContext` / `Outbox` /
> `SendLinks` and `AddOtelHelperRabbitMQQueueDepth` names are not used: the scope types carry the system so an
> application that also uses the Kafka package has no ambiguous type (CS0104; the same choice as MX11's
> `KafkaMessaging.*`, `KafkaOptions.LinkOnly` and `KafkaProcessOptions.LinkOnly`: here `RabbitMQMessaging.*`,
> `RabbitMQOptions.LinkOnly` and `RabbitMQProcessOptions.LinkOnly`, the casing of the package name), and the gauge needs the application's
> `IConnection` and virtual host, which a service-collection method does not have (an `IConnection` exposes no virtual
> host, so the application passes its factory's `VirtualHost`).

> **Corrected 2026-12-12 (MX11).** .NET Kafka, final names (`StaffOps.OtelHelper.Kafka`): `AddOtelHelperKafka()`
> (adds the scope to `TelemetryOptions.AdditionalActivitySources` / `AdditionalMeters` and starts the MQ-D17 guard;
> configures no client), `new OtelHelperProducerBuilder<K,V>(config, KafkaOptions?)` and
> `new OtelHelperConsumerBuilder<K,V>(config, KafkaOptions?)` (their `Build()` returns the decorator),
> `consumer.ProcessAsync(result, (result, ct) => …, KafkaProcessOptions?, ct)` and the synchronous
> `consumer.Process(result, result => …, KafkaProcessOptions?)` (extensions on `IConsumer<K,V>`; a consumer the helper
> did not build gives no group, client id or `server.*`, as Python without a consumer), `KafkaMessaging.ProcessAsync` /
> `Process` (no consumer), `KafkaMessaging.StoreContext()`, `using (KafkaMessaging.BeginOutbox(stored))` and
> `using (KafkaMessaging.BeginSendLinks(links))` (`ActivityLink` items). The table's `MessagingContext.Store()`,
> `Outbox.Begin`, `SendLinks.Begin` are not used: the Kafka and RabbitMQ packages would then both define those simple
> names, ambiguous in an application that imports both namespaces. `KafkaOptions { RecordMessageKey, LinkOnly,
> DestinationTemplate }` (`DestinationTemplate` is a function of the topic, as Go, Python and Node.js; MQ-D8's
> `MessagingOptions.LinkOnly` is `KafkaOptions.LinkOnly`, overridden per call by `KafkaProcessOptions.LinkOnly`, which
> also carries the extra links). Range `Confluent.Kafka [2.11.0,3.0.0)`: floor 2.11.0, the first client whose bundled
> librdkafka (2.11.0) runs a group consumer without JoinGroup v0, which Apache Kafka 4.0 removed (librdkafka CHANGELOG
> 2.11.0, #5131; the same reason as Python's floor); no NuGet advisory on any `Confluent.Kafka` or `librdkafka.redist`
> version (registration API, 2026-12-12); cap below 3 because `4.4.0-*` pre-releases exist and the decorators
> implement `IProducer` / `IConsumer`, whose members a major can change (`IProducer.cs` is identical at v2.11.0 and
> v2.16.0, `IConsumer.cs` and `IClient.cs` differ in comments only). Tests and the parity driver run on the floor;
> the second .NET leg sets `ConfluentKafkaVersion=2.16.0`.

> **Corrected 2026-12-12 (MX9, review M4, L9).** The kafkajs range 2.0 to 2.2 is proved this way: the
> package's unit, broker and parity tests run on 2.2.4; `nodejs/ci/api-range-install.sh` installs the packed
> package next to kafkajs 2.2, then 2.0.0 and 2.1.0, and checks that the `Kafka` class and
> `Kafka.prototype.producer` / `consumer` are wrapped on each (the send / run paths are not run there; their
> source is identical in the three tarballs). `withProcessSpan()` throws a `TypeError` for a payload that is not
> an object (R8), as for `fn` and the options.

> **Corrected 2026-12-12 (MX10, review H2).** The Node.js RabbitMQ floor is **2.2.1**, not 2.0: the range is 2.2.1
> to 2.4 (`FLOOR` / `CEILING` in `src/internal/version.ts`, a patch-level check). The package gives every
> confirm-channel publish its own callback, and in amqplib 2.0.0 to 2.2.0 a channel close kept only the slots without a
> callback (`unconfirmed.filter((cb) => cb === false)`, 2.0.1 / 2.2.0 `lib/channel.js`), so the application's
> `waitForConfirms()` resolved as a success after a close; 2.2.1 remembers lost confirms (`closedWithUnconfirmed`,
> CHANGELOG v2.2.1). Tested: unit, broker and parity tests on 2.4.4; `ci/api-range-install.sh` checks every patch point
> is wrapped on 2.2.1 (the fakes' `Channel.prototype.acceptReply` exists only from 2.4). The "2.0 to 2.4" of the note
> below is superseded.

> **Corrected 2026-12-12 (MX10).** Node.js RabbitMQ, final names (`@staffops/otel-helper-rabbitmq`). amqplib 2.x
> is right: its current line is 2.x (2.4.4, 2026-12-11; 1.x and 0.10.x are older lines, read at the npm registry
> 2026-12-12). Supported range **2.0 to 2.4** (`SUPPORTED` in `src/internal/version.ts`): the patch points have the
> same shape in 2.0.1 and 2.4.4 (read from the tarballs); outside it one diagnostics line and nothing patched. amqplib
> is the application's dependency (the workspace root pins `amqplib ~2.4.4` for the tests). Entry points:
> `rabbitmqInstrumentation({ linkOnly? })` for `setup({ instrumentations })`; `withProcessSpan(message, fn, { queue,
> linkOnly, links, template, anonymous, temporary })`; `storeContext()`, `withOutbox(stored, fn)`,
> `withSendLinks(links, fn)`, `withSendTemplate(template, fn)` (Python `send_template`, Go
> `WithDestinationTemplate`); `registerQueueDepth(connection, queues, { timeoutMs, meterProvider })` →
> `{ unregister() }`. Patch points: `lib/connect.js` `connect` (the address), `lib/connection.js`
> `Connection.prototype.open` (the vhost, gauge only) / `toClosed`, `lib/channel.js` `Channel.prototype.accept` /
> `toClosed` (the close reason of a lost confirm), and in `lib/channel_model.js` and `lib/callback_model.js` (both
> APIs) `Channel.prototype` `publish` (`sendToQueue` calls it), `consume`, `get`, `nack`, `nackAll`, `reject`,
> `assertQueue`, and `ConfirmChannel.prototype.publish`; the API entries `connect` of the main module and of
> `callback_api.js` record the address for an amqplib loaded before `setup()` (it holds `lib/connect.js` unpatched).
> A publish made under `suppressTracing()` gets no span, no header and no point (`@opentelemetry/core`'s key, read
> without depending on it); the parity runner uses it for its step 1.

> **Corrected 2026-12-12 (MX9).** Node.js Kafka, final names (`@staffops/otel-helper-kafka`):
> `kafkaInstrumentation({ recordMessageKey?, linkOnly?, destinationTemplate? })` (`destinationTemplate` is a
> function of the topic, as Go and Python; one shared instrumentation per process, the last call's options apply;
> invalid values throw, R8), `withProcessSpan(payload, fn, { consumer?, linkOnly?, links? })` (`payload` is the
> kafkajs `{ topic, partition, message }`; `fn` gets the span; without `consumer` the span has no group, client
> id or `server.*`, as Python without a consumer), `storeContext()`, `withOutbox(stored, fn)`,
> `withSendLinks(links, fn)` (an API `Link` or a bare `SpanContext` per item). The supported kafkajs range is
> 2.0 to 2.2: the patch points have the same shape in the 2.0.0, 2.1.0 and 2.2.4 tarballs (read 2026-12-12); a
> pre-release or another version gets one diagnostics line and no patch. No `serverAddress` option (Go's
> `WithServerAddress` has no Node.js counterpart): a client built with a `brokers` function has no `server.*`.

> **Corrected 2026-12-12 (MX8).** Python RabbitMQ, final names and range. The extra is
> `rabbitmq = ["pika>=1.3,<1.6"]`, not `<2`: the cap is the newest tested minor, as `[mongo]`
> (`SUPPORTED_PIKA = ((1, 3), (1, 5))`; aio-pika `SUPPORTED_AIO_PIKA = ((9, 4), (10, 2))`, checked when
> `instrument_rabbitmq()` runs; aio-pika 10.x needs Python 3.11, so 3.10 resolves 9.6). The floors are the oldest
> minors whose patch points were read for MX8 (pika 1.3.0 = 1.3.2 at those points; aio-pika 9.4.0, aiormq 6.8)
> and that the lower CI legs install. Entry points of `staffops_otel_helper.ext.rabbitmq`:
> `instrument_rabbitmq(*, link_only=False, tracer_provider=None, meter_provider=None) -> bool` (True when at
> least one client is patched); `process(*delivery, queue=None, link_only=None, links=(), template=None,
> anonymous=False, temporary=False)`, a `with` / `async with` scope for an aio-pika `IncomingMessage` or a pika
> `channel, method, properties[, body]`; `@processor(...)`; `nack(target, delivery_tag=None, *, multiple,
> requeue)` / `reject(...)` (a pika channel and tag, or an aio-pika message: then a coroutine);
> `store_context()`, `outbox(stored)`, `send_links(*links)` and `send_template(template)` (the per-scope send
> template that Go gives per call with `WithDestinationTemplate`); `register_queue_depth(parameters, queues, *,
> timeout=2.0, meter_provider=None) -> QueueDepth` (`.unregister()`), `parameters` being pika connection
> parameters or an `amqp://` URL.

> **Corrected 2026-12-12 (MX7).** Python Kafka, final names (`staffops_otel_helper.ext.kafka`):
> `kafka_producer(conf, *, record_message_key=False, destination_template=None, tracer_provider=None,
> meter_provider=None)` and `instrument_producer(producer, conf, ...)` return a `KafkaProducer` proxy (every other
> attribute is the producer's; `.wrapped` is the producer); `kafka_consumer(conf, *, ..., link_only=False)` and
> `instrument_consumer(consumer, conf, ...)` return a `KafkaConsumer` proxy. The process span is
> `with consumer.process(msg, *, link_only=None, links=()):` (the consumer gives the group, client id, address,
> key option and template), or `process(msg, consumer=None, ...)` and the decorator `processor(consumer=None, ...)`
> (sync or `async`); without a consumer the span has no group, client id or `server.*`. `destination_template` is
> a function of the topic (as Go), not a string. Outbox and links: `store_context()`, `with outbox(stored):`,
> `with send_links(*links):` (`Link` or `SpanContext` items). The installed confluent-kafka must be `>= 2.11, < 3`,
> else nothing is wrapped and one diagnostics line says why. Floor **2.11**: the first release whose bundled
> librdkafka (2.11.0) runs a group consumer without JoinGroup v0, which Apache Kafka 4.0 removed (librdkafka
> CHANGELOG 2.11.0, #5131); the CI broker is Kafka 4.4.0, and 2.11.0 has cp310-cp313 wheels. The lower CI legs pin
> 2.11.0 (`python/ci/lower.txt`), the latest legs take the newest release below 3.

> **Corrected 2026-12-12 (MX6).** Go RabbitMQ, final names: `otelrabbitmq.Dial(url, opts...)` and
> `DialConfig(url, cfg, opts...)` return `(*amqp.Connection, *Instrumentation, error)`, and
> `New(opts...) (*Instrumentation, error)` serves a connection made otherwise (`WithServerAddress(host,
> port)`). `Publish`, `PublishWithDeferredConfirm` (it returns the library's `*amqp.DeferredConfirmation`),
> `Process(ctx, d, fn, opts...)` and `RegisterQueueDepth(conn, queues, opts...) (*QueueDepth, error)` are
> methods of `*Instrumentation`: an `*amqp.Channel` exposes no connection, so the address, tracer and meter
> come from it. Package functions: `Consume(ch, queue, consumer, autoAck, exclusive, noLocal, noWait, args,
> opts...)`, `Nack(ctx, d, multiple, requeue)`, `Reject(ctx, d, requeue)`, `StoreContext`, `WithOutbox`,
> `WithSendLinks`. Options: `WithTracerProvider`, `WithMeterProvider`, `WithConfirmTimeout`, `WithLinkOnly`
> (per instrumentation); per call `LinkOnly()`, `WithLinks(...)`, `WithDestinationTemplate(string)`,
> `WithQueue(name)` (a delivery that did not come through `Consume`) and
> `WithQueueFlags(QueueFlags{Anonymous, Temporary})`; `WithQueueDepthTimeout(d)` for the gauge. The module
> is on the otel v1.48.0 line, as `ext/otelkafka`.

> **Corrected 2026-12-12 (MX5).** Go Kafka, final names: `otelkafka.New(opts...) (*Kafka, error)` (an
> invalid option value is an error, R8), one `*Kafka` per `kgo.Client`, `k.ClientOpts()` for
> `kgo.NewClient`, and `Process` is a method, `k.Process(ctx, rec, fn, opts...)`, because the process span
> takes the client's group, client id and address. Per-call options `LinkOnly()` and `WithLinks(...)`;
> per-instrumentation `WithLinkOnly()`, `WithMessageKey()`, `WithDestinationTemplate(func(topic) string)`,
> `WithServerAddress(host, port)`, `WithTracerProvider`, `WithMeterProvider`. Outbox and send links are
> package functions (`StoreContext`, `WithOutbox`, `WithSendLinks`). The module is on the otel v1.48.0
> line (as `ext/otelmongo`), not v1.47.0.

**Choice.**

| Language | Kafka | RabbitMQ | Layout |
|---|---|---|---|
| Go | `go/ext/otelkafka` | `go/ext/otelrabbitmq` | Own `go.mod` (`go 1.26.0`, otel v1.47.0 line, as `go/ext/otelredis/go.mod`). `require` the core module with `replace => ../..`, for the D15 channel (`go/failure.go:66,129`) and `internal/exclog`, as `ext/otelsql` does |
| Python | extra `kafka = ["confluent-kafka>=<floor>,<3"]`, `staffops_otel_helper/ext/kafka.py` | extra `rabbitmq = ["pika>=<floor>,<2"]`, `staffops_otel_helper/ext/rabbitmq.py`. aio-pika is supported when the application installs it; its range is checked at instrument time | Extras next to `aws`/`redis`/`sql` (`python/pyproject.toml:36-39`), **not in `all`**. Loggers `staffops_otel_helper.ext.kafka` / `.rabbitmq` |
| Node.js | `nodejs/packages/otel-helper-kafka` → `@staffops/otel-helper-kafka` | `nodejs/packages/otel-helper-rabbitmq` → `@staffops/otel-helper-rabbitmq` | As `otel-helper-redis` (`package.json`: exact core peer, `@opentelemetry/instrumentation ~0.300.0`, c8 90 % gate) |
| .NET | `dotnet/StaffOps.OtelHelper.Kafka` | `dotnet/StaffOps.OtelHelper.RabbitMQ` | As `StaffOps.OtelHelper.Redis` (`net10.0`, `ProjectReference` to the core). Package references: `Confluent.Kafka` / `RabbitMQ.Client` only |

Entry points. These are indicative; the implementing task records the final
names here.

*Added 2026-12-07 (r4, MEDIUM-C), .NET RabbitMQ:*
- `AddOtelHelperRabbitMQ()` adds the package's source and meter through the
  `TelemetryOptions` lists (as `AddOtelHelperSql` does), stores the options
  and starts the MQ-D17 guard. It reaches **no** `ConnectionFactory`,
  connection or channel, whether or not they are registered in the container.
- `ConnectionFactory UseOtelHelper(this ConnectionFactory factory)` is what
  makes a factory "helper-configured" (MQ-D20).
- `Task<IChannel> CreateOtelHelperChannelAsync(this IConnection connection,
  CreateChannelOptions? options = null, CancellationToken ct = default)`
  creates the channel and records its address (MQ-D6). It cannot be called
  `CreateChannelAsync`: C# prefers the instance method of that name
  (RMQN/IConnection.cs:272), so the extension would never run.

| Capability | Go | Python | Node.js | .NET |
|---|---|---|---|---|
| Enable | Kafka: `otelkafka.New(opts...)` → `ClientOpts()` (hooks) for `kgo.NewClient`, configured with `WithSeedBrokers`-equivalent bootstrap. RabbitMQ: `otelrabbitmq.Dial(url, opts...)` / `DialConfig`, or `New(WithServerAddress(host, port))` for an existing connection | `kafka_producer(conf)` / `instrument_producer(p, conf)`; `kafka_consumer(conf)` / `instrument_consumer(c, conf)`; `instrument_rabbitmq()` | `kafkaInstrumentation()` / `rabbitmqInstrumentation()` passed to `setup({instrumentations})` | `AddOtelHelperKafka()` / `AddOtelHelperRabbitMQ()` on `IServiceCollection`; Kafka: `new OtelHelperProducerBuilder<K,V>(config)` / `new OtelHelperConsumerBuilder<K,V>(config)`; RabbitMQ: `factory.UseOtelHelper()` before the first connection, `connection.CreateOtelHelperChannelAsync(options?, ct)`, and `PublishAsync` of MQ-D2 |
| Send | automatic (hooks) / `Publish`, `PublishWithDeferredConfirm` (a raw `PublishWithContext` gives no span) | automatic (proxy / patch; a raw confluent-kafka producer gives no span) | automatic (patch) | decorator / `PublishAsync` extension (a raw `BasicPublishAsync` gives no span) |
| Process | `Process(ctx, rec, fn, opts...)` / `Process(ctx, d, fn, opts...)` | `with process(msg, ...)` or `@processor` | automatic for `eachMessage` and `channel.consume`; `withProcessSpan(msg, fn, opts)` | `ProcessAsync(...)`; RabbitMQ consumer decorator |
| Outbox | `StoreContext(ctx)`, `WithOutbox(ctx, stored)` | `store_context()`, `with outbox(stored):` | `storeContext()`, `withOutbox(stored, fn)` | `MessagingContext.Store()`, `using (Outbox.Begin(stored))` |
| Send links | `WithSendLinks(ctx, links...)` | `with send_links(*links):` | `withSendLinks(links, fn)` | `using (SendLinks.Begin(links))` |
| Settlement (RabbitMQ) | intercepted via the wrapped `Acknowledger` (MQ-D12); `Nack` / `Reject` helpers too | `nack(...)`, `reject(...)`; pika `basic_nack` / `basic_reject` and aio-pika `nack()` / `reject()` intercepted | `channel.nack` / `reject` / `nackAll` intercepted | `NackAsync` / `RejectAsync` extensions |
| DLQ gauge | `RegisterQueueDepth(conn, queues, opts...)` | `register_queue_depth(params, queues, ...)` | `registerQueueDepth(connection, queues, opts)` | `AddOtelHelperRabbitMQQueueDepth(queues, ...)` |

Python floors are the oldest client minor that the CI legs test. Task
MX7/MX8 sets them; no number is invented here. The Python packages carry no
contrib dependency, so they install and run on every CI leg, the lower leg
included (`python/ci/lower.txt:3-12` pins the SDK at 1.42; the keys are local
constants, MQ-D4).

**Justification.** The names follow ADR-011 and the brief. `rabbitmq`, not
`amqp`, because AMQP 1.0 is out of scope and the semconv system is
`rabbitmq`. The extras stay out of `all`: today `all` means "every contrib
instrumentation" and is installed on every CI leg (`ci.yml:266`); putting a
native Kafka client into it changes what `all` installs for every user.

**Trade-offs.** Two more extras to name. aio-pika users install aio-pika
themselves. The Go modules depend on the core, so the core tag comes first.

**When it would be wrong.** Users expect `[all]` to cover messaging, or a
second Kafka client per language is needed (then a package per client).

**Reversal action.** Add the extras to `all` (a minor), or split a package
per client with the same API. Rename only with a deprecation re-export
(ADR-011 pattern).

**Alternatives.**
- One `messaging` package per language covering both systems: rejected. A
  Kafka user would install AMQP code, and the versions of two clients would
  be coupled.
- `otelamqp` for Go: rejected, for name parity with the other three.

## MQ-D4 — Semconv v1.45 keys only, no legacy mode

> **Corrected 2026-12-12 (MX5).** "Go's otel v1.47.0 ships semconv only up to v1.43.0" is out of date
> for Go: the ext modules are on otel v1.48.0, which ships `go.opentelemetry.io/otel/semconv/v1.45.0`
> (with `messagingconv`), already used by `ext/otelmongo`. `go/ext/otelkafka` uses its keys, schema URL
> and the four `messagingconv` instruments, and a test pins the key strings, so no local constants are
> needed in Go. Python and Node.js keep local constants as chosen.

**Choice.** The packages emit v1.45 keys only (R10), with the schema URL
`https://opentelemetry.io/schemas/1.45.0`. The `OTEL_SEMCONV_STABILITY_OPT_IN`
values `messaging` and `messaging/dup` change nothing: no older key is ever
emitted, in any mode. The keys are string constants local to each package,
with a test that compares them against the v1.45 registry list. That avoids
depending on a semconv library version: the Python lower leg pins
`opentelemetry-semantic-conventions==0.63b0` (`python/ci/lower.txt`), and
Go's otel v1.47.0 ships semconv only up to `v1.43.0` (`specs/semconv-v1.45/design.md:47`).

Note (*added 2026-12-05, r3, LOW*): the variable is shared by every
helper package. `messaging/dup` changes nothing here, but other packages can
read it: AWS SQS/SNS spans follow A64's rule for their `messaging.*` keys
(`specs/semconv-v1.45/`). The READMEs say that the value is ignored by the
Kafka and RabbitMQ packages only.

**Justification.** SC45/kafka.md:24-51 asks instrumentations that already
emitted ≤ v1.24 keys to keep a default and offer the variable. These
packages emitted nothing before, so they have no users to migrate.

**Trade-offs.** Dashboards built for older upstream keys (`messaging.system`)
see nothing from these packages.

**When it would be wrong.** A consumer needs the older keys from these
packages, or semconv v1.46+ renames the messaging keys again before they are
stable.

**Reversal action.** Add a `messaging/dup` mode that emits the v1.44 keys
alongside (an additive minor). For a newer semconv, follow it in the four
languages in one release, with a CHANGELOG migration note.

**Alternatives.** v1.44 keys: rejected by R10.

## MQ-D5 — Span set: send and process only

> **Corrected 2026-12-14 (MX14, owner ruling).** The send span's name for the default exchange changes: see the MQ-D6
> note of the same date (`publish {routing key}`, except `amq.gen-`, `amq.rabbitmq.reply-to` and an empty key).

> **Corrected 2026-12-12 (MX9).** kafkajs, as implemented: a `send()` / `sendBatch()` of one message is the
> span of that record (partition and offset after the ack, tombstone, key option); a call of several messages is
> one span with `messaging.batch.message_count` and no partition, offset, tombstone or key; a `sendBatch()` over
> several topics is named `send` with no `messaging.destination.name` (no single destination, MQ-D6), and its
> metric points have no destination key. `messaging.client.sent.messages` adds the call's message count. The
> sends of a `transaction()` are covered too.

> *Corrected 2026-12-04 (r2, .NET ruling).* r1 had the .NET core sanitizer
> clear the `Recorded` flag of the ConfluentKafka contrib's `poll` spans,
> with a fallback. That is moot: the contrib is not used.

**Choice.** The helper creates:
- a send span per publish/produce call;
- a process span per message given to a process wrapper.

It creates no create spans (single messages: SC45/messaging-spans.md:280-282),
no receive spans for pull clients, and no settle spans.

A kafkajs `sendBatch` / `send` with several messages is one send span, with
`messaging.batch.message_count` when greater than one. Every message gets the
same injected context. The parity cases use single messages.

**Justification.** The lab processes one message at a time. Settle spans
would double the span count per message, for a signal R8 asks to be an
attribute.

**Trade-offs.** The time between poll and process is invisible. A pull loop
that does not use the process wrapper produces no consumer telemetry. A
multi-message kafkajs send gives a batch span where the other languages give
one span per call: a recorded difference (MQ19).

**When it would be wrong.** Consumers need poll latency or settle failures
from traces.

**Reversal action.** Add receive (CLIENT) and settle spans behind an option,
in the four languages.

**Alternatives.**
- Receive spans everywhere: rejected (no lab need, parity cost).
- kotel-style per-record receive spans at prefetch: rejected by
  SC45/messaging-spans.md:305-307.

## MQ-D6 — Span names, destinations and server attributes

> **Corrected 2026-12-14 (MX14, owner ruling).** A RabbitMQ publish to the default exchange uses the routing key, which
> is the target queue, as its destination template: span name `publish {routing key}`, `messaging.destination.template`
> and the metric destination. Exceptions keep `amq.default`: a routing key starting with `amq.gen-` (a server-named
> queue), one starting with `amq.rabbitmq.reply-to` (direct reply-to), and an empty routing key. An application template
> still wins. This amends Q3 (default template "the exchange for send"). Go `sendTemplate`
> (`go/ext/otelrabbitmq/telemetry.go`), .NET `RabbitMQTelemetry.SendTemplate`; parity cases
> `amqp.default_exchange_queue_template`, `amqp.anonymous_queue_default_exchange`, and the corrected
> `amqp.destination_template_default` and `amqp.confirm_nack_broker_nack`.

> **Corrected 2026-12-14 (MX14, review H1).** The process destination drops the routing key only when it equals the
> queue part actually emitted, not the queue: for an anonymous or temporary queue the queue part is dropped, so the
> routing key stays. The RPC-reply pattern (default exchange, routing key = a server-named reply queue) now gives
> `messaging.destination.name = amq.gen-…` instead of no name (required by SC45/rabbitmq.md:324); the span name stays
> `process` and the points carry `amq.default`. Go `processDestination(exchange, key, queuePart)`, .NET
> `ProcessDestination(exchange, routingKey, queuePart)`. *Go review L4:* `Consume(ch, "")` (the queue last declared on
> the channel, server-named) marks its deliveries anonymous, as Python and Node.js do. *Go review L5:*
> `WithDestinationTemplate("")` is an invalid value: the call given it returns an error and does nothing (R8), as the
> other languages reject an empty template.

> **Corrected 2026-12-12 (MX12).** .NET RabbitMQ, as implemented: the registry is a `ConditionalWeakTable<IChannel,
> ChannelState>` (address and active process spans); `CreateOtelHelperChannelAsync` reads `IConnection.Endpoint` after
> `CreateChannelAsync` returns (`HostName` with IPv6 brackets dropped, `Port` resolved by RabbitMQ.Client: 5672, 5671
> with TLS); RabbitMQ.Client keeps the same `IChannel` object across an automatic recovery, so the entry survives it.
> The queue of a process span is `RabbitMQProcessOptions.Queue`, which `OtelHelperAsyncConsumer` sets from its
> constructor; anonymous from `Anonymous` or an `amq.gen-` name, temporary from `Temporary` (no declare is
> intercepted: `IChannel` is not wrapped, MQ-D12). A raw `BasicGetAsync` delivery needs `Queue`.

> **Corrected 2026-12-12 (MX11).** .NET Kafka's configured address, as implemented: the first entry of
> `bootstrap.servers` (else `metadata.broker.list`) of the configuration held by the builder subclass, read as
> librdkafka reads it (`[proto://]host[:port]`, an IPv6 host in brackets, port 9092 when absent, anything up to a last
> `@` dropped, so userinfo never becomes `server.address`); `server.port` is always set with it. `messaging.client.id`
> is the configuration's `client.id` (never librdkafka's default `rdkafka`), `messaging.consumer.group.name` its
> `group.id`; the last value of a repeated key wins, as the client reads a dictionary.

> **Corrected 2026-12-12 (MX10).** Node.js RabbitMQ, where the address and the queue come from:
> - `server.address` / `server.port`: the host and port of the URL string or object given to amqplib's `connect()`,
>   read as `lib/connect.js` reads it (IPv6 brackets dropped; 5672, 5671 for `amqps`; `amqp://localhost` when none),
>   recorded on the `Connection` the open callback receives. An amqplib loaded before `setup()` is covered through
>   the API entries' `connect`; a recovering connection opened through such an amqplib has no `server.*` (recorded).
> - the queue of a process span: `withProcessSpan(…, { queue })`, else the queue of the `consume` or `get` that
>   delivered the message (kept per message object, not per consumer tag: tags are per channel, the MX6 reason);
> - temporary: `exclusive` or `autoDelete` of an `assertQueue` seen by the patch (per connection, at most 1024
>   queues), or `{ temporary: true }`; anonymous: a server-named result of `assertQueue('')`, an `amq.gen-*` name, or
>   `{ anonymous: true }`.

> **Corrected 2026-12-12 (MX9).** Node.js Kafka's configured address: the package replaces the `Kafka` class
> of the kafkajs entry with a subclass whose constructor records the first entry of `brokers` (a list; a
> `BrokersFunction` gives none) and `clientId`, kept per client in a `WeakMap` and copied to each producer and
> consumer it builds (a consumer adds its `groupId`). A broker string is read as kafkajs takes it (`host:port`,
> port 9092 when absent, `[v6]:port`); anything up to a last `@` is dropped. A `Kafka` class read from the module
> before the package was enabled still gets spans, without `server.*` and `messaging.client.id` (README, load
> order).

> **Corrected 2026-12-12 (MX8).** Python RabbitMQ, where the queue and its flags come from:
> - the queue of a process span is the `queue=` argument, else the queue of the consume that delivered it. Every
>   consume seen by a patch (`basic_consume`, the `consume()` generator, which goes through
>   `pika.channel.Channel.basic_consume`, `Queue.consume`, `queue.iterator()`) records consumer tag -> queue **per
>   channel** (a weak map keyed by the pika impl channel or the aiormq channel, at most 1024 tags each), not
>   process-wide, for the reason of the MX6 note above;
> - temporary: pika from a non-passive `queue_declare` with `exclusive` or `auto_delete` seen by the patch of
>   `pika.channel.Channel.queue_declare` (per connection, at most 1024 queues); aio-pika from the `Queue` object's
>   `exclusive` / `auto_delete`;
> - anonymous: an `amq.gen-*` name, or a consume of the empty queue name (pika: "the last server-named queue of
>   the channel");
> - an automatic process span knows its queue from the consume call; a delivery from `basic_get` / `Queue.get`
>   has no consumer tag and needs `queue=`.
> `server.address` / `server.port`: pika from the connection's `params.host` / `params.port` (the parameters the
> connection is using); aio-pika from the `yarl` URL host and port (default 5672, 5671 for `amqps`), never the
> URL string.

> **Corrected 2026-12-12 (MX7).** Python Kafka's configured address is the first entry of `bootstrap.servers`
> (else `metadata.broker.list`) of the configuration given to the entry point, as librdkafka reads it:
> `[proto://]host[:port]`, an IPv6 host in brackets, port 9092 when absent; anything up to a last `@` is dropped.
> `server.port` is always set with the address. `messaging.client.id` is the configuration's `client.id`, never
> librdkafka's default `rdkafka`.

> **Corrected 2026-12-12 (MX6).** Go RabbitMQ: `Consume` keeps no consumer tag → queue map. Consumer
> tags are unique per channel only, so a process-wide map would mix two channels that use the same tag.
> The wrapped `Acknowledger` of each delivery carries its queue and its `WithQueueFlags` flags, and
> `Process` reads them from it. A delivery from a raw `ch.Consume` gets its queue from `WithQueue`, else
> none.

> **Corrected 2026-12-12 (MX5).** Go Kafka's configured address is the first entry of the client's
> seed brokers, read with `client.OptValue(kgo.SeedBrokers)` when the client is created
> (`HookNewClient`), not a bootstrap list given to `otelkafka.New`, so it is configured once;
> `WithServerAddress` overrides it. A seed without a port gets 9092, franz-go's default, and
> `server.port` is always set. franz-go sends the client id `kgo` when the application sets none; that
> default is not recorded as `messaging.client.id` (MQ4 "when configured").

> *Corrected 2026-12-04 (r2).*
> 1. *r1 used the full semconv destination in RabbitMQ span names and
>    metrics, with an optional template (then owner question Q3). Review
>    observability H5 showed that the composite carries routing-key
>    cardinality into names and metric series, against
>    SC45/messaging-spans.md:209-217 and messaging-metrics.md:116. r2 makes a
>    low-cardinality template the default (Q3: adopted by the owner,
>    2026-12-07).*
> 2. *r1 did not emit `messaging.destination.anonymous` / `temporary`, which
>    are Conditionally Required (SC45/rabbitmq.md:79,81,329,331).*
> 3. *r1 did not say where Go amqp091 and kafkajs get the configured address:
>    the amqp091 URL is private (AMQPGO/connection.go:226), and the kafkajs
>    brokers live in a closure (KJS/src/index.js:69-81) (review M2).*
> 4. *The .NET queue-from-decorator and native-value rewrite paths are moot.*

**Choice.**

- **Operation names**: Kafka send `send` (the semconv example); RabbitMQ
  send `publish` (the AMQP method); process is `process` for both.
- **Kafka destination**: the topic. Span names are `send {topic}` and
  `process {topic}`. Topics are treated as low-cardinality (no template by
  default; the application can give one).
- **RabbitMQ**:
  - `messaging.destination.name` is the full semconv value (MQ5), on spans
    only.
  - Default template: send = the exchange (`amq.default` for the default
    exchange); process = the queue.
  - Span names and metrics use the template: `publish orders`,
    `process orders.billing`. An application template replaces the default.
- **Anonymous and temporary queues**:
  - a server-named queue (`amq.gen-*`, or an empty name given at declare)
    → `messaging.destination.anonymous=true`;
  - an exclusive or auto-delete queue → `messaging.destination.temporary=true`,
    when the helper knows it.

  In both cases the queue part is dropped from the name and the template,
  and the span name is plain `process` (SC45/messaging-spans.md:209-217:
  omit the destination when no low-cardinality value exists). "When the
  helper knows it" means one of:
  - Go `otelrabbitmq.Consume(..., WithQueueFlags(...))`, or the declare
    arguments passed through the helper;
  - Python/Node.js from a `queue_declare` / `assertQueue` result seen by the
    patch;
  - .NET as a decorator argument.

  Otherwise only the `amq.gen-` prefix is detected, which is a recorded
  limitation.
- **Queue known to the process wrapper**:
  - Go: `otelrabbitmq.Consume(ch, queue, ...)` records the consumer tag →
    queue map that `Process` reads (`amqp.Delivery` carries no queue). A
    delivery from a raw `ch.Consume` gets no queue part.
  - .NET: the decorator is constructed with its queue.
  - Python/Node.js: taken from the consume call.
- **`server.address` / `server.port`**: the **configured** broker address,
  not the node that served the request (the MongoDB rule, MG-D2).
  - Kafka: the first entry of the configured bootstrap list (host, port).
  - RabbitMQ: the host and port of the configured connection, never the user,
    password or vhost.
  - `network.peer.*` is not set.

  | Language | Source of the configured address |
  |---|---|
  | Go Kafka | the bootstrap list given to `otelkafka.New` |
  | Go RabbitMQ | `otelrabbitmq.Dial` / `DialConfig` parse the URL; with an existing connection, `WithServerAddress`. Without either, no `server.*` |
  | Python | the producer/consumer configuration (`bootstrap.servers`) and the pika `ConnectionParameters` / aio-pika URL seen by the patches |
  | Node.js | the patched `Kafka` constructor (`brokers`) and amqplib `connect(url|options)` |
  | .NET Kafka | the `ProducerConfig` / `ConsumerConfig` held by the helper builder subclass (HIGH-1) |
  | .NET RabbitMQ | `IChannel` exposes no connection. A registry (`ConditionalWeakTable<IChannel, Address>`) is filled by `CreateOtelHelperChannelAsync` from `IConnection.Endpoint` (RMQN/IConnection.cs:94: the host name and port given to the factory, not the resolved IP), or set explicitly with `WithServerAddress`. It needs no helper-configured factory. With a list of endpoints it is the entry the connection is using when the channel is created. A channel not in the registry gets no `server.*`, as in Go (review round 2, MEDIUM-1; *source and name changed 2026-12-07, r4, MEDIUM-C*) |

  Tests cover a bootstrap/host name that differs from the broker's
  advertised listener (MQ-D22).
- **Not emitted**:
  - `kafka.cluster.id`: it needs a metadata call in every client;
  - `messaging.message.body.size` and `envelope.size`: opt-in in semconv.

**Justification.** One name per operation in four languages (span metrics
group by name). The configured address keeps a stable service-graph peer and
bounded metric series. The template is semconv's mechanism for
high-cardinality destinations.

**Trade-offs.**
- RabbitMQ span names no longer show the routing key; it stays on the span as
  `rabbitmq.destination.routing_key` and inside `messaging.destination.name`.
- Server-named queues give `process` with no destination.
- `kafka.cluster.id` is not available.

**When it would be wrong.** Consumers route on fixed routing keys and want
them in span names, or a dashboard needs `kafka.cluster.id`.

**Reversal action.** Make the full semconv destination the default name and
metric destination (r1's choice), in the four languages, with a CHANGELOG
note. Add `kafka.cluster.id` from client metadata where available.

**Alternatives.**
- Full composite by default (r1): rejected for cardinality (observability
  H5).
- Bare operation names: rejected (the lab's dashboards group by
  destination).

## MQ-D7 — Header propagation and carriers

> **Corrected 2026-12-12 (MX11 review).** The `otel.baggage` isolation of the MX12 note below now lives in the core
> (`StaffOps.OtelHelper.Tracing.BaggageIsolation`, internal, probed once with a `Lazy<bool>`, test seam
> `AvailableOverride`) and both .NET packages use it: .NET Kafka's process span no longer writes the message's baggage
> into the holder the caller shares (the "Note for MX11" below is resolved). `TryEnter` clears the slot in the
> handler's flow and sets the baggage; `Exit` puts the previous holder object back (Kafka's synchronous `Process` runs
> in the caller's flow, so the holder is restored explicitly there). When the slot is missing or cannot be cleared,
> nothing is set and each package writes one line per sink (`Kafka: …` / `RabbitMQ: …`); the handler runs without the
> message's baggage. Tests: `KafkaPackageTests.The_Message_Baggage_Never_Reaches_A_Sibling_Flow` and
> `Without_The_Baggage_Slot_The_Handler_Runs_Without_The_Message_Baggage`, and the RabbitMQ pair.

> **Corrected 2026-12-12 (MX12).** RabbitMQ.Client (.NET), as implemented: the getter reads a `string`, a `byte[]`
> (how RabbitMQ.Client delivers an AMQP long string) or a `ReadOnlyMemory<byte>` as UTF-8; the setter writes a
> `string`. `PublishAsync` publishes a `new BasicProperties(caller)` whose `Headers` is a new dictionary: RabbitMQ.Client
> writes into the headers of a writable `BasicProperties` (`PopulateBasicPropertiesHeaders`, `Channel.BasicPublish.cs`
> at v7.3.0), so the caller's never changes. With publisher confirmation tracking it adds `x-dotnet-pub-seq-no` to that
> copy. OpenTelemetry .NET keeps `Baggage.Current` in a holder object that every flow inheriting it shares
> (`Baggage.cs`, `EnsureBaggageHolder`, core-1.21.0): before it sets the extracted baggage, `ProcessAsync` clears the
> `otel.baggage` runtime-context slot in its own async flow, so the handler gets a holder of its own and the baggage
> never reaches the caller or a concurrent handler (test `The_Extracted_Baggage_Does_Not_Reach_The_Caller_Holder`,
> which reads the baggage from a sibling flow while the handler runs). The slot name is an OpenTelemetry .NET
> internal: **re-check it at every OpenTelemetry .NET bump**. The package probes it once (`RuntimeContext.GetValue`);
> when it is missing the handler runs **without** the message's baggage and one diagnostics line says so, never with
> the baggage written into the shared holder (review M1). Note for MX11: .NET Kafka's `ProcessAsync` sets
> `Baggage.Current` without this isolation (see the MX12 report).

> **Corrected 2026-12-12 (MX11).** Confluent.Kafka carrier (.NET), as implemented: the getter reads the last header of
> a key, decoded as UTF-8 (a null value reads as absent); extraction passes `default` as the starting context (the
> W3C propagator returns a valid starting context unchanged). Injection builds a new `Headers`: the caller's headers in
> order minus every key the propagator owns (its `Fields` and what it wrote, so a stale `tracestate` goes too, as Go),
> then the injected keys in ordinal order, on a `Message` copy (key, value, timestamp, headers); when the propagator
> writes nothing the caller's message is sent as it is. The injected context is the send activity's; with no activity
> (unsampled under a non-sampled local parent, or no listener) it is the outbox's stored context, else the current
> activity's.

> **Corrected 2026-12-12 (MX9).** kafkajs carrier, as implemented: the getter reads the last element of an array
> value (kafkajs decodes a repeated header key into an array in order, KJS/src/protocol/recordBatch/record/v0/decoder.js),
> a Buffer as UTF-8. Injection writes into a copy of the request, of each message and of its headers (the
> caller's objects are not changed): the keys the propagator owns (its `fields()` and what it wrote) are removed,
> then the injected keys are added; headers that are not a plain object are passed to kafkajs unchanged. A
> context that suppresses tracing (`suppressTracing` of `@opentelemetry/core`) makes the send and the process
> paths pass through with no span, no header and no point.

> *Corrected 2026-12-04 (r2).* r1 chose "first wins" for a repeated header
> key. Review H2 / observability M1 showed that last-wins matches kotel and
> the broker-append case. r2 uses last-wins in the four carriers and adds
> parity case `kafka.duplicate_traceparent_last_wins`. The .NET row no
> longer uses upstream carriers; baggage in .NET is now explicit (review H6).

**Choice.** Inject and extract only with the global propagator: the helper's
`OTEL_PROPAGATORS` resolution, W3C TraceContext + Baggage by default. Each
client header type gets one carrier:

| Client | Header type | Get (repeated key: last wins) | Set |
|---|---|---|---|
| franz-go | `[]kgo.RecordHeader` (key string, value `[]byte`) | last header with the key | remove every header with the key, append one (UTF-8) |
| amqp091-go | `amqp.Table` | `string` or `[]byte` value (a table has one value per key) | `string`, into a **copy** of the caller's table |
| confluent-kafka | `list[tuple[str, bytes \| str]]` or `dict` | last matching tuple | replaced in a new list passed to the C `produce()` |
| pika / aio-pika | `BasicProperties.headers` / `Message.headers` (`dict`) | `str` or `bytes` | `str`, into a copy |
| kafkajs | `IHeaders` (`Buffer \| string \| (Buffer \| string)[]`) | last value, a Buffer decoded as UTF-8 | replace the key's value |
| amqplib | `options.headers` | string or Buffer | string, into a copy of the options object |
| Confluent.Kafka (.NET) | `Headers` (`IHeader` list, byte values) | `GetLastBytes` | remove the key, add one, on a copied `Headers` |
| RabbitMQ.Client (.NET) | `IDictionary<string, object?>` in `BasicProperties.Headers` | `byte[]` or `string` | `string`/`byte[]` into a copied dictionary |

In .NET, inject uses `Propagators.DefaultTextMapPropagator` with
`new PropagationContext(activity.Context, Baggage.Current)`. Because the
helper injects into a copy, `DeliveryResult.Message` (and the `DeliveryReport`
given to a handler) is the helper's copy, carrying the injected headers, not
the instance the application passed. This is documented (*added 2026-12-05,
r3, LOW*). Extract restores
`Baggage.Current` for the handler's duration. Keys are case-sensitive in
both protocols, and the propagators write lowercase keys. Header values other
than the propagation keys are never read into telemetry.

**Justification.** `OTEL_PROPAGATORS` must apply to message headers as it
does to HTTP (contract D1 row on propagators). Copying caller-owned maps
avoids leakage between messages when an application reuses one header map.
Last-wins follows the newest writer.

**Trade-offs.** A stale `traceparent` written after a newer one wins; the
helper's own Set never leaves duplicates.

**When it would be wrong.** Some intermediary prepends rather than appends.

**Reversal action.** Switch Get to the first value in the four carriers,
with a CHANGELOG note.

**Alternatives.** Binary Kafka trace headers, or the W3C "Trace Context:
AMQP" draft encodings: rejected (draft; no upstream emits them).

## MQ-D8 — Process span: child of the creation context plus links (R4)

> **Corrected 2026-12-14 (MX14, Python review L4).** Python Kafka: `process(msg)` (and `@processor()`) without the
> consumer has no `messaging.consumer.group.name`, no `server.*`, no key option and no destination template: its span
> and points use the topic. When any entry point was given a `destination_template`, the first such call writes one
> diagnostics line per process naming the gap and the fix (pass the `KafkaConsumer`). The docstring of `process()`
> says the same.

> **Corrected 2026-12-12 (MX9, review M2).** Node.js Kafka: kafkajs calls an `eachMessage` handler from its
> fetch loop, whose async context is the one `consumer.run()` was called in. The automatic process span therefore
> starts from the root context: a span or baggage active at `run()` is not the "ambient span" of MQ7 (no link, not
> the parent with link-only) and its baggage does not reach the handler. `withProcessSpan()` keeps the context of
> its own call, as the other languages' process wrappers. Test: `test/contained.test.cjs` (run under an
> application span, with and without link-only).

> *Corrected 2026-12-04 (r2, observability H1, M2, M3).* r1 justified the
> parent mode by saying that both Tempo and the Collector `servicegraph`
> connector build producer → consumer edges from the parent relationship.
> That is wrong for the Collector, which is the backend of k8s01's gateway:
> since v0.160, the connector correlates a CONSUMER span **by its links**
> when it has any (SGC CHANGELOG.md:2286, PR #48782; connector.go:301-375).
> Only the Tempo metrics-generator is parent-only (TSG:261-300). r1 also
> missed that extra/ambient links can create extra or expired edges, and the
> edge-store TTLs.

**Choice.**
- Default: parent = creation context; links = the creation context, plus the
  ambient span when it is valid and different (SC45/messaging-spans.md:346-349).
- Link-only option (Go `WithLinkOnly()`, Python `link_only=True`, Node.js
  `{ linkOnly: true }`, .NET `MessagingOptions.LinkOnly`; per call or per
  instrumentation): parent = the ambient context or a root; link = the
  creation context.
- No valid creation context: parent = ambient or root, no creation link.

Every package README documents this, as semconv asks
(SC45/messaging-spans.md:337-341). In all four languages the helper starts
the span with its links (`trace.WithLinks` / `links=` / `links:` /
`ActivitySource.StartActivity(..., links)`).

Service-graph behaviour, documented and asserted on k8s01 (MQ-D22):

| Backend | How a messaging edge is formed | Effect of R4's parent + link | Effect of extra/ambient links |
|---|---|---|---|
| Collector `servicegraph` connector (gateway, contrib 0.165.0) | links first when the CONSUMER span has any; edge store TTL 2 s (SGC/factory.go:33) | edge from the linked PRODUCER (= the parent): one edge | an edge per linked span whose PRODUCER/CLIENT side is seen; unmatched links expire (SGC/connector.go:335-357, :454-456) |
| Tempo metrics-generator | parent only; wait 10 s | edge from the parent | none |

A consume delay longer than the store's wait (Collector 2 s TTL; Tempo
10 s), or a send and process span split across a tail-sampling decision,
loses the edge. This is documented, and MX15 measures it with a
delayed-consume case.

**Justification.**
- Ruling R4.
- Both backends draw the producer → consumer edge for the default shape:
  the Collector through the creation link, Tempo through the parent.
- The link keeps the semconv default relationship readable.

**Trade-offs.**
- This is not the semconv default: the opt-in shape is made the default.
- Long consumer chains grow into one trace. Tempo's per-trace size limit is
  a risk for long-lived chains (promotion trigger in tasks.md).
- A redelivered message adds a second process span under the same producer
  span.
- Extra links add Collector edges.

**When it would be wrong.** In most consumers, processing happens inside
another span (HTTP push delivery), where semconv calls the parent mode NOT
RECOMMENDED by default.

**Reversal action.** Make link-only the default in the four languages (an
option flip), with a CHANGELOG note. The parity cases swap which shape is
the default.

**Alternatives.**
- Link-only by default (semconv): rejected by R4.
- Parent only, no link: rejected by R4.

## MQ-D9 — Outbox: send span under the stored context (R5)

> **Corrected 2026-12-12 (MX12).** .NET RabbitMQ writes the line as .NET Kafka does (the diagnostics sink of the
> process's failure channel, WARN, `reason` and `count` attributes, "(first occurrence)" then "(N since the last line)",
> at most one per reason every five minutes); the reason is `missing traceparent` when the map has no non-empty
> `traceparent`, else `malformed traceparent`.

> **Corrected 2026-12-12 (MX11).** .NET writes the line on the diagnostics sink of the process's failure channel (the
> container's `IOtelHelperDiagnostics`, else the fallback sink) at WARN, with `reason` and `count` attributes (`count=1`
> on the first line of a reason), at most one per reason every five minutes (process-wide counters, as Go and Python).
> No line when the global propagator's `Fields` has no `traceparent`. The relay link is `Activity.Current` when the
> scope is entered.

> **Corrected 2026-12-12 (MX9).** Node.js writes the line on the helper's diagnostics sink at WARN (the
> `diagnostics` of the parity runner), with the reason and the count as attributes: "(first occurrence)" on the
> first line of a reason, "(occurrences since the last line)" on the later ones, at most one per reason every
> five minutes. No line when the propagator's `fields()` has no `traceparent`.

> **Corrected 2026-12-12 (MX8, review LOW-8).** Python's first line for a reason says "(first occurrence)" and
> carries no count; each later line (at most one per reason every 5 minutes) says "(N since the last line)".

> **Corrected 2026-12-12 (MX5).** Item 4 (and MQ8) ask for one line "per process per reason" and for a
> count "since the last line", which together allow only a count of 1. Go writes the first occurrence of
> a reason at once (count 1), then at most one line per reason per five minutes, carrying the count since
> the last line. The line names the reason (`missing traceparent` / `malformed traceparent`) and never
> the map's values. The other languages should use the same rule. When the global propagator reads no
> `traceparent` (`OTEL_PROPAGATORS=none`) no line is written. *Owner ruling 2026-12-12:* the rule is
> adopted for the four languages (requirements MQ8 note); `go/ext/otelrabbitmq` follows it too.

> *Corrected 2026-12-04 (r2, review M11; .NET ruling).* The diagnostics for an
> invalid stored map are now written once per process per reason, with a
> count. r1 said once per scope, which floods a relay. The .NET special case
> (r1 MQ-D20) is gone: .NET follows the same steps.

**Choice.**

1. **Store**: the package's store function returns
   `{traceparent, tracestate?, baggage?}` from the current context, using the
   global propagator. The application saves it with the outbox row.
2. **Relay**: the relay enters the outbox scope with the stored map and sends
   as usual. Go's `WithOutbox(ctx, stored)` returns a context; Python and .NET
   use a scope object; Node.js a callback. The scope records the span active
   at entry as the relay link.
3. **Send span inside the scope**:
   - parent = the stored context;
   - links = the relay span (when valid) plus the scope's send links
     (MQ-D10);
   - the injected context is the **send span's**, so consumers are children
     of the send span, which is itself a child of the original business span;
   - the stored baggage is injected as is.
4. **Invalid stored map**: parent = the current context, and the relay link is
   kept. One diagnostics line is written per process per reason (missing /
   malformed `traceparent`), carrying the count since the last line for that
   reason.

This deviates from SC45/messaging-spans.md:271-279 ("a custom creation
context SHOULD NOT be modified"; the Send span links to it). R5 makes the send
span a child of the stored context and injects the send span. The package
READMEs document the deviation.

**Justification.** Ruling R5. The consumer stays in the business trace, and
the relay's batch span stays reachable through the link.

**Trade-offs.** The relay's work is a link away from the send span, not its
parent.

**When it would be wrong.** Consumers must be direct children of the original
business span (semconv's custom-creation-context shape).

**Reversal action.** Add an option `inject: stored` in the four languages: it
injects the stored context unchanged and keeps the send span as a child of
it, with a link to the stored context (the semconv shape). Flip the default,
with a CHANGELOG note, if the owner rules so.

**Alternatives.**
- Semconv shape: kept as the reversal.
- Relay span as parent: rejected by R5.

## MQ-D10 — Extra links

> *Corrected 2026-12-04 (r2, .NET ruling).* r1 added links after start
> (`Activity.AddLink`) to the .NET contrib/native spans, invisible to the
> sampler. That is moot: every span is started by the helper, with its links.

**Choice.**
- Process wrappers take links at the call; they are added at start, so the
  sampler sees them.
- Send spans take links from a send-links scope (Go context value, Python
  `contextvars`, Node.js context key, .NET `AsyncLocal`), which the
  automatic send path reads at span start. The outbox scope (MQ-D9) adds its
  relay link the same way.
- Invalid span contexts are dropped.
- No generic "add a link to the current span" function is added: the OTel
  APIs already have one.
- Documented: each extra link can form an extra Collector service-graph edge
  (MQ-D8).

**Justification.** A context-carried scope works with automatic send paths
(hooks, patches) that have no per-call options.

**Trade-offs.** The scope semantics differ by language idiom.

**When it would be wrong.** Applications need different links per message in
one `sendBatch` call.

**Reversal action.** Add per-message link options to the batch send APIs.

**Alternatives.** Per-call options only: impossible for automatic send paths
without wrapping every client method.

## MQ-D11 — Failures: status, `error.type`, records (ADR-014, ADR-016, D15)

> **Corrected 2026-12-14 (MX14, Go and .NET reviews).**
> - *Item 1, Go (review M2):* `otelkafka` and `otelmongo` classified a cancellation with `errors.Is(err,
>   context.Canceled)`, so `errors.Join(ctx.Err(), realErr)` was not a failure. They now use the core's D15 rule (every
>   leaf is `context.Canceled` or a gRPC Canceled status, `go/failure.go` `isCancellation`), exposed to the ext modules
>   as `exclog.IsCancellation` (`go/internal/exclog`, additive), as `exclog.TypeOf` is; `otelrabbitmq` delegates to it
>   too (its own walk remains the fallback).
> - *Item 2, franz-go (review M3):* the client errors a promise gets have stable names, matched with `errors.Is` before
>   a broker error they may wrap (`ErrRecordTimeout` wraps the last one): `ErrRecordTimeout` → `RECORD_TIMEOUT`,
>   `ErrRecordRetries` → `RECORD_RETRIES`, `ErrMaxBuffered` → `MAX_BUFFERED`, `ErrClientClosed` → `CLIENT_CLOSED`
>   (names read at FRANZ v1.22.4 `pkg/kgo/errors.go`). *Review L3:* franz-go maps a broker code it does not know to
>   `kerr.UnknownServerError` (`UNKNOWN_SERVER_ERROR`), so a new protocol code is reported with that name until
>   franz-go learns it; librdkafka and kafkajs keep their own unknown-code behaviour.
> - *Item 2, Kafka offsets (review M1):* a successful send records `kafka.offset` only when it is known: Go leaves it
>   out under `acks=0` (`kgo.NoAck`, read with `cl.OptValue(kgo.RequiredAcks)`: franz-go then counts offsets from 0
>   without a broker answer) and for a negative offset; .NET keeps the partition when the delivery report's offset is
>   unknown (`Offset.Unset` under `acks=0`). The partition stays. Parity case `kafka.acks0_no_offset`.
> - *Item 2, closed channel:* parity case `amqp.publish_on_closed_channel` asserts `channel-error` on the span and the
>   two send points (Go `ErrClosed`, code 504; .NET `AlreadyClosedException`, reply code 200).
> - *Item 4, record scopes (review L5):* the list below is out of date for Go: since MX5/MX6 the Go Kafka and RabbitMQ
>   records are written with `exclog.WithScope`, under the package scope (`StaffOps.OtelHelper.Kafka` /
>   `.RabbitMQ`), as Python and Node.js write theirs. .NET is the one language whose messaging failure records carry
>   the helper's category `StaffOps.OtelHelper.Failure`: both .NET packages write through the core's
>   `Failures.WriteRecord` → `FailureLog.Write` (`dotnet/StaffOps.OtelHelper/Logging/FailureLog.cs:19`, one `ILogger`
>   category, which the OTel .NET log bridge exports as the record's scope), the channel D-NET17 gives every .NET
>   failure record. A per-package category would be a new core API, which MX14 does not add; this is a recorded
>   language difference. The code stays as it is; queries keep selecting the records by `messaging.system.name` +
>   `error.type`, never by scope (as item 4 says).

> **Corrected 2026-12-12 (MX12).** RabbitMQ.Client (.NET), read at v7.3.0 (`Channel.PublisherConfirms.cs`,
> `Exceptions/PublishException.cs`): with publisher confirmation tracking, `BasicPublishAsync` completes with the confirm
> and throws `PublishException` (`IsReturn == false`) for a `basic.nack` → `broker-nack`; a mandatory message the
> broker returns throws `PublishReturnException`, which carries the `basic.return` reply code → its AMQP name, so 312 →
> `no-route` **is mapped in .NET**, as in Python (a code outside the table → `_OTHER`); every pending confirm of a channel
> that shuts down fails with `AlreadyClosedException(reason)` (`MaybeSetExceptionOnConfirmsTcs`), and a publish on a
> closed channel throws it too → the AMQP name of the reason's reply code, `channel-error` for a normal close (200,
> the application closed the channel or connection, as Go's `ErrClosed`), the D15 type for a code outside the table;
> never `broker-nack` for a close. No confirm timeout in .NET: the span ends when RabbitMQ.Client completes the
> publish (MQ-D24). A process failure writes its record through the core's `Failures.WriteRecord` (category
> `StaffOps.OtelHelper.Failure`) with the MQ12 attributes; cancellation = an `OperationCanceledException` tree
> (`Failures.IsCancellation`) while the caller's token is cancelled; RabbitMQ.Client's `ContinuationTimeout`
> (an `OperationCanceledException` with the caller's token not cancelled) is a failure (unit test with a fake channel).

> **Corrected 2026-12-12 (MX11).** .NET Kafka, as implemented: a `KafkaException` (its `ProduceException<K,V>` and a
> delivery report's `Error` included) maps `Error.Code` through the same `kerr` table as Go and Python (codes 1-136), -1
> to `UNKNOWN_SERVER_ERROR`, a local code (-199 to -137) to librdkafka's name, read in `src/rdkafka.h` of librdkafka
> v2.11.0 and v2.16.0 (identical; `RD_KAFKA_RESP_ERR__NOENT` is `_NOENT`, which a conversion of the .NET enum name
> `Local_NoEnt` would get wrong), and anything else to `_OTHER`; another exception has its D15 type. A send cancelled
> by the caller (its token cancelled and a cancellation by the D15 rule) stays Unset. Process: the D15 rule, and, when
> the caller passed a token that can be cancelled, that token cancelled (a handler's own `OperationCanceledException`
> is then a failure); the synchronous `Process` takes no token, so the D15 rule alone. The record goes through the
> core's failure channel (category `StaffOps.OtelHelper.Failure`) with the MQ12 attributes, written inside the wrapper
> with the process span current.

> **Corrected 2026-12-12 (MX9, review L6).** The MX9 note below says the retrier rejects with a wrapper whose
> `cause` is the protocol error. For a non-retriable code such as 10 (`MESSAGE_TOO_LARGE`) that is wrong:
> `sendMessages` calls `bail(e)` (KJS 2.2.4 `src/producer/sendMessages.js:165-166`), and `bail` rejects with the
> error as it is (`src/retry/index.js:24-27`), so the send's error **is** the `KafkaJSProtocolError`. The wrapper
> with a `cause` (`KafkaJSNonRetriableError`, `KafkaJSNumberOfRetriesExceeded`) comes from the retrier's own
> paths (a retriable error out of retries, an error thrown outside `bail`). The helper's walk starts at the error
> itself, so both shapes give the protocol name.

> **Corrected 2026-12-12 (MX10).** amqplib, read at 2.4.4: a confirm channel calls the publish callback with
> `Error('message nacked')` for a `Basic.Nack` and with `Error('channel closed')` for every pending confirm when the
> channel closes (`lib/channel.js`). The package records, before amqplib fails them, how the channel closed: the
> reply code of a broker `Channel.Close` frame (`Channel.prototype.accept`; 404 → `not-found`, a code outside the
> table → `_OTHER`), else the connection's reason (`Connection.prototype.toClosed`: the AMQP name of the broker's
> `Connection.Close` code, else the D15 type of a socket error), else `channel-error` (the application closed it, as
> Go's `ErrClosed`). A failed confirm on a channel with a recorded close is that reason, else `broker-nack`. A
> publish that throws (a closed channel's `IllegalOperationError`, a `RangeError` for an oversized table) is the
> AMQP name of its numeric `code`, else the D15 type. The `Basic.Return` row (312 → `no-route`) is **not** mapped in
> Node.js: amqplib emits `return` on the channel and then acks the confirm, and nothing ties the two to one publish
> without tracking every in-flight message; a recorded difference with Python (Go does not map it either). Node.js has
> no confirm timeout (Go's `confirm-timeout`): a confirm-channel send span stays open until the ack, the nack or the
> close. Not run on the owner's machine: the
> broker cases are the CI's.

> **Corrected 2026-12-12 (MX9).** kafkajs, read at KJS 2.2.4 (`src/errors.js`, `src/retry/index.js`): the
> retrier rejects with `KafkaJSNonRetriableError` / `KafkaJSNumberOfRetriesExceeded` whose `cause` is the
> protocol error. The helper walks `.cause` (at most eight levels, cycles stopped) to the first error with an
> integer `code` and a string `type` (`KafkaJSProtocolError` and its subclasses; a `KafkaJSConnectionError`'s
> `code` is a string) and maps the **code** through the same `kerr` table as Go and Python, not kafkajs's `type`
> (-1 → `UNKNOWN_SERVER_ERROR`, a code outside the table or 0 → `_OTHER`). No protocol error in the chain → the
> D15 type (`errorTypeOf`: `KafkaJSConnectionError`, …). The process record goes through the core's
> `emitScopedFailureRecord` under the logger and scope `StaffOps.OtelHelper.Kafka` (as `-mongo`), with
> `exception.stacktrace` framed by `framedStack`. No Node.js row for `Basic.Return` applies (Kafka).

> **Corrected 2026-12-12 (MX8, review LOW-2).** The send table has no row for a mandatory message the broker
> returns (`Basic.Return`). Python maps it through the same reply-code table: 312 → `no-route` (313 →
> `no-consumers`), read from pika `UnroutableError.messages[0].method.reply_code` (a blocking channel in confirm
> mode) and aiormq `PublishError.message.delivery.reply_code` (aio-pika with `on_return_raises=True`). It is
> checked before `broker-nack`. The other languages should use the same row; only Python has it today.
>
> **Recorded 2026-12-17 (platform, MX15 follow-up).** The k8s01 gateway span-metrics branch (homelab gitops
> `2e32d85`) drops `messaging.destination.name` when `messaging.destination.template` is set, folds `amq.gen-*`
> into one value, and keeps only the exchange for a RabbitMQ name without a template; Tempo keeps the original
> spans. The demo checks passed with it (`verify.py demo`, 2026-12-17 re-run).
>
> **Recorded 2026-12-16 (MX19 k8s01 recovery run, Go demo analysis; not yet confirmed in a trace).** Go
> `ext/otelkafka` starts the send span when franz-go buffers the record and ends it when franz-go calls the
> record's promise. With franz-go's default idempotent producer, a record whose produce request was sent is never
> failed by franz-go (`kgo/producer.go:592-596` at v1.22.4): when the broker is replaced it can stay buffered past
> the caller's context and `RecordDeliveryTimeout`, so its send span stays open and is never exported, and later
> records of that partition queue behind it. The helper mirrors the client correctly; the gap is the client's. To
> document in MX17 (Go README/HOW-TO): with idempotent writes an outage can leave send spans open; producers
> that need every send to end (the demo api, after this run) use `kgo.DisableIdempotentWrite()`. The k8s01
> re-run is to show ERROR send spans during the outage.
>
> **Corrected 2026-12-16 (owner ruling, MX22; found by the MX18 confirmation review).** Go and Node.js map the
> `Basic.Return` row too, in `0.3.0`, so that all four languages end a returned mandatory publish's send span
> ERROR with the reply-code name (312 → `no-route`, 313 → `no-consumers`, another code → `_OTHER`) on the
> confirm paths. The broker sends `basic.return` before the `basic.ack` of the same message on the same channel
> (RabbitMQ "Publisher confirms": an unroutable mandatory message is confirmed after the return), so:
> - **Correlation key**: the send span's own span id, read from the `traceparent` header the helper injected
>   (MQ6), in the returned message's headers. No header (propagation `none`, or an application that removed it)
>   → no mapping, the span keeps the confirm result: a recorded limit, as in Python when the application does
>   not enable returns.
> - **Go** (`PublishWithDeferredConfirm`, mandatory only): the channel's confirm tracker (MQ-D24) also registers
>   `NotifyReturn` with a buffered listener that its owner goroutine always drains (amqp091 sends returns with
>   a blocking send in the channel's dispatch, before the ack: an undrained listener would stall the channel).
>   An ack of a mandatory publish asks the owner, which reads every waiting return before it answers; a match
>   ends the span with the return's code. `Publish` without confirms ends at the write, so a later return
>   cannot change it (recorded, as for the other unconfirmed paths).
> - **Node.js** (confirm channels): one `'return'` listener per channel (added once, never removed by the
>   helper) marks the in-flight send of that span id; amqplib emits `return` before it runs the confirm
>   callback, so the callback sees the mark. A plain channel's send ends at the write (recorded).
> - **Parity**: a shared `amqp_message` case, a mandatory publish with confirms to an exchange with no
>   binding, expects ERROR and `error.type=no-route` in all four languages (Python with
>   `on_return_raises=True` / a blocking channel in confirm mode, .NET with tracking on).

> **Corrected 2026-12-12 (MX7).** Python, read at CKPY v2.16.2 and v2.11.0: librdkafka's code -1
> (`RD_KAFKA_RESP_ERR_UNKNOWN`) is the protocol's `UNKNOWN_SERVER_ERROR`; local errors are the codes below -1
> (librdkafka's -200..-100 range), named with `KafkaError.name()` (`_MSG_TIMED_OUT`). A broker code outside the
> table, or code 0, is `_OTHER`. `produce()` raises `BufferError` exactly for `_QUEUE_FULL` (Producer.c), so that
> exception gets `_QUEUE_FULL`; a raised `KafkaException` is mapped through its `KafkaError`. The table of names by
> code is franz-go's `kerr` at FRANZ v1.22.4 (codes 1-136, `NOT_LEADER_FOR_PARTITION` for 6), so Go and Python give
> the same value.

> *Corrected 2026-12-04 (r2).*
> 1. *AMQP names are now the lower-hyphen AMQP 0-9-1 constant names that
>    semconv's examples use (SC45/rabbitmq.md:77), instead of r1's
>    upper-snake (observability M5). The publisher-confirm nack is
>    `broker-nack`, in the same style (r1: `broker_nack`).*
> 2. *Error unwrapping is now specified: kafkajs wraps the protocol error in
>    `.cause` (KJS/src/retry/index.js:50-55, src/errors.js:16-57), and franz-go
>    wraps `kerr.Error` with `fmt.Errorf` (FRANZ/sink.go:1152-1153). r1
>    marked both "(not verified)" (review M1).*
> 3. *Q2 now cites both precedents (review M6).*
> 4. *Item 5, the .NET native exception event, is moot.*

**Choice.**

1. **Status**: ERROR without description on failure, Unset otherwise, never
   Ok. A cancellation by the caller → Unset, no `error.type`, no record. That
   covers Go `context.Canceled`, Python `asyncio.CancelledError` /
   `KeyboardInterrupt` / `SystemExit`, Node.js `AbortError`, and .NET
   `OperationCanceledException` on the caller's token (contract design D15).
   A timeout is a failure. RabbitMQ.Client surfaces its own
   `ContinuationTimeout` as `OperationCanceledException` too (RMQN
   release-notes `7.3.0.md:180`). The .NET helper therefore treats an
   `OperationCanceledException` as cancellation **only** when the caller's
   token has `IsCancellationRequested`; otherwise it is a timeout, a failure
   with `error.type` = the exception type (*added 2026-12-05, r3, LOW*).
2. **`error.type` on send failures**, one table for the four languages:
   - **Kafka broker error** (protocol code ≥ 0): the Apache Kafka protocol
     error name for the code (10 → `MESSAGE_TOO_LARGE`, 3 →
     `UNKNOWN_TOPIC_OR_PARTITION`), the names SC45/kafka.md:191 uses. Per
     client:
     - franz-go: `errors.As(err, &kerr.Error)` → `.Message`. franz-go also
       returns `kerr.MessageTooLarge` client-side for an oversize record
       (FRANZ/sink.go:1798), which gives the same name.
     - kafkajs: walk `.cause` to the `KafkaJSProtocolError`, then `.type`.
     - confluent-kafka (`KafkaError.code()`) and Confluent.Kafka (`ErrorCode`)
       map the numeric code through the table. librdkafka's own names differ
       (`MSG_SIZE_TOO_LARGE`), and so do the .NET enum names (`MsgSizeTooLarge`).
   - **librdkafka local errors** (negative codes; Python and .NET only): the
     librdkafka name (`_MSG_TIMED_OUT`), identical in both.
   - **AMQP channel or connection exception**: the AMQP 0-9-1 reply-code
     name, lower-hyphen: 404 → `not-found`, 403 → `access-refused`, 406 →
     `precondition-failed`, 405 → `resource-locked`, 320 →
     `connection-forced`, 530 → `not-allowed`, 504 → `channel-error`, …
   - **RabbitMQ publisher-confirm nack**: `broker-nack`. In .NET it is a
     `PublishException` with `IsReturn == false`. In Go, amqp091 marks
     pending confirmations as not acked when the channel closes
     (AMQPGO/confirms.go:199-214, `setAck(false)`). A
     confirmation lost to a close has the close reason's AMQP name (e.g.
     `connection-forced`; `channel-error` when the application closed the
     channel, the code of amqp091's `ErrClosed`, AMQPGO/types.go:44), not
     `broker-nack` (*added 2026-12-05, r3, MEDIUM-2*). MQ-D24 "Go deferred
     confirms" says how the two are told apart; testing whether the channel
     is closed at that moment, as r3 did, is wrong with `Config.Recovery`
     (*corrected 2026-12-07, r4, MEDIUM-B*).
   - **Go confirm not received in time**: ERROR with `confirm-timeout` (MQ-D24).
   - **Anything else**: the language's D15 default type name, else `_OTHER`.
     This is recorded as language-specific (MQ19), as in MongoDB MG-D5.
3. **`error.type` on process failures**: the D15 type of the handler's
   exception or error, with the D15 overrides (Go `ErrorType() string`,
   Python `__otel_error_type__`, Node.js `Symbol.for('otel.error_type')`,
   .NET as D-NET17). The parity cases use an override to get one value.
4. **Records**: a process failure writes one ERROR record per failed span,
   sampled or not, written inside the wrapper while the process span is
   current. It goes on the D15 channel:
   - Go: the `otel-helper` slog channel via `go/failure.go`;
   - Python: `staffops_otel_helper.failure`
     (`_failure.record_failure`, `python/staffops_otel_helper/_failure.py:304`);
   - Node.js: `recordFailure` (`nodejs/packages/otel-helper/src/internal/failure.ts:201`);
   - .NET: category `StaffOps.OtelHelper.Failure` (D-NET17).

   The record carries the MQ12 attributes. The logger scopes differ per
   language (`go/failure.go:34`, `failure.ts:22`, `_failure.py:27,33`,
   `FailureLog.cs:19`), so queries select the records by
   `messaging.system.name` + `error.type`, not by scope (observability M4).

   A send failure marks the span only and writes **no** record: the error is
   returned to the caller (owner, Q2, 2026-12-07).
   This follows the contract D15 amendment of 2026-11-19 for CLIENT spans
   (contract design, A37 table), with a PRODUCER send treated like a client
   call. The DB CLIENT spans of A36 and MongoDB MG5 do write one, because server
   error text can carry data; a produce or publish error rarely carries payload
   text.
5. **Events**: the helper adds no `exception` event (ADR-016 decision 2).

**Justification.** ADR-014/016 and D15 are the repository's failure rules.
The Kafka protocol names are the ones semconv uses, and they are stable
across clients. The lower-hyphen AMQP names are semconv's style.

**Trade-offs.** A mapping table to keep in four languages. Client-side errors
stay language-specific. A send failure's message is only in the application's
own log.

**When it would be wrong.** Send failures carry text with data in it that the
caller does not log, or semconv picks other `error.type` values for messaging.

**Reversal action.** Add a record for send failures in the four languages (an
additive minor, the ADR-016 reversal pattern). Swap the table for semconv's
when semconv publishes one.

**Alternatives.**
- Upstream values as they are: rejected for parity.
- A record per send failure: rejected by the owner (Q2, 2026-12-07).

> **Corrected 2026-12-14 (MX14, Python and Node.js reviews).**
> - *Item 2, closed channel (review M1):* Python maps pika `ChannelClosedByClient` (reply code 200, a normal close),
>   pika `ChannelWrongStateError` (what a blocking channel raises after `close()`) and aiormq `ChannelInvalidStateError`
>   (raised through aio-pika too), subclasses and the exception chain included, to `channel-error`. Node.js maps
>   amqplib's `IllegalOperationError` (thrown by `publish()` on a closed channel) to the channel's recorded close reason
>   (the one a confirm lost to that close carries: `not-found`, `connection-forced`, …), else `channel-error`. A reply
>   code in the error still wins in both. Parity case `amqp.publish_on_closed_channel`.
> - *Item 2, Kafka offsets, Python:* librdkafka reports an invalid offset (`-1001`) under `acks=0`, and a negative
>   offset was already left out, so Python passes `kafka.acks0_no_offset` with no code change. *Node.js:* kafkajs
>   returns no `RecordMetadata` under `acks: 0` (its `sendMessages` skips the response), so the send span has neither
>   `kafka.offset` nor `messaging.destination.partition.id`: the case stays `xfail:MX14` for Node.js, because the
>   partition its partitioner chose is not visible to the helper.
>   **Owner ruling 2026-12-14:** a recorded Node.js difference, status `skip:kafkajs-acks0-no-partition`; it goes into the
>   "Known emitted-telemetry gaps" rows (MX17).

## MQ-D12 — RabbitMQ settlement rule (R8)

> **Corrected 2026-12-12 (MX12).** .NET, as implemented: `NackAsync` / `RejectAsync` mark the active spans of the
> channel's registry entry before calling `BasicNackAsync` / `BasicRejectAsync` (tag 0 with `multiple` = every active
> span, the coordinator ruling); a span started without a channel (a consumer whose `Channel` is null) is found through
> the current flow. A raw `BasicNackAsync` / `BasicRejectAsync` is not seen. The attribute is set before the client
> call, as Go's wrapped `Acknowledger` (`go/ext/otelrabbitmq/consume.go`, `mark` before `inner.Nack`), Python and
> Node.js do, so a nack whose client call then fails still carries it (review L5, kept for parity).

> **Corrected 2026-12-12 (MX10).** Node.js interception points: `Channel.prototype.nack` / `reject` / `nackAll` of
> both amqplib APIs, marked before the client call. The span of a delivery is found by the message object (so a
> `get` result handed to `withProcessSpan()` is covered), and for `multiple` / `nackAll` by the channel (every active
> span whose delivery tag is ≤ the tag, every one for tag 0). amqplib's defaults apply to the attribute: `requeue`
> is true when the argument is omitted.

> **Corrected 2026-12-12 (MX8).** Python interception points: `pika.channel.Channel.basic_nack` /
> `basic_reject` (a `BlockingChannel` delegates to them, so one patch covers every adapter) and aio-pika
> `IncomingMessage.nack` / `reject`, marked before the client call, as Go. `multiple=true` with delivery tag 0
> marks **every** active span of the channel: in AMQP 0-9-1 that pair means "all outstanding deliveries", and
> RabbitMQ applies it so (`rabbit_channel.erl`, `collect_acks(UAMQ, 0, true)`). Coordinator ruling 2026-12-12:
> this is the rule for every language; Go and Python both follow it. pika's own internal rejects (pending
> deliveries of a cancelled consumer) also pass through the patch; they reach a process span only when it is
> still active for that tag.

> *Corrected 2026-12-04 (r2, review LOW).* r1 said Go `Delivery.Nack` cannot
> be intercepted. That is wrong: `amqp.Delivery.Acknowledger` is an
> interface (AMQPGO/delivery.go:29), so `otelrabbitmq.Consume` can wrap it.
> The .NET row now says that the helper's extensions are the only path.

**Choice.** The helper never settles on its own. When the application nacks
or rejects inside an active process span:
- the span gets `otelhelper.messaging.settlement` = `nack` | `reject`;
- it gets `otelhelper.messaging.requeue` = the requeue flag;
- its status is unchanged.

The handler's own failure (MQ11) is the only thing that sets ERROR.

Detection:
- Go: `otelrabbitmq.Consume` replaces each delivery's `Acknowledger` with a
  wrapper that records the settlement on the delivery's process span, then
  calls the original. `Nack` / `Reject` helpers exist too.
- Python: pika `basic_nack` / `basic_reject` and aio-pika
  `IncomingMessage.nack` / `reject` are patched.
- Node.js: amqplib `Channel.nack` / `reject` / `nackAll` are patched.
- .NET: the `NackAsync` / `RejectAsync` extensions. `IChannel` is not
  wrapped (it gained abstract members in 7.3, which makes a decorator
  costly), so a raw `BasicNackAsync` is not seen. The README says so: a
  recorded difference (MQ19).

A nack after the span ended changes nothing. Multi-message settlement
(*added 2026-12-05, r3, LOW*):
- `multiple=true` (Go, pika, amqplib, .NET) puts the attribute on every
  still-active process span on that channel whose delivery tag ≤ the given
  tag.
- amqplib `nackAll` puts it on every still-active process span on the
  channel.

In the sequential model (one message at a time) that is the current span
only. Spans that already ended are not changed.

Key names: v1.45 has no settlement attribute (REG45:17-32; settle spans are
the semconv mechanism, SC45/rabbitmq.md:419-501). The helper uses its own
`otelhelper.` namespace and never a namespace semconv owns (adopted by the
owner, Q6, 2026-12-07, instead of a reverse-domain prefix).

**Justification.** Ruling R8. A deliberate dead-lettering is a business
outcome, not a failure (ADR-016 decision 4).

**Trade-offs.** A custom attribute that no backend knows. In .NET the
attribute needs the helper's extensions.

**When it would be wrong.** semconv adds a settlement attribute, or the owner
wants settle spans instead.

**Reversal action.** Rename to the semconv key (breaking, CHANGELOG), or emit
settle CLIENT spans (the MQ-D5 reversal).

**Alternatives.**
- Settle spans: rejected by R8.
- Mark every nack ERROR: rejected by R8.

## MQ-D13 — Dead-letter queue depth gauge (R8)

> **Corrected 2026-12-14 (MX14, Node.js review L3).** The Node.js gauge reads the virtual host the package saw on
> `Connection.prototype.open`. An amqplib loaded before `setup()` opens its connections unpatched, so no vhost is seen
> and the points used to lack `otelhelper.rabbitmq.vhost.name` silently. `registerQueueDepth(connection, queues,
> { vhost })` now takes it (a non-empty string; it wins over the seen value). Without either, the points still carry the
> queue, and one diagnostics line per gauge says the vhost is unknown (never its value). The gauge is an integer
> instrument (`ValueType.INT`).

> **Corrected 2026-12-12 (MX12, task MX13 part for .NET).** RabbitMQ.Client's passive declare is
> `IChannel.QueueDeclarePassiveAsync(queue, ct)` → `QueueDeclareOk.MessageCount` (read at v7.3.0). The gauge opens its
> channel with `IConnection.CreateChannelAsync` on the application's connection; a 404 / 403 surfaces as an
> `OperationInterruptedException` whose `ShutdownReason.ReplyCode` is the code, with the channel closed: the next queue
> of the same collection is read on a new channel and failing queues are read last; a connection that is not open
> fails the remaining queues (`connection lost`). Abandon on timeout: the collection waits at most the timeout (default
> 2 s) for the reads (a task on the thread pool, so the SDK's collect thread is never inside RabbitMQ.Client), then
> cancels their token, closes the channel in the background (`CloseAsync(200, …, abort: true)`) and never reuses it;
> while the abandoned read has not returned, later collections send nothing for this registration (the Python / Node.js
> rule). RabbitMQ.Client's automatic recovery does not reopen a channel the application closed, so closing it cannot
> block the connection's recovery (the Go `Config.Recovery` problem does not apply). Several registrations share one
> instrument. Recorded .NET behaviour of the gauge's last value: OpenTelemetry .NET 1.21 exports, for an asynchronous
> instrument with cumulative temporality, only the points observed in the collection (`AggregatorStore.SnapshotCumulative`,
> `src/OpenTelemetry/Metrics/AggregatorStore.cs:407-413` at core-1.21.0), so a queue that stops being read has no
> point, as Go and Python (not the Node.js stale value). Abandon-on-timeout is tested with fakes; the 404 against the
> CI broker in `RabbitMQBrokerTests` and `amqp.queue_depth_gauge` (CI is the first run). A registration holds the
> application's connection and a channel until `Unregister()` / `Dispose()`, and registrations are collected one after
> the other, so N registrations whose reads hang can hold one collection for N times the timeout (documented, review L4).

> **Corrected 2026-12-12 (MX10, review M1 / L6).** Recorded Node.js difference: the gauge's last value stays
> exported. With cumulative temporality sdk-metrics 3.0.0 merges the previous accumulations into every collection and
> never drops an attribute set that was not observed (`TemporalMetricProcessor.cjs` `buildMetrics` / `merge`), so a
> queue read once and then failing keeps its last point, stale; Go's last-value aggregation drops an unobserved series.
> Gap row for the final docs: "Node.js: `otelhelper.rabbitmq.queue.messages` keeps the last value of a queue that
> stops being read (Go and Python: no point); use the diagnostics line." While an abandoned read is still in flight a
> collection sends nothing, and each queue keeps its previous failure kind (`timeout` when it had none), so no new
> line is written for it (chosen over reporting every queue as `timeout`).

> **Corrected 2026-12-12 (MX10, task MX13 part for Node.js).** amqplib's passive declare is `checkQueue(queue)`
> (`QueueDeclare` with `passive: true`; `{ queue, messageCount, consumerCount }`), read at 2.4.4. The gauge opens its
> channel with `connection.createChannel()` of a **promise-API** connection (`ChannelModel` or a recovering one; a
> callback-API connection is refused with a TypeError at registration) and listens to its `error` event, so a 404
> close never reaches the process as unhandled. A 404 / 403 closes that channel: the next queue of the same
> collection is read on a new one; failing queues are read last; a lost connection (`IllegalOperationError`,
> `Channel ended`, a connection-level code) fails the remaining queues of the collection. At the deadline the read
> is abandoned and its channel closed (amqplib rejects the pending `checkQueue`); while an abandoned read has not
> settled, later collections send nothing and have no point. Lines: WARN `queue depth not read for a queue; no point
> until it is read again` with `queue` and `kind` attributes, INFO `queue depth read again for a queue`; the vhost
> attribute comes from `Connection.prototype.open` and is never in a line. Several registrations on one
> MeterProvider share one instrument. With the SDK's cumulative temporality a queue that stops being read keeps its
> last point in later exports (the SDK keeps cumulative last values). Abandon-on-timeout is tested with fakes only;
> the broker 404 case is `amqp.queue_depth_gauge` and `broker.test.cjs` (CI is the first run).

> **Corrected 2026-12-12 (MX8, task MX13 part for Python).** "Python's helper thread closes and reopens its
> connection" while the read is pending cannot hold as written: pika objects are not thread-safe, and the owner
> thread is itself blocked inside `queue_declare` (pika has no per-call timeout). Python therefore:
> - the metric callback posts a request to the owner thread and waits at most `timeout` (2 s); queues not read
>   by then have no point (`timeout` line);
> - while that read is still running, later collections post nothing and have no point (no pile-up of requests);
> - when the abandoned read returns, the owner thread closes its connection, so a late reply never feeds the next
>   collection, and the next collection opens a new connection;
> - a 404 / 403 closes only the channel: the next queue of the same collection is read on a new channel; queues
>   that failed last time are read last; a lost connection fails the remaining queues of that collection;
> - pika's own log records written on the gauge thread are dropped by a filter on the `pika.*` loggers: its
>   WARNING `Received remote Channel.Close (404): ... in vhost '...'` would quote the virtual host (MQ18) and add
>   a second line per missing queue;
> - a read blocked forever (a broker that stops answering without closing the socket) keeps the gauge without
>   points until pika's heartbeat closes the connection; the application is not blocked. **(not verified)**: no
>   test reproduces a silent broker.
>
> `QueueDepth` unit tests cover the abandon-and-reconnect sequence with a fake client;
> `test_queue_depth_gauge_against_the_broker` and `amqp.queue_depth_gauge` cover a real 404. Neither has run yet
> (CI is the first run).

> **Corrected 2026-12-12 (MX6).** Go, read at AMQPGO v1.17.0:
> 1. `Channel.QueueDeclarePassive(name, durable, autoDelete, exclusive, noWait, args)` exists
>    (channel.go:1151); its `Queue.Messages` is the reply's message count, the ready count
>    (types.go:228-232).
> 2. The r4 fallback condition holds from the source. A `Close()` on a channel whose connection is down
>    sets `closeInit` and returns (channel.go:682, :690). The next connection recovery reopens every
>    registered channel in Phase 1 and fails on that one: `reconnectChannel` answers `ErrClosed` for
>    `closeInit` (channel.go:2437-2439; connection.go:1809-1815). It retries until it gives up
>    (connection.go:1827-1829), so the application's connection never recovers. The Go gauge cannot
>    take a connection of its own: it gets the application's `*amqp.Connection`, whose URL is private.
>    So with `Config.Recovery` it **never closes its channel**:
>    - a declare pending at the deadline keeps the channel busy, and later collections skip it until
>      that declare returns (no other request is sent on it, so no reply can be mismatched);
>    - a channel the broker closed (404) is used again only after a change to `StateOpen`, seen
>      through `NotifyStateChange`;
>    - failing queues are read last, so a missing queue does not hide the others;
>    - `Unregister` leaves the channel to close with the connection.
>
>    Without recovery the r2 rule stands: close at the deadline and never reuse; a channel a 404 closed
>    is replaced within the same collection.
> 3. A `Close()` with a declare pending does not hang: `Channel.call` holds no lock while it waits
>    (channel.go:343-382), so both waiters return, at worst with a mismatched reply as an error.
>
> `TestQueueDepthRecoveryAgainstBroker` checks a 404, a connection lost during a declare and
> `Unregister` during an outage, against the CI broker through a TCP proxy. It has not run yet (CI is
> the first run).

> *Corrected 2026-12-04 (r2).*
> 1. *r1 reused the Collector `rabbitmqreceiver` name and keys
>    (`rabbitmq.message.current`, `state=ready`) and claimed that one query
>    would work with either source. That is false: the receiver's metric is a
>    non-monotonic Sum, with queue and vhost as resource attributes and
>    `state` as the data-point attribute (review M4). It also reused a name
>    in a namespace the helper does not own (semconv `naming.md:193-198`,
>    observability H4). r2 uses a helper-owned name (Q4: adopted by the
>    owner, 2026-12-07).*
> 2. *Timeouts: amqp091-go `QueueDeclarePassive` takes no context
>    (AMQPGO/channel.go:1151), and pika blocking calls have no per-call
>    timeout. r2 states the abandon-and-close behaviour, and marks the 2 s
>    default as a chosen value (review M5).*

**Choice.** An opt-in function per language registers one observable gauge,
`otelhelper.rabbitmq.queue.messages`, unit `{message}`, with one data point
per named queue and the attributes `otelhelper.rabbitmq.queue.name` and
`otelhelper.rabbitmq.vhost.name`. The value is the ready count. Mapping to
the receiver: `rabbitmq.message.current{state="ready"}`, per the resource
attributes `rabbitmq.queue.name` / `rabbitmq.vhost.name`. The README documents
it, so a dashboard can union the two sources by relabelling.

The callback runs `queue.declare(passive=true)` per queue, on a channel of
its own, and reads `message_count`. That is ready messages only: a passive
declare does not report unacknowledged messages. Client calls, method names
**(not verified)** per client, task MX13:
- Go `Channel.QueueDeclarePassive`;
- pika `queue_declare(queue, passive=True)`;
- amqplib `checkQueue`;
- .NET `QueueDeclarePassiveAsync`.

A missing queue closes the channel (AMQP 404 channel exception); the gauge
reopens it on the next collection.

- **Channel**:
  - Go, Node.js and .NET open a dedicated channel on the application's
    connection.
  - Python opens a **dedicated pika connection** from the parameters the
    application passes, owned by a **dedicated helper thread**. The metric
    callback (on the SDK's reader thread) never touches the connection: it
    posts a request to the thread and waits for the result with the timeout.
    pika connections are not thread-safe (*corrected 2026-12-05, r3,
    MEDIUM-4*: r2 had the callback use the connection directly).
- **Timeout**: each collection is bounded, with a total default of 2 s.
  The value was chosen, not measured, and is configurable. A call still
  running at the deadline is abandoned:
  - Go runs the declares in a goroutine. At the deadline it closes the whole
    gauge channel, never reusing it, so that a late reply cannot be matched
    to the next request; the next collection opens a new channel.
    *Added 2026-12-07 (r4):* with `Config.Recovery`, a channel that an error
    closed stays in the connection's registry (AMQPGO/connection.go:1196-1205).
    `Close()` on it only sets `closeInit` and returns (channel.go:671-692), and
    a later connection recovery then fails on that channel
    (channel.go:2437-2439, connection.go:1809-1815). From the source, a gauge
    that closes its channel while the connection is down could therefore stop
    the **application's** connection from recovering **(not verified)**. So
    with recovery enabled the gauge never calls `Close()` on a channel that is
    already closed: it skips collections until the library has reopened it.
    A connection lost between the check and `Close()` is a remaining race.
    MX13 tests both; if either blocks recovery, the Go gauge uses a connection
    of its own without `Config.Recovery`, as Python does.
  - Python's helper thread closes and reopens its connection.
  - Node.js and .NET close the channel / cancel the token.

  Abandon-on-timeout is **(not verified)** per client (Go: that closing a
  channel with a pending `QueueDeclarePassive` returns an error to the waiter
  and leaves the connection usable; pika: that the owner thread can close
  while blocked). Task MX13 verifies it. The next collection reopens. Queues that are not read in time have no data
  point.
- **Diagnostics**: one line per queue and failure-kind change (missing queue,
  access refused, timeout, connection lost), and one on recovery. The line
  prints the queue name, never credentials.
- **Never** consumes, acks, purges, or declares non-passively.

**Justification.** Ruling R8. A passive declare is the only read that needs
no management plugin and cannot change the queue. A helper-owned name avoids
two incompatible metrics under one name.

**Trade-offs.** Ready count only. One round trip per queue per collection.
Dashboards that also use the receiver need a relabel.

**When it would be wrong.** Applications need unacknowledged counts, or the
platform runs the receiver everywhere (then the utility is redundant).

**Reversal action.** Rename the metric (breaking, CHANGELOG), or deprecate
the utility in favor of the receiver.

**Alternatives.**
- The receiver's name and keys (r1): rejected (M4/H4).
- A background poller with a cached value: rejected (stale values, a thread
  per language).
- The management HTTP API: rejected (plugin, credentials).

## MQ-D14 — Metrics recorded by the helper

> **Corrected 2026-12-14 (MX14, owner ruling).** The send points of a publish to the default exchange carry the routing
> key as `messaging.destination.template` (the MQ-D6 note of the same date), except `amq.gen-`,
> `amq.rabbitmq.reply-to` and an empty key, which keep `amq.default`. The process points are unchanged (the queue, else
> the exchange). *Go review L1:* the Go RabbitMQ instruments now carry the semconv v1.45 briefs as descriptions, as
> .NET and every Kafka package do. Bucket bounds are not asserted by the parity harness (no field for them); the unit
> tests of each package check them.

> **Corrected 2026-12-14 (MX14, Python and Node.js reviews L1, L2).** The Python and Node.js RabbitMQ instruments carry
> the semconv v1.45 briefs as descriptions too. In Node.js the `messaging.client.sent.messages` and
> `messaging.client.consumed.messages` counters of both packages are integer instruments (`ValueType.INT`), as the
> semconv instrument types say; Python's counters take the value type of what is added (always `1` or the batch size).
> Python passes `kafka.exemplars` (the points are recorded with their span current); Node.js keeps
> `skip:no-upstream-node-exemplars`.

> **Corrected 2026-12-12 (MX12).** .NET RabbitMQ records the two send points after `BasicPublishAsync` completes and
> the two process points after the handler, each with `Activity.Current` set to its span (exemplars name it, unit tests
> check the span id), with fresh `TagList`s that are never changed after the record; the destination is the template,
> else the exchange (`amq.default`), never the routing key or the composite name (MQ-D14 MX6 correction).

> **Corrected 2026-12-12 (MX11).** .NET records the points with the span current: the send points on the awaiting
> continuation of `ProduceAsync` (the flow where the send activity is current) or on the delivery thread with the send
> activity made current (MQ-D24), the process points inside the wrapper (an activity the handler left current is
> swapped out for the record and the duration). Each point gets its own `TagList`. Histogram buckets come as
> `InstrumentAdvice` on the instruments. Tests: `KafkaPackageTests` reads `Activity.Current` in a `MeterListener` at each
> measurement.

> **Corrected 2026-12-12 (MX9).** Node.js records every point with the send or process span's context passed
> explicitly (`record(value, attributes, ctx)`), so exemplars name it once the Node.js SDK records them; today
> none are recorded (the parity runner writes `exemplar: none`).

> **Corrected 2026-12-12 (MX6, coordinator ruling on review H1).** The table's fallback "else
> `messaging.destination.name`" is wrong for RabbitMQ. When no template applies, that name is the
> composite `{exchange}:{routing key}`, which brings the routing key's cardinality into the metrics,
> against "never the composite destination name" below. This happens for an anonymous or temporary
> queue, and for a delivery whose queue is unknown.
>
> The rule: when no template applies, RabbitMQ points carry `messaging.destination.template` = the
> exchange (`amq.default` for the default exchange), never the routing key or the composite name. The
> spans keep their composite `messaging.destination.name` and no template. Go:
> `metricDestination(template, exchange)` in `go/ext/otelrabbitmq/telemetry.go`. Test:
> `TestProcessMetricsWithoutTemplateUseTheExchange` (routing keys `rk-1` / `rk-2`, one series).

> *Corrected 2026-12-04 (r2).* r1 did not require metrics to be recorded in
> the span's context. Exemplars would then name the parent, as in A43/A60
> (observability H2/H3). It did not record the Node.js no-exemplar gap, and
> it did not define where `messaging.client.operation.duration` ends per
> client (observability M6; now MQ-D24). The .NET contrib-meter and
> decorator-stopwatch text is moot.

**Choice.** The four semconv metrics of MQ10 go on the helper's
MeterProvider, under the meter scope of MQ-D16. Histogram buckets are
`[0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1, 2.5, 5, 7.5, 10]`
(SC45/messaging-metrics.md:57,371). Recording rules:
- Metrics are recorded sampled or not. Tests run with `always_off` and the
  traces exporter `none`, as MongoDB MG-D6.
- Each measurement is taken **with its send or process span current** (the
  context passed explicitly where the API takes one), so an exemplar names
  that span.
- Node.js metrics carry no exemplars today (`docs/site/library/overview.md:43,137`;
  `nodejs/README.md:221`): a recorded difference (MQ19). The MX15 Node.js
  exemplar cell is NA.

Attributes:

| Metric | Attributes |
|---|---|
| `messaging.client.operation.duration` (send) | `messaging.system.name`, `messaging.operation.name`, `messaging.operation.type`, `messaging.destination.template` when one applies (MQ-D6), else `messaging.destination.name`; `server.address`, `server.port`; `error.type` on failure |
| `messaging.client.sent.messages` | `messaging.system.name`, `messaging.operation.name`, the destination as above, `server.address`, `server.port`, `error.type` on failure |
| `messaging.client.consumed.messages` | `messaging.system.name`, `messaging.operation.name` (`process`), the destination as above, `messaging.consumer.group.name` (Kafka, when set), `server.address`, `server.port` |
| `messaging.process.duration` | as consumed, plus `error.type` on failure |

Other rules:
- RabbitMQ metrics therefore carry the template, never the composite
  destination name.
- `messaging.destination.partition.id` is left off (adopted by the owner, Q5,
  2026-12-07).
- `consumed.messages` counts messages given to a process span; a polled
  message that is never handed to the wrapper is not counted (documented).
- The duration end points are in MQ-D24. Parity compares names, attribute
  sets and counts, not durations.
- `OTEL_HELPER_DISABLED_METRICS` can drop any of the four.

**Justification.** No upstream records the four with v1.45 keys and mapped
`error.type`. Gateway span metrics see sampled spans only. Exemplars must
lead to the messaging span.

**Trade-offs.** Four more series families per destination. No per-partition
view. No Node.js exemplars.

**When it would be wrong.** Consumers need per-partition throughput from the
application.

**Reversal action.** Add `messaging.destination.partition.id` behind an
option, or stop recording a metric, with a CHANGELOG note.

**Alternatives.** Span metrics only: rejected (sampling bias).

## MQ-D15 — Kafka message key off by default (R7)

> **Corrected 2026-12-14 (MX14, Node.js review L1, L2).** Node.js decodes a byte key with `TextDecoder('utf-8',
> { fatal: true, ignoreBOM: true })`: a leading U+FEFF is part of the key, as Go, Python and .NET keep it (it was
> stripped). Tombstone (MQ4): kafkajs writes a message whose `value` is `undefined` as a null value (its encoder tests
> `value == null`), so the Node.js send span sets `kafka.message.tombstone=true` for `undefined` as for `null`; an
> empty value is not a tombstone. Parity case `kafka.tombstone`.

> *Corrected 2026-12-04 (r2, review LOW).* r1's "256 characters" was
> ambiguous: UTF-16 units in .NET, code points in Python. r2 defines it as
> code points. r2 also adds a note on message and correlation ids. The .NET
> contrib removal is moot.

**Choice.**
- The option is off by default: Go `WithMessageKey()`, Python
  `record_message_key=True`, Node.js `{ recordMessageKey: true }`, .NET
  `KafkaOptions.RecordMessageKey`. It applies to the instrumentation (send)
  and to the process call.
- When on: a key whose bytes decode as valid UTF-8 is recorded, cut to its
  first 256 Unicode code points without splitting one.
- A null key or a non-UTF-8 key → unset. Semconv: when there is no canonical
  string form, omit the key (SC45/kafka.md:636).
- Spans only, never metrics or records.

Note: RabbitMQ `messaging.message.id` and
`messaging.message.conversation_id` stay on spans by default (semconv
Recommended; owner, Q10, 2026-12-07) and are never on metrics. Message ids are
usually generated identifiers, and correlation ids are request-scoped. An
application that puts business identifiers in them exports those identifiers: the
package READMEs warn about it (MX17).

**Justification.** Ruling R7: keys often carry business identifiers.

**Trade-offs.** Debugging partitioning issues needs the option.

**When it would be wrong.** Keys are known to be non-sensitive in most
deployments.

**Reversal action.** Flip the default in the four languages (CHANGELOG).

**Alternatives.** Hashing the key: rejected (the hash of a small id space is
reversible).

## MQ-D16 — Instrumentation scope names (R9, owner ruling 2026-12-04)

> **Corrected 2026-12-12 (MX11).** The .NET **(not verified)** item is verified at OpenTelemetry .NET core-1.21.0: the
> OTLP exporter writes `ScopeSpans.schema_url` from `ActivitySource.TelemetrySchemaUrl`
> (`ProtobufOtlpTraceSerializer.cs:248-251`) and `ScopeMetrics.schema_url` from `Metric.MeterSchemaUrl`
> (`ProtobufOtlpMetricSerializer.cs:183,216`). The package creates its `ActivitySource` and `Meter` with
> `ActivitySourceOptions` / `MeterOptions` (`Version` = the package version without build metadata, the core's
> `HelperVersion.Of`; `TelemetrySchemaUrl` = 1.45.0). The parity case `kafka.scope_and_schema` asserts both.

> **Corrected 2026-12-12 (MX9).** Node.js: `InstrumentationBase` asks its tracer without a schema URL, so the
> package binds it to a tracer provider wrapper that adds `https://opentelemetry.io/schemas/1.45.0` to every
> `getTracer`; the meter gets it through the core registry's `meterSchemaUrl`, and the scope name through the
> registry's re-scoping (the `-mongo` model). The scope constant is local to the package; the core is not
> changed.

> *Amended 2026-12-04 (owner ruling, after r1 was written):* the convention is
> `StaffOps.OtelHelper.<Package>` for every opt-in package. r1 proposed
> `otel-helper.kafka` / `otel-helper.rabbitmq`; that choice is withdrawn.
>
> *Corrected 2026-12-04 (r2, .NET ruling):* the r1-amendment table of .NET
> upstream scopes "that cannot be re-scoped" (`OpenTelemetry.Instrumentation.ConfluentKafka`,
> `RabbitMQ.Client.Publisher` / `.Subscriber`) is moot: those spans are no
> longer emitted (MQ-D20). The finding still holds as a fact: `Activity.Source`
> is read-only, and re-emitting a span changes its id. It is why MQ17 keeps
> the native sources off instead of trying to rename them.

**Choice.**
- Every messaging span and metric, in Go, Python, Node.js and .NET, uses the
  scope `StaffOps.OtelHelper.Kafka` or `StaffOps.OtelHelper.RabbitMQ`.
- The scope version is the package version, and the schema URL is the one in
  MQ-D4. In .NET this is
  `new ActivitySource(new ActivitySourceOptions(name) { Version, TelemetrySchemaUrl })`,
  and the matching `Meter` options **(not verified)**: that the OTel .NET 1.21
  exporter emits the schema URL. Task MX11 checks it.
- In .NET the scope strings equal the NuGet package ids.
- Queries for the lab: TraceQL `{ instrumentation.name =~ "StaffOps.OtelHelper.(Kafka|RabbitMQ)" }`
  (docs, MX17).

**Justification.** The owner convention and R9: one string per package, the
same in every language, so the lab selects by scope.

**Trade-offs.** In Go, Python and Node.js the scope string does not follow
the language's package naming.

**When it would be wrong.** A backend or policy requires package-path scope
names.

**Reversal action.** Rename in the four languages in one release (breaking,
MQ16; CHANGELOG).

**Alternatives.**
- `otel-helper.*` (r1): superseded by the convention.
- Per-language package paths: rejected by R9.

## MQ-D17 — Guard against double instrumentation

> **Corrected 2026-12-12 (MX12).** .NET RabbitMQ, as implemented: `AddOtelHelperRabbitMQ()` starts, when the tracer
> provider is built, one listener per process on `RabbitMQ.Client.Publisher` and `.Subscriber` whose `Sample` returns
> `None` (the MX11 technique); an activity another listener created writes one line per sink naming the source; the
> helper's spans stay. Tested with a stand-in listener (unit) and with a real second subscriber against the CI broker:
> on a `UseOtelHelper()` factory the received `traceparent` is the helper's send span; on a connection made before
> `UseOtelHelper()` the native injector writes its own span over it. Cost (review L3): the guard's listener makes
> RabbitMQ.Client's `PublisherHasListeners` / subscriber check true, so with `None` from every listener there is no span
> and no header write, but RabbitMQ.Client still resolves its tracing options per publish and parses the trace headers of
> each delivery.

> **Corrected 2026-12-12 (MX11).** .NET Kafka, as implemented. The listener technique is verified at runtime v11.0.0:
> `ActivitySource.NotifyActivityStart` calls `ActivityStarted` of every listener of the source
> (`ActivitySource.cs:518-529`), so a listener whose `Sample` returns `None` sees the contrib's activities only when
> another listener creates them, and creates none itself; `AddOtelHelperKafka()` starts one such listener per process
> on `OpenTelemetry.Instrumentation.ConfluentKafka` and writes one line per sink. "Not wrapped" has no .NET case: no
> helper API takes an existing producer or consumer. A consumer whose type is in the contrib's namespace, passed to
> `ProcessAsync`, writes one line and still gets the span (as Go's `Process`). Not tested against the real contrib
> package (not a dependency): the tests use stand-ins.

> **Corrected 2026-12-12 (MX10).** Node.js RabbitMQ, as implemented: `setup()` rejects contrib
> `@opentelemetry/instrumentation-amqplib` passed next to the package (`coveredInstrumentations`, the `-redis`
> model). A patch target already wrapped by another instrumentation (shimmer `__wrapped`, not one of the package's
> wrappers) leaves its whole file unpatched with one diagnostics line; a target the package wrapped itself is not
> wrapped again. Not tested against the real contrib package (not a dependency): the tests use a stand-in wrapper.

> **Corrected 2026-12-12 (MX9).** Node.js Kafka, as implemented: `setup()` rejects contrib
> `@opentelemetry/instrumentation-kafkajs` through the result's `coveredInstrumentations`. A
> `Kafka.prototype.producer` / `consumer` already wrapped by another instrumentation (shimmer `__wrapped`, not the
> package's own marker) at patch time → nothing patched, one line. Added: another instrumentation that wraps the
> method **after** the package is seen when a producer or consumer is built (the method found on the client is
> not the package's wrapper): that object is left to it, one line. Not tested against the real contrib package
> (not a dependency): the tests use a shimmer-shaped stand-in. `withProcessSpan()` inside the automatic
> `eachMessage` span of the same message object reuses it.

> **Corrected 2026-12-12 (MX8).** Python RabbitMQ row: the check is not only at `instrument_rabbitmq()`. Each
> patched call reads contrib's instrumentor singleton (`PikaInstrumentor._instance` /
> `AioPikaInstrumentor._instance`, `_is_instrumented_by_opentelemetry`), only when its module is already
> imported, so contrib enabled before or after the helper turns the helper's paths for that client off (no send
> span, no injection, no process span), with one line per client. `instrument_rabbitmq()` itself returns True
> when it patched a client. Not tested against the real contrib packages (not dependencies): the tests use
> stand-ins.

> **Corrected 2026-12-12 (MX7).** Python Kafka, as implemented: a client whose type comes from the module
> `opentelemetry.instrumentation.confluent_kafka` (contrib's proxies), or contrib's
> `ConfluentKafkaInstrumentor().is_instrumented_by_opentelemetry` true when that module is already imported, makes
> `instrument_*` / `kafka_*` return the client unwrapped with one line per process. Not tested against the real
> contrib package (it is not a dependency); the tests use stand-ins. A client already wrapped by the helper is
> returned as it is, and a `process()` inside a running process span for the same message object reuses it.

> **Corrected 2026-12-12 (MX5).** The Go Kafka row's **(not verified)** item is verified at FRANZ
> v1.22.4: `client.OptValue(kgo.WithHooks)` returns `[]any{[]kgo.Hook(cfg.hooks)}`
> (`pkg/kgo/client.go:319-320`), and `HookNewClient` runs before any client goroutine
> (`client.go:599-605`), so the helper reads it there and compares each hook's package path with
> `github.com/twmb/franz-go/plugin/kotel` (the helper's own hook is skipped). A kotel hook turns the
> helper's send hooks off for that client, with one line; `Process` still works. Not tested against the
> real kotel package (it is not a dependency); the test uses a stand-in type.

> *Corrected 2026-12-04 (r2, .NET ruling).* The r1 .NET rows assumed the
> helper subscribed the upstream sources. They are rewritten: the helper
> subscribes neither, and it warns when something else does.

> *Corrected 2026-12-07 (r4, MEDIUM-E).* The choice said the helper always
> stands down. The .NET RabbitMQ row never did; the exception is now stated.

**Choice.** When an upstream instrumentation of the same client is active,
the helper's automatic span paths for that client stay off, and one
diagnostics line names the upstream. **Exception, .NET RabbitMQ:** the
helper's spans stay and the native spans are warned about. Its send and
process spans come from calls the application makes on purpose (`PublishAsync`,
the consumer decorator), the native sources can be subscribed by any component
at any time, and on a helper-configured factory they cannot write headers
(MQ-D20). In Python and Go the upstream keeps
working. Node.js keeps its fail-fast pattern for misuse in code.

| Language | Detected | Action |
|---|---|---|
| Go Kafka | a `kotel` hook in the client's hooks: `client.OptValue(kgo.WithHooks)`, with the hook's type from package `github.com/twmb/franz-go/plugin/kotel`. **(not verified)** that `OptValue` returns the hooks; MX5 | the helper hooks do nothing for that client; one line |
| Go RabbitMQ | none possible (no upstream exists) | — |
| Python Kafka | contrib `ConfluentKafkaInstrumentor().is_instrumented_by_opentelemetry`, or a proxy from contrib passed in | `instrument_*` returns the object unwrapped; one line (`warn_foreign`, `_db_status.py:131`) |
| Python RabbitMQ | contrib `PikaInstrumentor` / `AioPikaInstrumentor` active | `instrument_rabbitmq()` returns False for that client; one line |
| Node.js | a raw `KafkaJsInstrumentation` / `AmqplibInstrumentation` in `setup({instrumentations})` → `setup()` throws (as `-redis`). A prototype already wrapped by another instrumentation (shimmer `__wrapped`) at patch time → not patched, one line | |
| .NET Kafka | a producer or consumer built with the contrib's `AsInstrumented*Builder` passed to the helper (type name check); or the contrib source `OpenTelemetry.Instrumentation.ConfluentKafka` emitting activities (seen by a helper `ActivityListener` whose `Sample` returns `None`, so it causes no activity by itself; **(not verified)**, MX11) | not wrapped; one line |
| .NET RabbitMQ | activities from `RabbitMQ.Client.Publisher` / `.Subscriber` (same listener technique: someone else subscribed them, e.g. `RabbitMQ.Client.OpenTelemetry`'s `AddRabbitMQInstrumentation`). The helper's guard listener makes `PublisherHasListeners` true, which is harmless: with `Sample=None` the source still creates no activity, and nothing is injected (MQ-D20) | one line, naming the double spans; the helper's spans stay. On helper-configured factories the native spans **cannot propagate** (no-output propagator, MQ-D20), so the trace stays correct; on other factories the native injector can overwrite `traceparent`: warned. The README says to remove the other subscription |
| All | the helper's wrapper and automatic path on one message (e.g. Node.js `withProcessSpan` inside an automatic `eachMessage` span; Python `process()` inside an automatic callback span) | the inner call reuses the active helper process span for the same message (no second span) |

Not detectable: eBPF zero-code instrumentation (OBI, Go auto-instrumentation)
that injects at the socket level. The READMEs document it.

**Justification.** Two injections overwrite `traceparent` and re-parent the
consumer on the inner span. Repository precedent: `warn_foreign`, the
`-redis` rejection.

**Trade-offs.** In Python and Go the helper silently falls back to the
upstream's shape, with one line only. With .NET RabbitMQ the double spans are only
warned about.

**When it would be wrong.** Users rely on the helper to disable the upstream.

**Reversal action.** Make the helper uninstrument the upstream where its API
allows (Python `uninstrument()`), with a CHANGELOG note. For .NET RabbitMQ,
make `PublishAsync` and the decorator pass through without a span while native
activities are seen, and drop the exception from MQ17.

**Alternatives.** Refuse to start (throw) everywhere: rejected (contract
principle 8).

## MQ-D18 — No secrets, no payload

**Choice.** Never recorded:
- payloads;
- header values other than the propagation keys;
- `messaging.url` or any URL;
- userinfo, passwords, and SASL / TLS settings;
- the AMQP vhost, except as `otelhelper.rabbitmq.vhost.name` on the MQ-D13
  gauge;
- broker error text on spans.

`server.address` comes from parsed host fields, never from a URL string.
Diagnostics lines print queue and topic names and error kinds, never
configuration maps. Tests assert absence with secret sentinels in the URI,
the SASL config, the headers and the payload (as `go/ext/otelredis/redis_test.go`
does for values).

**Justification.** AGENTS.md "Helper diagnostics". amqplib contrib's
`messaging.url` masks only the password (`censorPassword`,
JSC/instrumentation-amqplib/src/utils.ts:68-69) and keeps the user and the
vhost.

**Trade-offs.** No vhost on spans.

**When it would be wrong.** A consumer needs the vhost on spans.

**Reversal action.** Add the vhost to spans behind an option, under an
`otelhelper.` key (v1.45 defines no vhost span attribute), with a CHANGELOG
note.

**Alternatives.** Masked URLs: rejected (masking rules drift).

## MQ-D19 — .NET: the OTel core 1.21.x dependency

> *Corrected 2026-12-04 (r2, .NET ruling).* r1 bumped the .NET core to 1.21
> **for** the ConfluentKafka alpha. It owned the bump in task MX3 and
> referenced the alpha exactly. With helper-owned .NET spans the alpha is
> gone. Re-checked: the 1.21 line is still needed, for a different reason.
> The semconv v1.45 migration ties the schema bump to it: core 1.20.1
> declares semconv 1.44.0, and core 1.21.0 declares 1.45.0
> (`src/OpenTelemetry/SemanticConventionsVersion.cs:8`, cited in
> `specs/semconv-v1.45/design.md:46`). SV-D1 lands the schema literal
> `1.45.0` together with the 1.21 bump, because a 1.45.0 helper on 1.20.1
> triggers the C6 schema-merge conflict when an application calls
> `AddService` (`specs/semconv-v1.45/design.md:54-69`). r1's bump list also
> missed `OpenTelemetry.Exporter.InMemory` and the demo lock files (review
> LOW). Both now belong to that task.

> *Corrected 2026-12-05 (r3, review round 2 HIGH-4, coordinator decision).*
> r2 said that A64/SV-D1 owns the bump, while semconv SV-D1 said that A62
> (R6) owns it, which is circular. The coordinator decided that **A64 task
> SM2 owns it**, with the full package list, `OpenTelemetry.Exporter.InMemory`
> and the demo lock files. The coordinator aligns SV-D1 and ADR-018. Nothing
> on the messaging side frames the bump as A62's or R6's.

> *Note 2026-12-07 (r4, MEDIUM-D).* ADR-018 is aligned (amendment of
> 2026-12-05, item 2). Two places in `specs/semconv-v1.45/` are not yet: SV-D1
> item 2 ("owned by A62") and SM2's own row, which lists the bump as a
> dependency. MX2 (c) checks both.

> *Closed 2026-12-07 (r4.1).* Both are aligned since semconv r3: SV-D1 item 2 says
> "SM2 owns that bump" and lists the packages, and SM2's row contains the bump
> (`Exporter.InMemory` and the demo lock files included) and depends on SM1 only.

**Choice.** The messaging packages do not own the bump. A64 task **SM2**
(`specs/semconv-v1.45/`) moves every .NET OpenTelemetry package,
`OpenTelemetry.Exporter.InMemory` and the demo lock files to 1.21.x. The
messaging packages depend on that change. The messaging
packages declare schema `1.45.0` (MQ-D4), so they build only after that
change. They reference no OpenTelemetry instrumentation package; only the
core and `Confluent.Kafka` / `RabbitMQ.Client`. Task MX3 becomes "verify
that A64's bump is in, and that the messaging packages build and test on
it".

**Justification.** A schema URL of 1.45.0 on a core that declares 1.44.0
conflicts at resource merge (SV-D1). One owner for one dependency change.

**Trade-offs.** The .NET messaging packages wait for A64.

**When it would be wrong.** A64 slips while the messaging packages are ready.

**Reversal action.** Ship the .NET messaging packages with schema `1.44.0`
on core 1.20.1 and the v1.45 keys, with a recorded mixed state, until SM2
lands. The bump itself stays with SM2.

**Alternatives.** The bump for the alpha (r1): superseded.

## MQ-D20 — .NET: upstream tracing off, helper-owned spans

> **Corrected 2026-12-12 (MX12).** As implemented: `UseOtelHelper()` assigns a new `ConnectionTracingOptions` whose
> public read/write members other than `Propagator` are copied from the existing one (reflection, so a member a later
> 7.x adds is kept), with `Propagator` = one process-wide `DistributedContextPropagator.CreateNoOutputPropagator()`
> (it writes nothing even for a recorded activity: unit test); a different propagator the application had set writes
> one line naming its type. A connection made before the call keeps its own copy (broker test).

> *Replaced 2026-12-04 (r2, .NET ruling).* r1's MQ-D20 was ".NET outbox:
> helper-owned send span". Inside an outbox scope, the helper started its own
> PRODUCER activity and called the contrib/native send within
> `SuppressInstrumentationScope`, because the upstream send spans take
> `Activity.Current` as parent and expose no parent/link API (RMQN: the
> `linkedContext` overload is internal, RabbitMQActivitySource.cs:288-304).
> A spike was planned, with a two-span fallback. With every .NET span
> helper-owned, outbox sends follow MQ-D9 like the other languages, so that
> decision is withdrawn. What replaces it is how the upstreams are kept
> silent.

> *Corrected 2026-12-05 (r3, review round 2 HIGH-3).* r2 left the native
> injection as a spike, with a conditional fix. Answered at v7.3.0: the native
> publish path injects only when **it** has a send activity
> (RMQN/Impl/Channel.BasicPublish.cs:169-183; header population :446-449;
> injector :478-493). With no listener there is no activity and no
> injection. But if anything else subscribes `RabbitMQ.Client.Publisher`, the
> native injector writes its own `traceparent` over the helper's. r3 removes
> the conditional and installs a no-output propagator unconditionally.

**Choice.**
- **Confluent.Kafka**: has no tracing of its own. The helper does not
  reference the contrib, so there is nothing to turn off.
- **RabbitMQ.Client 7.3**:
  - The helper never calls `AddSource` for `RabbitMQ.Client.*`, so with no
    other subscriber the native `ActivitySource`s create no activities.
  - On every **helper-configured** factory, one on which the application
    called `factory.UseOtelHelper()`, the helper sets
    `ConnectionTracingOptions.Propagator = DistributedContextPropagator.CreateNoOutputPropagator()`,
    unconditionally (RMQN/ConnectionTracingOptions.cs:36-86; used by the
    injector, RabbitMQActivitySource.cs:177-193). Native spans that another
    component enables can then exist, but they never write headers.
  - *Added 2026-12-07 (r4, MEDIUM-C).* `UseOtelHelper()` must run before the
    first connection: each `CreateConnectionAsync` copies `TracingOptions`
    (RMQN/ConnectionFactory.cs:691), so a later call reaches only later
    connections, and an application that assigns `TracingOptions` afterwards
    undoes it. It assigns a new `ConnectionTracingOptions` that keeps the
    application's other members and replaces `Propagator`; replacing a
    propagator the application had set writes one diagnostics line.
    `AddOtelHelperRabbitMQ()` configures no factory (MQ-D3).
  - On a factory the helper did not configure, the guarantee does not hold.
    MQ-D17 warns when native activities appear.

**Justification.** The .NET ruling. It gives one code path, one scope and one
failure rule.

**Trade-offs.** Depends on a RabbitMQ.Client setting whose name can change in
a minor. The helper's spans and any native spans an application re-enables
would coexist (warned), without propagating. Applications must call
`UseOtelHelper()` on each factory, before its first connection, for the
guarantee.

**When it would be wrong.** A RabbitMQ.Client release removes or ignores
`ConnectionTracingOptions.Propagator`.

**Reversal action.** Make the helper's publish path write its headers after
the native injector runs (wrap the properties object at send), or require
the application's factory through the helper. Record it here.

**Alternatives.** Keep the native spans (r1): superseded by the owner ruling. Set the
propagator only after a conflict is detected (r2): rejected, because detection
is after the fact. Have `AddOtelHelperRabbitMQ()` decorate an
`IConnectionFactory` registered in the container: rejected, it would miss
factories built by hand and depend on registration order.

## MQ-D21 — Parity fixture kinds and CI brokers

> **Corrected 2026-12-12 (MX12).** The .NET RabbitMQ runner (`AmqpMessageAsync` in
> `dotnet/StaffOps.OtelHelper.ParityDriver/AmqpMessage.cs`) creates the broker objects on a factory the helper did not
> configure, before the helper exists, then publishes with `PublishAsync` on a channel of `CreateOtelHelperChannelAsync`
> (`broker_failure`: confirmation tracking on, so the `reject-publish` nack is a `PublishException`), reads with a raw
> `BasicGetAsync` and hands the delivery to `ProcessAsync`. The 18 .NET `amqp_message` statuses are `pass` (CI is the
> first build and run).

> **Corrected 2026-12-12 (MX11).** The .NET Kafka runner (`KafkaMessage.cs` of the parity driver) reads the sent
> message as Python does (a consumer with `group.id` = `parity-group`, assigned the sent partition at the sent offset)
> and hands it to `ProcessAsync`; the fire-and-forget scenario is `Produce(…, handler)`, the runner waiting for the
> handler. The `MESSAGE_TOO_LARGE` route is librdkafka's (Confluent.Kafka 2.11.0 bundles librdkafka 2.11.0, the version
> Python's correction read). The 16 .NET `kafka_message` statuses are `pass`; CI is the first build and run.

> **Corrected 2026-12-12 (MX9, review L6).** In the MX9 note below, "the retrier rejects at once with the
> protocol error as `cause`" is wrong: for code 10 the send rejects with the `KafkaJSProtocolError` itself
> (`bail`, MQ-D11 correction of the same date).

> **Corrected 2026-12-12 (MX10).** The Node.js RabbitMQ runner (`kindAmqpMessage` in
> `nodejs/test/parity/driver.cjs`) calls `setup()` with the package first and requires amqplib after it, so
> `lib/connect.js` is patched on load (the configured address); step 1 then runs on its own connection under
> `suppressTracing()`, which the package honours on sends, so nothing of it reaches the snapshot. The process step
> reads with the raw `get` of a channel and hands the delivery to `withProcessSpan()`; the cancelled handler throws an
> `AbortError`. The 18 Node.js `amqp_message` statuses are `pass` (CI is the first run).

> **Corrected 2026-12-12 (MX9).** The Node.js Kafka runner (`kindKafkaMessage` in `nodejs/test/parity/driver.cjs`)
> receives with a group consumer of `parity-group` through `eachBatch` (no automatic span) and hands only the
> message at the sent partition and offset to `withProcessSpan()` with the consumer, as Go does with `Process`.
> The automatic `eachMessage` path cannot take per-call links or the case's ambient span, so it is covered by the
> package's unit and broker tests, not by the parity cases. The raw send of `duplicate_traceparent` runs in a
> context that suppresses tracing. The `MESSAGE_TOO_LARGE` route for kafkajs, read at KJS 2.2.4: no client-side
> size check, code 10 is `retriable: false` (`src/protocol/error.js`), so the retrier rejects at once with the
> protocol error as `cause`. The live proof is the CI run of `kafka.broker_error_message_too_large` and
> `kafka.fire_and_forget_failure` (not run on the owner's machine).

> **Corrected 2026-12-12 (MX7).** The Python Kafka runner (`kind_kafka_message`) reads the sent message with a
> `kafka_consumer()` that has `group.id` = `parity-group` but is **assigned** the sent partition at the sent offset
> (no group join, no commit), where Go's runner joins the group; the snapshot is the same. The send of every
> scenario serves its delivery report with `flush()`. The `MESSAGE_TOO_LARGE` route for librdkafka, read at
> librdkafka v2.11.0 `rd_kafka_handle_Produce_error`: code 10 is not in its retry table, so the record fails with
> code 10, and the client's own limit (`message.max.bytes`, 1 000 000 by default) passes a 2 KiB record. The live
> proof is the CI run of `kafka.broker_error_message_too_large` and `kafka.fire_and_forget_failure`.

> *Corrected 2026-12-04 (r2).*
> 1. *Release gates: r1 said the release gates fail on `xfail:*` and
>    `skip:<task>` in every language. That is wrong. Go and Python fail only
>    on `skip:A…` (`parity/README.md:135-146`;
>    `python/tests/test_parity.py:440-443`), Node.js only on `skip:B`, and
>    only .NET on `xfail:*`, `skip:phase-c` and `skip:C<n>`. So `xfail:MX*`
>    would pass silently at a Go/Python/Node.js `0.3.0` tag (review B1).*
> 2. *The apache/kafka image needs the full KRaft environment set as soon as
>    any `KAFKA_*` variable is set, plus a health command (review M10).*
> 3. *The `MESSAGE_TOO_LARGE` record must be incompressible and sent without
>    compression (observability M7).*
> 4. *New cases: duplicate traceparent, anonymous queue, fire-and-forget
>    failure.*

> **Corrected 2026-12-12 (MX4).** What MX4 landed differs from the text below in
> four points; `parity/README.md` "Messaging cases" is the contract.
> 1. *Gate variables:* `PARITY_KAFKA_BOOTSTRAP` and `PARITY_RABBITMQ_URI`, not
>    `KAFKA_TEST_BOOTSTRAP` / `RABBITMQ_TEST_URI`: the `PARITY_` prefix of the MongoDB
>    gate (`PARITY_MONGO_URI`, MG-D8 correction (a)), which the runners pass to the
>    drivers. `PARITY_REQUIRE_KAFKA` / `PARITY_REQUIRE_RABBITMQ` as below.
> 2. *KRaft set, checked against `apache/kafka:4.4.0`* (`docker/examples/README.md:38`
>    and the single-node plaintext compose file at the tag): the example also sets
>    `KAFKA_SHARE_COORDINATOR_STATE_TOPIC_REPLICATION_FACTOR=1`,
>    `KAFKA_SHARE_COORDINATOR_STATE_TOPIC_MIN_ISR=1` and `KAFKA_LOG_DIRS`, added in CI.
>    `docs/getting-started/docker.md:123-126`, cited below, does not exist at 4.4.0 (the file has 76 lines).
>    RabbitMQ is `rabbitmq:4.4.1-alpine`.
> 3. *Shapes:* the scenario list adds options instead of scenarios for cancellation
>    (`handler_failure` + `handler_error: cancelled`), the invalid outbox map
>    (`stored_context`), duplicates (`duplicate_traceparent`), the anonymous queue
>    (`queue`) and the default exchange (`exchange`); the expected snapshot adds
>    `message_headers` (sorted names, repeats kept), `handler_baggage` and `dump`
>    (MQ18, asserted with `not_contains`); parent and link roles are `span:<i>`, `app`,
>    `consumer`, `stored`, `extra:<i>`, `root`, `other`. The Go schema is in
>    `go/internal/paritytest` (moved there by MongoDB MT4), and the Go ext runners
>    call `paritytest.RunBrokerCases`.
> 4. *Per-client verification of `MESSAGE_TOO_LARGE` and of the `reject-publish` nack*
>    moves to the package tasks (MX5–MX12): at MX4 no language has a runner, so the
>    cases `kafka.broker_error_message_too_large`, `kafka.fire_and_forget_failure` and
>    `amqp.confirm_nack_broker_nack` prove it per client when their status flips to
>    `pass` (a client-side check firing first gives another `error.type` and fails
>    them).

> **Corrected 2026-12-12 (MX5).** franz-go side of item 4, read at FRANZ v1.22.4: a broker answer with
> code 10 becomes `kerr.MessageTooLarge` wrapped with `fmt.Errorf` (`pkg/kgo/sink.go:1151-1153`), and the
> client's own size checks return the same `kerr.MessageTooLarge` (`producer.go:661-666`,
> `sink.go:1798`), so `errors.As` gives `MESSAGE_TOO_LARGE` either way; the default limits
> (`BrokerMaxWriteBytes` 100 MiB, `ProducerBatchMaxBytes` about 1 MB) let a 2 KiB record reach the broker.
> The unbuffered hook runs before the promise (`producer.go:897-910`), so a fire-and-forget span has
> ended when the promise is called. The live proof is the CI run of `kafka.broker_error_message_too_large`,
> `kafka.fire_and_forget_failure` and `TestIntegrationSendAndProcess` (not run on the owner's machine).
> The Go Kafka runner consumes with a group consumer of `parity-group` (no commits, from the start of the
> topic) and hands only the record at the sent partition and offset to `Process`.

**Choice.**

- **Kinds** `kafka_message` and `amqp_message` in `parity/cases.json`. The
  schema is added to all four validators (Go `go/parity_match_test.go`,
  Python, Node.js, .NET); every validator rejects unknown kinds even when
  the case is skipped (MongoDB MG-D8).
  - Inputs: a scenario (`send_then_process`, `send_fire_and_forget`,
    `outbox_relay`, `handler_failure`, `broker_failure`, `nack`,
    `queue_depth`), options (link only, key opt-in, template, extra links
    count, D15 override type), and `env`.
  - Expected: a span list (name, kind, parent relation as a role —
    `parent: send` / `stored` / `root` — links as roles, attributes, status,
    `error.type`), the record (count, attributes, body present), and the
    metrics (names, attribute sets, counts; durations not compared).
- **Cases (Kafka)**: `kafka.send_span_shape`,
  `kafka.process_child_and_link`, `kafka.process_link_only`,
  `kafka.headers_traceparent_baggage`, `kafka.duplicate_traceparent_last_wins`,
  `kafka.outbox_send_under_stored_context`, `kafka.outbox_invalid_map_diag`,
  `kafka.extra_links`, `kafka.handler_failure_record`,
  `kafka.broker_error_message_too_large`, `kafka.fire_and_forget_failure`,
  `kafka.cancellation_not_error`, `kafka.message_key_opt_in`,
  `kafka.metrics_unsampled`, `kafka.scope_and_schema`, `kafka.no_secrets`.
- **Cases (RabbitMQ)**, listed explicitly (*corrected 2026-12-05, r3, LOW*:
  r2 said "the same set", which wrongly implied a duplicate-traceparent, a
  message-too-large and a fire-and-forget case for AMQP). The base set is
  `amqp.send_span_shape`, `amqp.process_child_and_link`,
  `amqp.process_link_only`, `amqp.headers_traceparent_baggage`,
  `amqp.outbox_send_under_stored_context`, `amqp.outbox_invalid_map_diag`,
  `amqp.extra_links`, `amqp.handler_failure_record`,
  `amqp.cancellation_not_error`, `amqp.metrics_unsampled`,
  `amqp.scope_and_schema` and `amqp.no_secrets`, plus:
  - `amqp.nack_attribute_not_error`;
  - `amqp.throw_then_nack_error`;
  - `amqp.confirm_nack_broker_nack`: a queue with `x-max-length=0` and
    `x-overflow=reject-publish`, with confirms on, so the broker nacks
    deterministically (Python on a blocking channel, MQ-D24);
  - `amqp.queue_depth_gauge`: a named queue, plus missing-queue diagnostics;
  - `amqp.destination_template_default`;
  - `amqp.anonymous_queue`.
- **Deterministic broker error (Kafka)**: a topic created with
  `max.message.bytes=1024`, and a record of 2 KiB of random (incompressible)
  bytes, sent with `compression.type=none` / no codec. The client limit
  (larger by default) passes it, and the broker answers code 10
  `MESSAGE_TOO_LARGE`, which is not retriable. franz-go's client-side check
  returns the same name if it fires (MQ-D11). MX4 verifies, per client, that
  no other client-side check fires first.
- **Runners**:
  - Go runs the kinds inside each ext module. The core runner skips them by
    kind, and the ext runners duplicate the matcher parts they need (MongoDB
    MG-D8 pattern; shared work with MongoDB MT3).
  - Python runs them on every leg.
  - Node.js runs them in each package's tests.
  - .NET runs them in the parity driver, with both packages referenced.
- **Brokers in CI**: GitHub Actions service containers in the Go, Python,
  Node.js and .NET jobs (`.github/workflows/ci.yml` already has `services:`
  for Redis/PostgreSQL/MySQL at :38-40, :154-178, :242-244, :306-329).
  - **Kafka**: `apache/kafka:<patch tag>`. Setting any `KAFKA_*` variable
    replaces the image defaults (apache/kafka
    `docker/examples` / `docs/getting-started/docker.md:123-126`, *review*),
    so the full single-node KRaft set is given: `KAFKA_NODE_ID=1`,
    `KAFKA_PROCESS_ROLES=broker,controller`,
    `KAFKA_LISTENERS=PLAINTEXT://:9092,CONTROLLER://:9093`,
    `KAFKA_ADVERTISED_LISTENERS=PLAINTEXT://localhost:9092`,
    `KAFKA_CONTROLLER_LISTENER_NAMES=CONTROLLER`,
    `KAFKA_LISTENER_SECURITY_PROTOCOL_MAP=CONTROLLER:PLAINTEXT,PLAINTEXT:PLAINTEXT`,
    `KAFKA_CONTROLLER_QUORUM_VOTERS=1@localhost:9093`,
    `KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR=1`,
    `KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR=1`,
    `KAFKA_TRANSACTION_STATE_LOG_MIN_ISR=1`,
    `KAFKA_GROUP_INITIAL_REBALANCE_DELAY_MS=0`,
    `KAFKA_AUTO_CREATE_TOPICS_ENABLE=false`.
    Health command:
    `/opt/kafka/bin/kafka-broker-api-versions.sh --bootstrap-server localhost:9092`.
    MX4 checks the set against the pinned tag's docs.
  - **RabbitMQ**: `rabbitmq:<patch tag>-alpine`, health `rabbitmq-diagnostics -q ping`.
  - Both are pinned to a patch tag at MX4; no number is invented here.
  - Variables `KAFKA_TEST_BOOTSTRAP` and `RABBITMQ_TEST_URI`. Without them
    the cases skip at runtime. `PARITY_REQUIRE_KAFKA` /
    `PARITY_REQUIRE_RABBITMQ` (set in CI) turn a missing broker into a
    failure.
- **Release gate**: until a package lands, its cases are `xfail:MX<n>`. MX4
  extends the Go (`TestParityNoTaskSkipsAtRelease`), Python
  (`test_no_task_skips_at_release`) and Node.js release gates to also fail
  on `xfail:MX*`, `skip:MX*` (and MongoDB's `MT*`), with a synthetic test
  that proves each gate fails. At a `0.3.0` tag every messaging case is
  `pass` in the four languages.
- **Coverage**: ≥ 90 % per package, Go ext modules included (the Go ext
  coverage gate is shared work with MongoDB, ADR-017 Consequences).

**Justification.** ADR-008. A real broker is the only way to exercise header
encoding, confirms and passive declares. Without the gate extension, an
unfinished language would ship silently.

**Trade-offs.** Two broker containers per language job (CI time unmeasured).
Duplicated Go matcher code.

**When it would be wrong.** CI time becomes a problem; then use one shared
messaging job per language.

**Reversal action.** Move the kinds to per-package integration tests, and
record parity by review.

**Alternatives.** In-process fakes: rejected (no wire-level header encoding,
no confirms).

## MQ-D22 — k8s01 validation

> *Corrected 2026-12-04 (r2, observability H1, H3, H6, M2, M3, M7).* r1 had:
> - no distinct producer and consumer `service.name`, so no service-graph
>   edge can form;
> - no cross-language interop check;
> - no bootstrap name that differs from the advertised listener;
> - no link-only probe and no per-backend edge assertion;
> - no record of Collector and Tempo timing settings;
> - no positive control for the absence checks;
> - no capacity budget.

**Choice.** Run in namespace `dev-otel-libs` on k8s01, outside the demo and
the soak. The demo leg is separate and comes after it (MQ-D25).

- **Brokers**:
  - Kafka: a single-node Kafka in KRaft mode (`apache/kafka` image, one
    StatefulSet, no operator). It is reached through a Service DNS name that
    differs from the pod's advertised listener, which tests MQ-D6.
  - RabbitMQ: a single instance, official image.
- **Probes**: one image per language, built under the repository's
  development registry path. Each language deploys as **two services**,
  `mq-<lang>-producer` and `mq-<lang>-consumer`, each with its own
  `service.name`. Per system, a probe:
  - sends and processes a message;
  - runs an outbox relay from a stored map;
  - fails a handler;
  - forces the MQ-D21 broker error;
  - nacks deliberately, and nacks after a throw;
  - consumes in link-only mode;
  - consumes after a delay longer than the Collector edge TTL;
  - registers the gauge for a DLQ the probe fills, and for a missing queue.
- **Cross-language ring per system**: Go → .NET → Python → Node.js → Go,
  each hop a process span that sends to the next. This proves header interop
  (string vs byte values, last-wins).
- **Assertions**:
  - Tempo: span names, kinds, parent = producer + link, outbox parent/link,
    scope names, a ring of one trace.
  - Service graph: per backend (gateway Collector connector; Tempo
    metrics-generator, if enabled), an edge per producer/consumer pair. In
    default and link-only mode, `traces_service_graph_request_total` goes up
    by exactly 1 per message; extra links and delayed consumption report
    their expired-edge delta.
  - Span metrics: `status_code` per case. The dimensions the gateway
    `span_metrics` connector emits for messaging are **(not verified)**;
    they are recorded here.
  - The four metrics: the MQ-D14 attributes, and exemplars whose trace id
    resolves in Tempo to a span of the right kind and scope (Node.js NA).
    This reuses the exemplar-storage pre-flight of earlier runs.
  - Loki: one record per handler failure, correlated by `trace_id` and
    selected by `messaging_system_name` + `error_type`. The absence checks
    (deliberate nack, send failure) use a bounded window and a positive
    control in the same window.
  - Gauge values against `rabbitmqctl list_queues name messages_ready`.
- **Recorded settings**: the Collector servicegraph store TTL (2 s,
  SGC/factory.go:33), the Tempo metrics-generator wait (10 s), the batch
  timeout (5 s), and the tail-sampling `decision_wait` (30 s) and cache
  settings.
- **Capacity**: k8s01 has a 110-pod limit per node and about 6 Gi free
  (observability M7, measured by the reviewer). The brokers stay up for the
  whole task. Probes run one language at a time (2 pods), plus the ring as a
  final step. Each probe gets resource requests/limits. Teardown follows the
  report.
- **Scoring**: an observability reviewer scores each language and check
  (standing rule). The report goes in this spec.

**Justification.** Standing rule: validations run on k8s01, and the lab's
backends are the same stack.

**Trade-offs.** Two more stateful workloads. Probes in rotation lengthen the
task.

**When it would be wrong.** k8s01 is unavailable at validation time. Then
run the same probes against compose brokers and record the gap.

**Reversal action.** Run the same probes against compose brokers instead,
with the Collector and Tempo in compose, and record which assertions
(service graph, exemplars) could not be checked. Either way, remove the
k8s01 brokers and probes after the report and keep the manifests under
`testing/k8s/` (MQ-D25 reuses the broker manifests).

**Alternatives.** Strimzi: rejected (an operator for one test broker).


> **Corrected 2026-12-14 (MX15, k8s01 runs mx15a–mx15d, independent observability review).**
> 1. *Collector timing, as read from the live CRs:* the gateway servicegraph connector has `store.ttl: 10s`
>    and `max_items: 10000` (not 2 s); there is **no** `tail_sampling` processor in the agent or the gateway
>    (the 30 s `decision_wait` above does not apply on k8s01); agent and gateway batch 5 s; span_metrics
>    cumulative, flush 30 s, expiration 5 m, exemplars on; Tempo 3.1.1 single binary **without** the
>    metrics-generator, so the parent-only service-graph backend is not observable here and every edge comes
>    from the gateway connector (links first: link-only gives +1 per message). Probe SDKs export every 1 s.
> 2. *Expired-edge delta:* not observable on k8s01. The cluster's background expires about 2 edges per second,
>    so a leg's 1–3 expired edges disappear in it. The evidence for the delayed message is the missing +1 on
>    its edge count instead.
> 3. *Outbox relay:* not part of MX15. Its parent and link are asserted by the demo leg (MX20).
> 4. *Not observable from the backends:* the schema URL (the Tempo v2 API omits it) and Node.js integer
>    counters (Prometheus OTLP ingest stores floats). Both rest on unit and parity tests.
> 5. *Backend impact found:* the gateway's span_metrics dimension `messaging.destination.name` puts one series
>    per server-named reply queue (`amq.gen-*`) and per composite destination into
>    `traces_span_metrics_calls_total`. That reintroduces the cardinality the helper keeps off its own metrics.
>    This is a platform change (drop the dimension, or rewrite `amq.gen-*` before the connector), tracked
>    outside this repo.
## MQ-D23 — RabbitMQ clients

> *Added 2026-12-04 (r2, review H5).* r1 presented the RabbitMQ clients as
> part of ruling R6. ADR-018 R6 names Kafka clients only, so they are a
> design decision here; the owner adopted them on 2026-12-07 (Q9).

**Choice.**
- Go: `github.com/rabbitmq/amqp091-go` ≥ v1.17.0.
- Python: pika (blocking and select connections) and aio-pika.
- Node.js: amqplib 2.x.
- .NET: RabbitMQ.Client ≥ 7.3.0.

**Justification.**
- Each is the official RabbitMQ team client, or the de facto one, in its
  ecosystem. amqp091-go is the maintained successor of streadway/amqp.
- Python covers sync and asyncio services.
- RabbitMQ.Client 7.2 and earlier are end-of-life. 7.3 is the floor because
  its API (async `IChannel`) is what the helper's extensions target.

**Trade-offs.**
- Two Python clients to test.
- kombu/Celery users are not covered.
- 7.3 adds abstract `IChannel` members, which is why .NET uses extensions,
  not a channel decorator (MQ-D12).

**When it would be wrong.** The lab uses kombu, Celery or MassTransit, or a
.NET 6.x client.

**Reversal action.** Add a package or adapter for the other client. If a
client is dropped before release, remove its patches and cases, and record
it in CHANGELOG.

**Alternatives.**
- streadway/amqp: archived.
- aiormq directly: lower-level than aio-pika.
- RabbitMQ.Client 6.x: end-of-life.

## MQ-D24 — Where a send span (and its duration) ends

> **Corrected 2026-12-12 (MX12).** RabbitMQ.Client (.NET), as implemented: the span and the duration end when the
> `BasicPublishAsync` task completes, which with publisher confirmation tracking includes the confirm (or the return of
> a mandatory message); without tracking, at the frame write. No confirm timeout (Go's `confirm-timeout`): a channel
> shutdown fails every pending confirm, so a tracked publish always completes.

> **Corrected 2026-12-12 (MX11).** Confluent.Kafka (.NET), as implemented: with delivery reports on, `Produce`
> always passes the helper's handler, also when the application gives none (otherwise a fire-and-forget span would
> never end); it ends the span and records the two points, restores the thread's activity by the restore rule, and
> only then calls the application's handler, if any, with the same report (whose `Message` is the helper's copy). The
> delivery thread's activity during the end is the send activity, or none when there is no send activity. With reports
> off a null handler is passed through and a non-null one makes the client throw `InvalidOperationException`, a
> synchronous failure (`error.type` = that type). Tests: `KafkaPackageTests`
> `Produce_Restores_The_Callers_Activity_And_Ends_The_Span_On_The_Delivery_Thread` and
> `A_Delivery_Thread_Holding_A_Stopped_Activity_Is_Left_With_None` (a captured execution context whose activity
> stopped), `KafkaBrokerTests.Fire_And_Forget_On_The_Clients_Delivery_Thread` (the client's real poll loop, the producer
> built inside an activity that then stops) and `Background_Poll_Off_Ends_The_Span_In_Poll`.

> **Corrected 2026-12-12 (MX10).** amqplib, as implemented: `ConfirmChannel.prototype.publish` always passes the
> package's callback to amqplib (amqplib calls it exactly as it would the application's, `waitForConfirms()`
> included), which ends the span and records the two points before it calls the application's callback, if any, with
> the same arguments. The plain `Channel.prototype.publish` that a confirm channel calls inside makes no second span.

> **Corrected 2026-12-12 (MX9).** kafkajs, as implemented: the span ends when the promise `send()` /
> `sendBatch()` returned settles; a synchronous throw ends it at the throw (ERROR); a non-promise return ends it
> at once. A fire-and-forget caller that never awaits still gets the span ended by the settlement.

> **Corrected 2026-12-12 (MX7).** confluent-kafka, read at CKPY v2.16.2 and v2.11.0:
> - with `delivery.report.only.error=True` the client calls no delivery callback for a success (Producer.c
>   `dr_msg_cb`). `kafka_producer(conf)` builds the client, so it drops the key from the client's configuration and
>   emulates it: every report ends its span, and the application's (or the configured) callback runs for failures
>   only. `instrument_producer(producer, conf)` cannot change an existing client: the span ends when `produce()`
>   returns (Unset, no partition or offset), and a later failed report reaches the application's callback but
>   neither marks the span nor counts as a failure, so `messaging.client.sent.messages` records it as a success
>   (documented limit; code-review M3);
> - not instrumented: `confluent_kafka.aio` clients (their `produce()` refuses `headers`; returned unwrapped with
>   one line) and `Producer.produce_batch()` (forwarded untraced with one line); headers the client would reject
>   make the call go through untraced;
> - `callback` wins over its alias `on_delivery` per message (Producer.c `Producer_produce`), and the helper passes
>   its own callback as `on_delivery`, which `SerializingProducer.produce` also accepts;
> - the helper's callback ends the span and records the two send metrics before it calls the application's
>   callback, whose exception still propagates out of `poll()` / `flush()`.

> **Corrected 2026-12-12 (MX6).** Order checked at AMQPGO v1.17.0:
> - a channel shutdown sends the error to the `NotifyClose` listeners (channel.go:283-302) before
>   `closeResources` closes them and resolves the pending confirms not acked (:2239, :2268), so the
>   drain of rule 2 sees the reason first;
> - with `Config.Recovery` neither happens; the confirms resolve at the reopen's `confirms.reset`
>   (:2538);
> - a lost connection reaches the channels as code 501, `frame-error` (the reader's `FrameError`,
>   connection.go:1042).
>
> Tests:
> - `TestDeferredConfirmOutcomes` and `TestDeferredConfirmBusyOwner` cover every rule with a fake
>   channel, including the busy owner and recovery given up;
> - `TestDeferredConfirmConnectionLossAgainstBroker` and `TestDeferredConfirmRecoveryAgainstBroker` run
>   against a real broker through a TCP proxy that holds the ack and drops the connection.
>
> The application-close case (`channel-error`) is tested with the fake only: on a real broker the held
> ack arrives before `close-ok`.

> *Added 2026-12-04 (r2, review M3, H3; observability M6).* r1 left this open
> per client. confluent-kafka's per-message callback **replaces** the global
> `on_delivery` (CKPY/src/confluent_kafka/src/Producer.c:304-308), so a helper
> that only sets the per-message callback would drop the application's
> global callback.

**Choice.** The send span and `messaging.client.operation.duration` end at
the same point, per client:

| Client | Ends when |
|---|---|
| franz-go | the produce promise fires (`HookProduceRecordUnbuffered`: broker ack or failure; includes linger) |
| confluent-kafka | the delivery report is served. The helper's per-message callback calls the application's per-message callback, or else the configuration's `on_delivery`, so the helper needs the producer configuration (`kafka_producer(conf)` / `instrument_producer(p, conf)`). Reports are served only inside `poll()` / `flush()`, so a span is open until the application polls (documented, test) |
| kafkajs | the `send()` / `sendBatch()` promise settles |
| Confluent.Kafka (.NET) | Delivery reports on (default): the `ProduceAsync` task completes, or the wrapped `Produce` delivery handler runs. Reports off (`dotnet.producer.enable.delivery.reports=false`, read from the builder subclass's config): `ProduceAsync` returns at enqueue with `Offset.Unset` (CKNET/Producer.cs:968-983), so the span ends at return, with no partition/offset. The decorator passes a null handler through and never substitutes one, because upstream throws `InvalidOperationException` for a non-null handler in that mode (:1028-1031). Background poll off (`dotnet.producer.enable.background.poll=false`): handlers run only in `Poll()`, so the span stays open until the application polls (as Python). *Added 2026-12-05 (r3, MEDIUM-3)* |
| amqp091-go | `Publish`: `PublishWithContext` returns (frame written). `PublishWithDeferredConfirm`: the deferred confirmation resolves, watched by the helper through its `Done()` channel. Ack → Unset; nack → `broker-nack`; lost to a channel or connection close → the close reason; none within the confirm timeout → `confirm-timeout` ("Go deferred confirms" below, MQ-D11) |
| pika `BlockingConnection` | `basic_publish` returns; with `confirm_delivery()` the call raises on a nack, which is mapped to `broker-nack` |
| pika `SelectConnection` | `basic_publish` returns. Confirms arrive later on a callback and are **not** mapped to the span (recorded difference, out of scope) |
| aio-pika | `Exchange.publish` returns; with publisher confirms (the channel default) that includes the confirm |
| amqplib | `Channel.publish` returns; `ConfirmChannel.publish` runs its callback (ack or nack) |
| RabbitMQ.Client (.NET) | the `PublishAsync` extension's task completes; with publisher confirmation tracking on, that includes the confirm |

**.NET `Produce(…, handler)` activity lifecycle** (*added 2026-12-05, r3,
review round 2 HIGH-2*). `Activity.Stop()` sets `Activity.Current` to the
stopped activity's previous value on the stopping thread (DNR/Activity.cs:848-868).
Stopping the send activity on librdkafka's poll thread would leak the
caller's activity into that thread, and the caller would keep the send
activity current after `Produce` returns. So:
1. On the caller: start the send activity, inject, and call
   `Produce(…, wrappedHandler)`. Then restore `Activity.Current` to the value
   it had before the call. A synchronous throw from `Produce` ends the span
   there, as a failure.
2. In the wrapped handler, on the delivery thread: save `Activity.Current`,
   set the send activity current, set partition/offset or the failure, record
   the metrics (so the exemplar names the send span), `Stop()`, then restore
   the saved value by the rule below, and only after that call the
   application's handler.

*Restore rule (corrected 2026-12-07, r4, MEDIUM-A; r3 restored the saved value
unconditionally):* set `Activity.Current = null`, then set the saved activity
only if it is not null and not stopped. Confluent.Kafka starts its poll loop in
the producer's constructor (CKNET/Producer.cs:106-133, called at :882), and
the new task keeps the `Activity.Current` of the code that built the producer.
That activity has normally stopped by the time a report arrives. The runtime
refuses to make a stopped activity current (DNR/Activity.cs:1439-1448), so r3's
restore did nothing and left the caller's activity, set by `Stop()`, on the
poll thread. Clearing first also covers an activity that stops between the
check and the assignment. Step 1 uses the same rule.

Tests assert `Activity.Current` on both threads before and after, also for a
producer built inside an activity that then stops.
`ProduceAsync` needs none of this: the activity is stopped on the awaiting
continuation, in the caller's flow.

**Go deferred confirms** (*added 2026-12-07, r4, MEDIUM-B*). Without
`Config.Recovery`, a close resolves every pending confirmation as not acked at
once. With it, an abnormal close leaves them pending (AMQPGO/channel.go:315-321)
until the library reopens the channel, whose reset resolves them as not acked
(channel.go:2529-2540, confirms.go:126-136). At that moment the channel counts
as open, so r3's rule reported a false `broker-nack`. A custom
`ConnectionRecovery` that gives up without cleanup never resolves them. So:
1. **Close generation.** Before its first deferred publish on a channel, the
   helper registers a `NotifyClose` listener **with a buffer of at least 1**,
   read by one goroutine per channel
   that owns a generation number and the close reason. *(Corrected 2026-12-07,
   confirmation review M-4: the buffer was not stated. The library sends the
   notification without blocking and, when the listener is not ready, hands it
   to a background goroutine (AMQPGO/channel.go:285-302), so with an unbuffered
   listener a busy owner goroutine would answer rule 2 before the reason
   arrives. The library's own listener has a buffer of 1, channel.go:2301.)* Each publish takes the
   current generation. A close notification ends every open span of that
   generation at once with the close reason, without waiting for recovery, and
   starts a new generation. A later result for an ended span is ignored.
2. **Classification.** When a confirmation resolves as not acked, the watcher
   asks that goroutine, which reads any waiting close notification before it
   answers (the library notifies before it resets). Generation over → the
   close reason; listener closed without an error (the application closed the
   channel) → `channel-error`; otherwise → `broker-nack`.
3. **Bound.** A span still open after the confirm timeout ends with ERROR and
   `error.type=confirm-timeout`. Option `WithConfirmTimeout(d)`, default 30 s
   (chosen, not measured; adopted by the owner, Q11, 2026-12-07); `d <= 0` fails
   in code (R8).
   Every open span and its goroutine therefore end, whatever the broker or the
   recovery does. The application's own `DeferredConfirmation` is not touched.

Remaining limits, documented in the README: a real nack followed at once by a
close can be reported with the close reason; and the library sends no close
notification for a channel error during its own topology recovery
(channel.go:284), so a message published in that window, which the library
tells applications not to do, can be reported as `broker-nack`.

**Justification.** One rule ("until the client reports the outcome"), as
close as each client allows. Chaining `on_delivery` keeps the application's
callbacks working.

**Trade-offs.**
- Durations are not comparable across clients (linger, confirms), so parity
  does not compare them.
- Python Kafka spans depend on the application polling.
- pika `SelectConnection` confirm nacks are not on spans.
- Go: one goroutine per channel that uses deferred confirms, and one per open
  deferred publish. A confirm that arrives after the timeout leaves an ERROR
  span for a message the broker accepted.

**When it would be wrong.** Users read `messaging.client.operation.duration`
as broker latency in every language, or a broker regularly confirms later than
the Go timeout.

**Reversal action.** End every send span at the call return (enqueue time),
in the four languages, and record broker ack separately (CHANGELOG). For the Go
timeout alone: raise the default, or end the span Unset at the timeout. For
the .NET restore rule: build the producer under
`ExecutionContext.SuppressFlow()`.

**Alternatives.**
- End at call return everywhere: rejected (failures reported later would
  never mark the span).
- The helper calls `poll(0)` itself: rejected (it changes the application's
  threading).
- .NET, building the producer under `ExecutionContext.SuppressFlow()`:
  rejected. It removes every ambient value of the application from its own
  handlers, not only the activity.
- Go, ending the span Unset at the confirm timeout: rejected (it hides a missing
  confirm; Q11).
- Go, a `NotifyPublish` listener to recognize real nacks (a reset does not
  notify it): rejected. It is notified after `Done()`, and a slow reader
  blocks the connection.

## MQ-D25 — Demo leg: one Kafka and one RabbitMQ hop per language

> *Added 2026-12-07 (r4.1; owner answer Q1).* The owner decided that the demo
> gets a small Kafka and RabbitMQ leg, so that the 30 h K8a window exercises the
> packages.
>
> *Rewritten 2026-12-07 (r4.2; review J1: 1 BLOCKING, 5 HIGH, 4 MEDIUM; owner
> answers of the same day).* **Review findings applied 2026-12-07, to confirm at
> MX18.** What r4.1 got wrong:
> - nothing created the topic, exchange, queue and binding, and a replaced broker
>   pod lost them (J1-B1);
> - both process spans had one name, so loss in one hop could cancel duplicates in
>   the other (J1-H1), and K8a could pass with the leg dead (J1-H2);
> - no client call, timeout or shutdown order was given (J1-H3), no restart rule
>   (J1-H4), and half of the tools to change were missing (J1-H5);
> - "only the success path" left out the outbox and the nack, which the owner
>   wants (J1-M1); the capacity fallback rotated languages (J1-M2).
>
> *Corrected 2026-12-16 (r4.3, MX18 confirmation review).* What r4.2 got wrong:
> - item 9 gave a Kafka heap (256–384 Mi) that never ran and no requests or limits; the
>   MX15 values are now the starting values and MX18 measures them (HIGH-2);
> - the pre-flight ran twice (backing services, then apps) and the second one printed the
>   rotation hint, so "stop and ask" was not what the tools did (MEDIUM-1);
> - item 6 had MX18 measure a recovery whose hops only exist in MX19, and PostgreSQL had no
>   recovery criterion (MEDIUM-2);
> - the dead-letter exchange had no type or binding key, and "declare everything" could be
>   read as the exchange only: a nacked or an unroutable message could vanish (MEDIUM-3);
> - item 7 had no data source (the copy metric has no family label; RabbitMQ sends are
>   `publish`, not `send`; nothing read backing-pod restarts) (MEDIUM-4);
> - item 5 bounded flush plus close together but no single call, and left out the MX15
>   channel-before-connection order (MEDIUM-5);
> - LOW: stale line references, a gauge cell that failed a fresh run, the probe's Secret and
>   probe password wording, `demo-rabbitmq-auth` missing from the reuse test, one link per
>   process span, the Kafka `client.id` follow-up of MX15.

**Choice.** No new application pod and no change to the existing Redis hop. The
MongoDB leg ([MG-D10](../mongodb-instrumentation/design.md)) lands in the same
change; "Shared work" below says which task owns what. Every time and size here
is proposed and `unmeasured` unless it says otherwise.

**1. Names.** One set per language, different per system, so that every span
name, metric label and count belongs to one hop:

| Object | Name |
|---|---|
| Kafka topic (1 partition), consumer group | `demo.<lang>.orders.kafka`, `demo-workers-<lang>` |
| RabbitMQ exchange (direct) and queue, routing key | `demo.<lang>.orders.rabbitmq`, `order` |
| Dead-letter exchange (`fanout`) and queue | `demo.<lang>.orders.rabbitmq.dlq` |

**2. Topology is declared by the applications.** Broker auto-creation is off.
- The api and the worker each declare everything they use, at start, after each
  reconnect, and after an unknown-topic or AMQP 404 error. "Already exists" is
  success; arguments are identical in both. For RabbitMQ "everything" is, in both
  processes: the exchange, the queue with its argument `x-dead-letter-exchange`
  (the `fanout` DLX of item 1, so the dead-letter routing key does not matter), the
  binding `order`, the DLX, the dead-letter queue and its binding. *(r4.3, MEDIUM-3)*
- RabbitMQ publishes set `mandatory`; a returned message is a send failure (the WARN
  record of item 4), never silent (principle 8). *(r4.3, MEDIUM-3)* The broker sends
  `basic.return` before the `basic.ack` of a returned message, so the confirmation
  alone reads success: .NET throws `PublishReturnException` (tracking on); Python
  opens the channel with `publisher_confirms=True, on_return_raises=True` (aio-pika's
  default is `False`); Go (`NotifyReturn`) and Node.js (the channel `'return'` event)
  set a `message_id` per publish and treat a publish as failed when a return with
  that id arrives before its confirmation completes. The helper's send span still
  reads OK for a returned message in Go and Node.js (the 312 → `no-route` row is
  mapped only in Python and .NET, see the MX8 note above): a recorded gap of the
  demo cell, not a check. *(r4.3 confirmation, HIGH-B)*
- Consumers start at `earliest`, commit (Kafka) or ack (RabbitMQ) after
  processing, and commit once more on shutdown.
- The api is ready only after its first declaration. The state is then latched:
  a later broker outage does not make it unready.
- One declaration loop per broker and process, with backoff. After an
  unknown-topic or topic-id error the Kafka consumer is closed and built again,
  because a client can hold the id of the deleted topic **(not verified** per
  client, MX19).
- **Test**: delete each broker pod once, under load. Both hops resume in the four
  languages within the recovery time of item 6.

**3. Calls per language.** Every publish waits for the broker's confirmation.

| | Kafka send | Kafka process | RabbitMQ publish | RabbitMQ process |
|---|---|---|---|---|
| Go | franz-go `ProduceSync`, acks from all | `PollFetches` loop, `Process`, then `CommitRecords`; auto-commit off | `PublishWithDeferredConfirm`, then wait on the confirmation with the context | `Consume` wrapper, `Process`, `Ack` / `Nack` |
| Python | `kafka_producer(conf)` `produce()`; a **dedicated poll thread** serves delivery reports and completes a future | consumer proxy in its own thread, `process()`, synchronous `commit`; auto-commit off | **aio-pika** `Exchange.publish` on a confirm channel | aio-pika `Queue.consume` callback, `ack` / `nack` |
| Node.js | kafkajs `send`, `acks: -1` | `eachMessage`, then `commitOffsets`; `autoCommit: false`, `fromBeginning: true` | amqplib `ConfirmChannel.publish`, callback as a promise | `channel.consume`, `ack` / `nack` |
| .NET | `OtelHelperProducerBuilder`, `ProduceAsync`, `Acks.All` | `OtelHelperConsumerBuilder`, `Consume` in its own task, `ProcessAsync`, `Commit`; auto-commit off | channel from `CreateOtelHelperChannelAsync` with confirmations and tracking on, `PublishAsync` | `OtelHelperAsyncConsumer`, `BasicAckAsync` / `NackAsync` |

Names are those of MQ-D3, final when the package tasks fix them.

**4. Send path in the api** (`ok` only, where the Redis message is written):
- Kafka: a plain send.
- RabbitMQ: through the **outbox**. `demo.order.accept` stores its context with
  the package's store function. An INTERNAL span `demo.outbox.relay`, in the same
  request, enters the outbox scope with the stored map and publishes. The send
  span is a child of `demo.order.accept` and links to `demo.outbox.relay`
  (MQ-D9). Without the second span the link and the parent would be the same span
  and prove nothing. The store is a variable, not a table.
- Both run at the same time under **one bound, 2 s**. On a failure or at the
  bound: one WARN record in the demo's own scope, and the order is still answered
  with 201. The gRPC deadline (5 s) and the Redis hop are unchanged.

**5. Process path in the worker**:
- Kafka: process, commit.
- RabbitMQ: every tenth message is **nacked deliberately** without requeue, the
  others are acked. The broker moves the nacked message to the dead-letter queue,
  declared with `x-max-length=10` and no consumer. The process span of a nacked
  message has the settlement attributes and status Unset (MQ-D12).
- **Gauge**: the worker registers `otelhelper.rabbitmq.queue.messages` for the
  dead-letter queue. It rises to 10 and stays there; 10 is reached after 100 `ok`
  orders, about 12 min at the demo's default rate (7 of 10 requests, one every
  5 s). A replaced broker starts again at 0.
- **Shutdown order** in both apps: stop the server or the consumer (finishing the
  current message and its commit), flush the producers, close the clients, flush
  telemetry. RabbitMQ channels close before their connection (MX15: Node.js lost an
  ack the other way round). Each flush or close has its own timeout, together at most
  1.5 s; an overrun abandons that call and goes on (a redelivery is allowed inside
  the item 7 margin). *(r4.3, MEDIUM-5)* The pod grace is 15 s. The workers already use 13 s of it (8 s drive
  grace, 5 s telemetry flush), so the consumer stops **during** the drive grace
  and flush plus close get 1.5 s together. The `ShutdownBudget` tests
  (`testing/k8s/demo/test_demo_apps.py:475`, `go/demo/worker/worker_test.go:350`,
  `dotnet/demo/Tests/WorkerTests.cs:257`) gain this term, and the api its own.

**6. Broker restarts in the soak** (owner, 2026-12-07):

| Window | A backing service restarts or its pod is replaced |
|---|---|
| K8a | A **finding**. The window stays valid when every hop of that service sends and processes again within **10 min** of the restart, and the application rules (S-D5, no application restart) pass. Otherwise it fails. |
| K-cal, K8b, K-shut | The window is **invalid**. |

The services are a separate list: `demo-postgres`, `demo-redis`, `demo-kafka`,
`demo-rabbitmq`, `demo-mongo`. They are not added to `ROLL_LIST`
(`testing/k8s/soakplatform.py:86-98`): each of its roles must match a Running
pod, so `verify.py platform` would fail whenever the demo is not deployed. MX19
measures the recovery (the hops exist from MX19; MX18 only proves that each service
is Ready again after its pod is deleted); the 10 min are fixed before A66, never
after a failure. *(r4.3, MEDIUM-2)* "Sends and processes again" per service:
`demo-redis`, `demo-kafka`, `demo-rabbitmq`: the hop's send and process spans;
`demo-postgres`: `ok` orders answered 201 with `demo.order.process` Unset;
`demo-mongo`: the MG-D10 `update` and `find` spans without error.

*Measured 2026-12-17 (MX19, k8s01, run mx18c; four rounds, each pod deleted once under load, recovery read from
the gateway span metrics, ±30 s).* Rounds 1–3 found demo defects, all fixed in the apps: the Go api did not
redeclare a lost topic and its idempotent franz-go producer kept send spans open; franz-go kept the deleted
topic's id (`UNKNOWN_TOPIC_ID`) until the client was rebuilt; the Python and .NET librdkafka consumers sat on a
stale assignment with no error (now rebuilt after 60 s without a partition or stalled with unread data); the
backends applied the PostgreSQL schema only at startup (now reapplied on 42P01/42883). Round 4 (images
`ac417bc`): every hop of every language recovered — Kafka about 60–90 s (a few ERROR send spans, no silent
loss), RabbitMQ and Redis with no visible gap, MongoDB about 90 s, PostgreSQL about 30 s; no app restarted
and no readiness flapped. The 10 min bound holds with a wide margin and stays as fixed before A66.


**7. Hourly hop check in K8a.** `coverage()` sums span metrics per service
(`testing/k8s/soakcount.py:1239-1252`), so a dead hop hides behind the others. A
new check, per language and hop (`redis`, `kafka`, `rabbitmq`), by span name.
*Source (r4.3, MEDIUM-4):* the gateway's `traces_span_metrics_calls_total` by
`service_name`, `span_kind`, `span_name`, `status_code`, with the K-D19 series
rules (the copy metric has no family label); a gateway restart invalidates the
window. Send = PRODUCER `send {topic}` (Kafka) or `publish {exchange}` (RabbitMQ,
MQ-D6), process = CONSUMER `process {destination}`. Restart times = `startTime` and
`restartCount` of the five backing Deployments' pods, read by `soakplatform` at each
guard read. MongoDB (MG-D10): CLIENT `update orders` / `find orders` by
`service_name`, same series rules. The check:
- every judged hour has send > 0 and process > 0;
- over the judged span, sends without error equal processes, within the messages
  of 2 min at each end;
- from a recorded restart of the hop's own service until its recovery (item 6),
  the equality does not apply, because `emptyDir` loses messages and a redelivery
  adds one; the hour still needs both counts above 0.

A test holds one stalled hop next to two healthy ones and expects FAIL.

**8. `verify.py demo`.** Per system and language:
- the send span and the process span (parent and link; RabbitMQ: the outbox shape
  of item 4), scope names, the four MQ-D14 metrics, an exemplar that resolves to
  the span (Node.js: n/a);
- exactly one link on each process span (the consumer loop has no ambient span);
  *(r4.3, LOW-6)*
- a nacked process span with its settlement attributes and status Unset;
- a **gauge cell**: 10 on the dead-letter queue when the broker and the run are
  older than 15 min, else between 0 and 10 (0 until the first nack, the tenth
  message); *(r4.3, LOW-2)*
- the messaging edge. The three hops share one service-graph series (`api` →
  `worker`, `connection_type="messaging_system"`), so the threshold of 0.8
  messages per `ok` order becomes 2.4, and each hop is proven in Tempo. The Redis
  picks select `messaging.system.name=redis`.

**9. Brokers.** `demo-kafka` and `demo-rabbitmq` in `dev-otel-libs`, images as
MX15, pinned by digest, as `Deployment`s with strategy `Recreate` and `emptyDir`,
like the other backing services.
- **Kafka**: KRaft, one plaintext listener inside the namespace, no credentials (accepted by the owner 2026-12-07),
  a fixed heap (`-Xmx384m -Xms384m`, the MX15 value; the image default is 1 G),
  short retention by time and size. The Go and .NET demos set the Kafka `client.id`
  (MX15 follow-up). *(r4.3, HIGH-2, LOW-7)*
- **RabbitMQ**: user and password in a `rabbitmq.conf` from a Secret, mounted as a
  file, mode 0440 (DE-D13). The image's `_PASS_FILE` variable is gone since 3.9.
  Readiness `rabbitmq-diagnostics -q ping`, liveness `tcpSocket` (as
  `testing/k8s/messaging/probe.sh:285-292`); neither uses the password; the apps read `DEMO_RABBITMQ_PASSWORD_FILE`. The Secret is built the DE-D13
  way (from a file, never `--from-literal` as `testing/k8s/messaging/probe.sh:495`).
  *(r4.3, LOW-3, LOW-4)*
- **`demo.sh apply_backing`** returns early when PostgreSQL and Redis exist
  (`:845-860`). It must require all five services, of one run, and otherwise report
  partial state; its reuse test also needs the Secret `demo-rabbitmq-auth` next to
  `demo-postgres-auth demo-postgres-initdb demo-redis-auth` (`:850`). `run_cpu`,
  `run_memory` and `run_pods` (`:132-136`) sum the five.
- **Sizes** *(r4.3, HIGH-2)*: the starting values are those that ran in MX15 and MT7,
  per pod requests / limit: Kafka 100 m, 640 Mi / 1 Gi; RabbitMQ 50 m, 192 Mi /
  512 Mi; MongoDB 25 m, 192 Mi / 512 Mi plus its `rs-init` container 5 m, 32 Mi /
  128 Mi (MG-D10). With PostgreSQL and Redis the backing services request about
  225 m and 1152 Mi (45 m and 96 Mi today). MX18 measures the
  three new services under the demo load as DE7 did and records the values in the
  demo design's Budget table (dated); requests move to the measured values.
- *Measured 2026-12-17 (MX19, k8s01, under the demo load of the four languages, four recovery rounds).* Peaks:
  Kafka 515 Mi (request 640 Mi) and a start-up burst of about 1.2 cores; RabbitMQ 163 Mi, 483 m during its own
  restart; `mongod` 120–277 Mi (limit 512 Mi, at most about 55 %), 224 m during its own restart; `rs-init` 178 m
  for the replica-set start, 1 Mi idle; PostgreSQL 57 Mi; Redis 6 Mi. The requests stay as set; the bursts are
  short and only after a restart.
- *Measured 2026-12-16 (MX18, k8s01, idle, no demo load yet).* Kafka 14–30 m, 312–325 Mi (heap fixed);
  RabbitMQ 116–263 m idle against its 50 m request, from Erlang scheduler busy-waiting and a readiness exec
  that starts an Erlang node every 10 s: the broker now runs with `+sbwt none +sbwtdcpu none +sbwtdio none`
  and the readiness period is 30 s, after which it idles at 3 m, 90 Mi (detection of an unready broker can
  take up to about 90 s: part of item 6's recovery time). Each new pod deleted once was Ready again with no
  restart (Kafka and RabbitMQ about 7 s, MongoDB 20 s). The values under load are MX19's.
- **Capacity**: the application budgets are measured again in MX19. `demo.sh apply
  --all` runs **one** pre-flight for `run_*` plus `apps_requests` of the four
  languages before it creates anything (`run_*` counted only when this call creates
  the backing services: reused ones are already in the node's sum of requests); on a failure it prints "does not fit; ask the
  owner (MQ-D25 item 9)", not the rotation hint (DE-O8) *(r4.3, MEDIUM-1)*. When the five
  services and the four languages do not fit the K-D2 pre-flight together, the work
  **stops and the owner is asked**. Languages are never rotated for A66: a rotated
  window is not the combined one that ADR-018 R14 asks for.

**10. What the leg does not cover**: handler exceptions and their records, broker
errors (`MESSAGE_TOO_LARGE`, a refused publish), link-only mode, extra links,
delayed consumption, an outbox stored across processes, the Kafka key option,
pika as a publisher or consumer, the cross-language ring, throughput. The MQ-D22
probes and the package tests cover them, except throughput, which nothing does.

**Shared work** with the MongoDB leg:

| Task | Owns | Also for MongoDB |
|---|---|---|
| MX18 | `demo.sh`, manifests, pre-flight, credentials, the restart test | `demo-mongo` |
| MX19 | messaging code in the four apis and workers; images, lock files and budgets of the whole change | builds the backends of MT11 |
| [MT11](../mongodb-instrumentation/tasks.md) | MongoDB code in the four backends, its tests, the MongoDB dashboard panels | — |
| MX20 | `verify.py`, `expected.json`, fixtures, the demo design's tables | `e.edge.db`, `b.db_client`, MongoDB cells |
| MX21 | soak tools | the restart list, the hourly MongoDB check |

**Tools to change.** MX20:
- `verify.py` `match_ok_trace` and its "13 expected items" text (`:1588`),
  `BACKING_PODS` (`:438`), `EXEMPLAR_CELLS`, `DEMO_CELLS` (lines as of 2026-12-16);
- `demofixtures.py` `required_spans` (`:50`);
- the tables "Expected trace" and "Scenario table" in
  [`../demo-environment/design.md`](../demo-environment/design.md), dated.

MX21:
- `soakcount.py` `drain_check` (`:559-583`): one send/process pair per hop. The
  comparison stays on spans, not on broker lag;
- `cal.py` `saturated`, `k8b_rate`, `drain_summary`, `_drain`, `_drain_wait`: a
  backlog per hop, and the rate cap from the slowest hop;
- `soakcount.py` `coverage()` and the hourly check of item 7;
- `soakextras.py` `norm_span_name` (`:1090`), which replaces only `demo:<lang>:`,
  must also replace `demo.<lang>.`; `sr10-gaps.json`;
- the restart rule (item 6) in `soakplatform.py` and `guard.py`;
- the dry-run seed of `soak.py` (`:1215`), which lists two backing services.

MX18: `demo.sh` `env_name_denied` (`:495`) also denies `DEMO_KAFKA_*`,
`DEMO_RABBITMQ_*` and `DEMO_MONGO_*`; the single pre-flight of item 9 and its
message. MX21 also: the backing-pod restart read of item 7 in `soakplatform.py`.

PRODUCER and CONSUMER spans are fixed span families (soak K-D19), so the spans
per `ok` request rise and no earlier K-cal value is valid. `demo.outbox.relay` and
the MongoDB CLIENT spans are not in a fixed family: report-only in K8b.

**Justification.** Owner answers of 2026-12-07. The probes run for minutes; a
leaked goroutine, thread, channel or callback shows only in a long window. The api
and the worker already have distinct `service.name` values and already form a
producer/consumer pair, so the leg costs two broker pods and no application pod.
Declaring from the applications is what real services do, and it makes a replaced
broker recoverable without an operator step.

**Trade-offs.** Two more stateful pods on k8s01 during A66 (three with MongoDB).
Demo images of the four languages load the packages, so a fault in one of them can
fail the soak of everything else. An `ok` request can take up to 2 s longer during
a broker outage. A broker outage loses messages, which the checks must allow for.

**When it would be wrong.** The services do not fit next to the four languages, a
broker problem fails K8a although the packages are sound, or the two 2 min margins
hide a slow loss.

**Reversal action.** Remove the leg: the two sends, the two consumers, the broker
manifests, the `verify.py` cells and the MX21 changes; validate the packages by
the MQ-D22 probes only, and record the missing long-window evidence as an
owner-accepted gap in `../soak-simulation/`. ADR-018's reversal action says which
soak cells run again. A smaller step: keep the hops and drop the outbox or the
nack.

**Alternatives.**
- Probes only: rejected by the owner (Q1).
- Replacing the Redis hop: rejected. DE-D5, DE-D6 and the existing checks depend
  on it, and Redis Streams stay a case the packages do not cover.
- Separate producer and consumer services per language: rejected (eight more
  pods for the same spans).
- Topology from an init Job or the broker image: rejected. A replaced pod would
  stay empty until somebody runs it again.
- Persistent volumes for the brokers: rejected. They hide the recovery path and
  add state to clean up between runs.
- Checking the drain by Kafka lag and queue depth: rejected. It needs broker
  access from the checker, and the spans are what is being validated.

## Backend impact (reference)

A service gains:
- PRODUCER/CONSUMER spans in span metrics (labels per the gateway connector's
  dimensions, **(not verified)**, MX15);
- producer → consumer edges in the service graph (MQ-D8);
- `messaging_client_operation_duration_seconds`,
  `messaging_client_sent_messages_total`,
  `messaging_client_consumed_messages_total`,
  `messaging_process_duration_seconds` (Prometheus names as the exporter
  translates them; the suffixes per language are **(not verified)**: the
  `_total` suffix differs across exporters in this repository);
- ERROR records for handler failures on the D15 channel;
- optionally `otelhelper_rabbitmq_queue_messages`.

Dashboards in `dashboards/demo/` show no messaging today; a panel set on the
data of the demo leg (MQ-D25) is a docs follow-up (MX17).

## Owner questions — all answered 2026-12-07

Only questions the 2026-12-04 rulings do not answer. Q1, Q2 and Q10 were
decided by the owner; the others are the recommendation, adopted by the owner.

- **Q1 Demo and soak** — *decided*: yes. The demo gets a small Kafka and
  RabbitMQ leg, so that the 30 h K8a window exercises the packages (MQ-D25,
  tasks MX18–MX21). *Extended the same day (owner)*: the leg also exercises the
  outbox API and a deliberate nack into a dead-letter queue; a broker restart is a
  finding in K8a and invalidates K-cal, K8b and K-shut (MQ-D25 item 6); MongoDB
  gets a leg in the same change.
- **Q2 Send-failure records** — *decided*: a failed send marks the span only, no
  log record (MQ-D11).
- **Q3 RabbitMQ names and metric destination** — *adopted*: the default template
  is the exchange for send and the queue for process, used in span names and
  metrics. *Corrected 2026-12-14 (MX14, owner ruling):* for the default exchange
  the send template is the routing key (the target queue), except a key starting
  with `amq.gen-` or `amq.rabbitmq.reply-to` and an empty key, which keep
  `amq.default`; an application template still wins (MQ-D6, MQ-D14). The full composite stays only in the span attribute
  `messaging.destination.name`. Anonymous and temporary queues are flagged, with
  no destination in the name (MQ-D6; observability H5).
- **Q4 Gauge metric name** — *adopted*: `otelhelper.rabbitmq.queue.messages`
  `{message}` with `otelhelper.rabbitmq.queue.name` / `.vhost.name`, mapped in
  the docs to the receiver's `rabbitmq.message.current{state=ready}` (MQ-D13;
  observability H4).
- **Q5 Partition on metrics** — *adopted*: no
  `messaging.destination.partition.id` on metrics (MQ-D14).
- **Q6 Helper attribute namespace** — *adopted*: `otelhelper.` for the
  settlement attributes and the gauge (MQ-D12, MQ-D13).
- **Q7 Python extras** — *adopted*: `[rabbitmq]` pulls pika only (aio-pika is the
  application's own dependency), and both extras stay out of `all` (MQ-D3).
- **Q8 kafkajs maintenance** — *adopted*: kafkajs (R6; no release since
  2023-02-27), with the promotion trigger in tasks.md that moves Node.js to
  `@confluentinc/kafka-javascript`.
- **Q9 RabbitMQ clients** — *adopted*: amqp091-go, pika + aio-pika, amqplib and
  RabbitMQ.Client ≥ 7.3 (MQ-D23).
- **Q10 Message and correlation ids** — *decided*: `messaging.message.id` and
  `messaging.message.conversation_id` are on RabbitMQ spans by default and never
  on metrics, with a documentation warning about business identifiers (MQ-D15).
- **Q11 Go confirm timeout** — *adopted*: a deferred publish with no confirm ends
  its span after 30 s with ERROR and `error.type=confirm-timeout`, configurable
  (MQ-D24).
