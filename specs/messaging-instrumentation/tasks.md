# Messaging instrumentation (Kafka, RabbitMQ) — tasks

**Status**: r4.2 — reviewed, owner questions answered 2026-12-07 — ready for implementation. Spec:
[requirements](requirements.md), [design](design.md). The owner rulings this
spec follows:
- 2026-12-04 R2–R10 and R14
  ([ADR-018](../decisions/ADR-018-0.3.0-scope-expansion.md);
  requirements.md "Owner rulings applied");
- the scope-name convention `StaffOps.OtelHelper.<Package>`;
- the ruling that .NET spans are helper-owned (both of the same day).

Contract tasks in [`../config-contract-v0.3/tasks.md`](../config-contract-v0.3/tasks.md):
- **A62** (Kafka): MX5, MX7, MX9, MX11;
- **A63** (RabbitMQ): MX6, MX8, MX10, MX12, MX13;
- the shared rows MX0–MX4 and MX14–MX21 serve both.

Release: `0.3.0` in the four languages (design MQ-D1). No code is written. MX1
and MX2 are done.

> *Corrected 2026-12-07 (r4.2, review J1 of the demo leg, .NET re-check J2; owner
> answers).* MX18–MX21 follow the rewritten MQ-D25 (dispositions: "Review J1"
> below) and share the change with MongoDB task MT11. MX11 cites `Activity.cs` at
> v11.0.0. MX1 is done: the last branch references are at release tags.

> *Amended 2026-12-07 (r4.1, owner answers Q1–Q11).* What changed in the task
> table:
> - MX2 is done; its check (c) is satisfied.
> - MX18–MX21 are new: the demo leg of owner answer Q1 (design MQ-D25), before
>   A66.
> - MX17 gains the warning about business identifiers (Q10).

> *Corrected 2026-12-07 (r4, review round 3).* What changed in the task
> table:
> - MX2: Q11 added; (a) and (b) are done; (c) also covers SM2's own row.
> - MX6: close generation, confirm timeout and recovery tests.
> - MX11: the activity restore rule and its test.
> - MX12: entry-point names and timing, address from `IConnection.Endpoint`.
> - MX13: the Go gauge with `Config.Recovery`.
> - A "Review round 3" disposition table replaces the open findings.
>
> *Corrected 2026-12-05 (r3, review round 2).* What changed in the task
> table:
> - MX2 lists the contract-row and ADR-018 changes the coordinator makes
>   (MEDIUM-5).
> - MX3 verifies A64 task SM2's bump (HIGH-4).
> - MX6: the close-reason case.
> - MX11: builder subclasses, the cross-thread activity lifecycle, and the
>   delivery-report modes.
> - MX12: the r2 spike is dropped; the no-output propagator and the channel
>   registry are added.
> - MX13: abandon-on-timeout is verified per client.
> - MX5–MX12: secret sentinels named explicitly.
> - A "Review round 2" disposition table is added.
>
> *Corrected 2026-12-04 (r2).* What changed in the task table:
> - MX1 now records the round-1 review and adds a re-review.
> - MX3 no longer owns the .NET OTel 1.21 bump. It verifies that A64 (SV-D1)
>   landed it. The alpha is gone (design MQ-D19).
> - MX4 extends the Go, Python and Node.js release gates (review B1).
> - MX11/MX12 are rewritten for helper-owned .NET spans.
> - MX15 gains the ring, distinct service names, per-backend edges and
>   capacity rotation.
> - Coverage gaps from the review are added to the rows: the release-gate
>   extension, the .NET publish path, and propagator/baggage tests.

The order inside the 2026-12-04 plan:
- these tasks are item (2), "features, spec first";
- the final validation (R14 re-soak, item 3, task A66) and the A50 docs pass
  (item 4) come after MX16 and MX21.

Some work is shared with the MongoDB spec: the Go ext parity runner and
coverage gate, the Node.js/.NET package counts, the `go/**` CI trigger
(MT10), and the release-gate extension. It is done once; whichever spec lands
first does it, and the other cites it. The .NET 1.21 bump belongs to A64 task SM2 (coordinator decision 2026-12-05).

| Task | Description | Depends on | Requirement | Status |
|---|---|---|---|---|
| MX1 | Adversarial review: round 1 of r1 (`spec-refuter` + `observability`), round 2 of r2 (`observability`), round 3 of r3, then the r4 re-review. The round-1 findings and their dispositions are in the table below. The re-review checks every disposition, re-cites the branch refs (KOTEL, JSC, RMQN) at release tags, and lists every remaining **(not verified)** item with its task | — | all | ✅ 2026-12-07: round 1 done 2026-12-04 (r2), rounds 2 (r3) and 3 (r4) done 2026-12-05; r4 reviewed 2026-12-07, confirmation finding M-4 applied (MQ-D24, MX6). The last branch references are at release tags since r4.2 (design, abbreviations): the JSC and KOTEL files are byte-identical at their tags, FRANZ is at v1.22.4, and three AMQPGO citations moved to v1.17.0. MQ-D25 was reviewed on 2026-12-07 (J1) and is confirmed at MX18 |
| MX2 | Owner answers to design Q1–Q11, recorded in design.md. **Changes outside this spec, made by the coordinator** (review round 2 MEDIUM-5, round 3 MEDIUM-D): (a) contract rows A62/A63: helper-owned .NET spans, no contrib — done (their notes of 2026-12-05); (b) ADR-018: scope convention, no alpha, 1.21 bump owned by A64 SM2 — done (amendment of 2026-12-05); (c) `specs/semconv-v1.45/`: SM2 owns the bump, in **both** places: SV-D1 item 2 no longer says "owned by A62", and SM2's own row contains the bump (full package list, `Exporter.InMemory`, demo lock files) and no longer lists it under "Depends on" — done (checked 2026-12-07 in semconv r4.1) | MX1 | MQ1 | ✅ 2026-12-07 |
| MX0 | Add the `MQ` prefix to `tools/trace_matrix.py` `ID_PATTERN` (`tools/trace_matrix.py:62`) and its tests (`tools/tests/test_spec_tools.py`), in the same change as the first package task. Add `tools/trace-allow.txt` entries for the `MQ` ids no test cites yet, and remove them as tests cite them | MX2 | MQ19 | ✅ 2026-12-12 (code-review with MX4), landed with MX4 instead of the first package task, as MongoDB MT0: `MQ` in `ID_PATTERN`; tests in a file of their own, `tools/tests/test_trace_matrix_mq.py` (the `test_trace_matrix_mg.py` precedent); MQ1–MQ20 allow-listed |
| MX3 | .NET dependency check (MQ-D19): confirm that A64 task **SM2**'s OTel 1.21.x bump (full package list, `Exporter.InMemory`, demo lock files) is merged; the messaging packages build and test on it. Verification only: no messaging-owned bump, no A62/R6 ownership | A64 SM2, MX2 | MQ1 | ◐ 2026-12-12: the bump is on the branch (commit eac8a8f): OpenTelemetry 1.21.0 (contrib 1.21.0 / 1.21.0-beta.1) in `StaffOps.OtelHelper.csproj:24-33`, the AWS, Sql and Redis packages (`:19` each), `OpenTelemetry.Exporter.InMemory` 1.21.0 (`StaffOps.OtelHelper.Tests.csproj:23`) and the five `dotnet/demo/*/packages.lock.json`; no 1.20.x reference left; schema `1.45.0` (`ResourceSetup.cs:33`). Nothing moved. The "build and test on it" half is checked by MX11 / MX12, which add the packages |
| MX4 | Parity (MQ-D21): the `kafka_message` and `amqp_message` kinds and cases in `parity/cases.json` and `parity/README.md`, the schema in the four validators, a core Go runner skip by kind, and ext runners. Kafka (full KRaft env, health command) and RabbitMQ service containers, patch-pinned, in the Go, Python (every leg), Node.js and .NET jobs. `PARITY_REQUIRE_KAFKA` / `PARITY_REQUIRE_RABBITMQ`. Verify the `MESSAGE_TOO_LARGE` scenario per client (incompressible bytes, no compression) and the `reject-publish` confirm nack. **Release-gate extension:** Go `TestParityNoTaskSkipsAtRelease`, Python `test_no_task_skips_at_release` (`python/tests/test_parity.py:440-443`) and the Node.js gate also fail on `xfail:MX*` / `skip:MX*` (and `MT*`), each with a synthetic failing test; update `parity/README.md:135-146`. *Done by semconv SM1 (2026-12-07), prefix-independent; nothing of the gate extension is left here.* Statuses are `xfail:MX5`…`xfail:MX12` until each package passes | MX0 | MQ19 | ✅ 2026-12-12 (code-review: no BLOCKING; HIGH release-gate note and MEDIUM host check / heap applied): kinds, 34 cases (16 Kafka, 18 RabbitMQ; fixture 470 → 504), four validators with the same schema rows, `PARITY_KAFKA_BOOTSTRAP` / `PARITY_RABBITMQ_URI` gates with `PARITY_REQUIRE_*`, serial runs, placeholder drivers answering a setup error naming MX7–MX12 (Go: the core runner validates and skips; `paritytest.RunBrokerCases` for the MX5 / MX6 ext runners). CI service containers `apache/kafka:4.4.0` (heap 512 MiB) and `rabbitmq:4.4.1-alpine` in the four jobs, plus a host-side reachability step in the Go job. **From MX4 every language's parity release gate fails until its MX package lands: no release tag before then** (0.3.0 ships with messaging, ADR-018). Go statuses are not evaluated until MX5 / MX6 add the ext runners. The per-client `MESSAGE_TOO_LARGE` and nack verification moves to MX5–MX12 (design MQ-D21 correction of 2026-12-12) |
| MX5 | Go `go/ext/otelkafka` (franz-go): own produce hooks; last-wins header carrier; `Process`; link-only; outbox (diagnostics once per process per reason) and send-links scopes; failure rule (`errors.As` to `kerr.Error`, Kafka name table, D15 record inside the wrapper); four metrics recorded with the span current; key option (256 code points); scope `StaffOps.OtelHelper.Kafka` + schema URL; kotel guard (verify `client.OptValue(kgo.WithHooks)`); MQ18 secret sentinels (SASL config, headers, payload); baggage round trip. CI ext loops (`ci.yml:83,115`), core-compatibility step, `testing/verify.sh` go-ext list. ≥ 90 % | MX4 | MQ1–MQ12, MQ15–MQ18 | ✅ 2026-12-12 (code-review done, fixes applied; CI green at c9b1206 on the first run: otelkafka 98.7 %, otelrabbitmq 97.1 % coverage, parity against the CI Kafka 4.4.0 / RabbitMQ 4.4.1 services): module `go/ext/otelkafka` (franz-go v1.22.4, kmsg v1.15.3; otel v1.48.0, semconv v1.45.0 `messagingconv`): `New` / `ClientOpts` hooks (send span buffered → promise), `k.Process`, last-wins carrier on a copied header slice, link-only, outbox (first line at once, then one per reason per 5 min with a count) and send links, `kerr` protocol names, D15 record inside `Process`, four metrics with the span current, key option, kotel guard (`OptValue(kgo.WithHooks)` verified at v1.22.4), MQ18 sentinel test; unit, broker integration and parity tests (16 Kafka cases flipped to `pass` for Go); `testing/verify.sh`; ci.yml change (GO_EXT_RELEASED, blocking coverage gate) and CHANGELOG text handed to the coordinator. Not compiled or run on the owner's machine: CI is the first build. Design corrections MQ-D3, MQ-D4, MQ-D6, MQ-D9, MQ-D17, MQ-D21 |
| MX6 | Go `go/ext/otelrabbitmq` (amqp091-go ≥ v1.17.0): `Dial` / `DialConfig` / `WithServerAddress`; `Publish` over `PublishWithContext`; `PublishWithDeferredConfirm` over `PublishWithDeferredConfirmWithContext`, the span ended by the confirmation, with the close-generation rule (`NotifyClose` listener with a buffer of at least 1) and `WithConfirmTimeout` (MQ-D24); tests: channel closed with pending confirms, without and with `Config.Recovery` (close reason, span ended before recovery finishes, never `broker-nack`), channel closed while the owner goroutine is busy (close reason, never `broker-nack`), a real nack after a recovery (`broker-nack`), recovery given up without cleanup, application `Close()` (`channel-error`), no confirm (`confirm-timeout`), no goroutine left; multi-message settlement (`multiple=true`); MQ18 sentinels (URI userinfo, vhost, headers, payload); `Consume` (consumer tag → queue, wrapped `Acknowledger`, queue flags); `Process`; default templates and anonymous/temporary flags; lower-hyphen AMQP names; `broker-nack`; metrics; `RegisterQueueDepth` (goroutine with a deadline and channel close, MX13); scope `StaffOps.OtelHelper.RabbitMQ`. CI lists as MX5. ≥ 90 % | MX4 | MQ1–MQ14, MQ16–MQ18 | ✅ 2026-12-12 (code-review done, fixes applied; CI green at c9b1206 on the first run: otelkafka 98.7 %, otelrabbitmq 97.1 % coverage, parity against the CI Kafka 4.4.0 / RabbitMQ 4.4.1 services): module `go/ext/otelrabbitmq` (amqp091-go v1.17.0; otel v1.48.0): `Dial` / `DialConfig` → `(*amqp.Connection, *Instrumentation, error)`, `New(WithServerAddress)`; `Publish`, `PublishWithDeferredConfirm` with the close-generation tracker (`NotifyClose` buffer 1, owner goroutine, `WithConfirmTimeout` default 30 s); `Consume` (the queue on the wrapped `Acknowledger`, not a tag map), `Process`, settlement interception incl. `multiple=true`, `Nack` / `Reject` helpers; outbox (first line at once, then one per reason per 5 min, as MX5) and send links; lower-hyphen AMQP names, `broker-nack`, `confirm-timeout`; four metrics in the span's context; `RegisterQueueDepth` (MX13: with `Config.Recovery` the gauge never closes its channel). Tests: unit (fakes for every confirm rule, busy owner, recovery given up, no goroutine left, gauge with and without recovery), broker integration through a TCP proxy (connection loss with and without recovery, real nack after recovery, gauge 404 / declare lost / `Unregister` in an outage), MQ18 sentinels, parity runner (18 `amqp_message` Go statuses flipped to `pass`). ci.yml and `testing/verify.sh` patches and CHANGELOG text handed to the coordinator. Not compiled or run on the owner's machine: CI is the first build. Design corrections MQ-D3, MQ-D6, MQ-D13, MQ-D14, MQ-D24; requirements MQ8 (owner ruling), MQ14. Code-review fixes applied: a queue whose own 404/403 closed the channel is read last until read again (B1); without a template the metrics carry the exchange, never the routing key (H1); durable parity/test queues |
| MX7 | Python `[kafka]` + `ext/kafka.py` (confluent-kafka). `kafka_producer(conf)` / `instrument_producer(p, conf)`: the per-message callback chains the application's per-message callback, else `conf["on_delivery"]` (MQ-D24); the span ends only in `poll()`/`flush()`, tested and documented. Consumer proxy (group, bootstrap), `process()` context manager and decorator, last-wins carrier, outbox/send-links via `contextvars`, numeric-code → protocol-name table and librdkafka local names, D15 record, metrics, key option, contrib guard, MQ18 sentinels. Client floor from the lowest tested minor. CI installs the extras on every leg. ≥ 90 % | MX4 | MQ1–MQ12, MQ15–MQ18 | ◐ 2026-12-12 (code-review done, fixes applied; first CI run pending): extra `kafka = ["confluent-kafka>=2.11,<3"]` (floor 2.11: first librdkafka whose group consumer needs no JoinGroup v0, removed in Kafka 4.0; lower legs pin 2.11.0) and `staffops_otel_helper/ext/kafka.py`: `kafka_producer` / `instrument_producer` → `KafkaProducer` proxy (send span from `produce()` to the delivery report served by `poll()`/`flush()`, own `on_delivery` chaining the per-message callback, else the configuration's; `delivery.report.only.error` ends the span at enqueue), `kafka_consumer` / `instrument_consumer` → `KafkaConsumer` with `process()`, plus `process()` / `processor()`; last-wins header getter; outbox and send links on `contextvars` (first line at once, then one per reason per 5 min with a count); protocol-name table (franz-go `kerr` names), librdkafka local names, `BufferError` → `_QUEUE_FULL`; D15 record on `staffops_otel_helper.failure.kafka` under the package scope; four metrics with the span current; key option; contrib guard; version gate. Tests: `tests/test_mx7_kafka_unit.py` (fakes, plus a real producer with an unreachable broker), `tests/test_mx7_kafka_broker.py` (gated on `PARITY_KAFKA_BOOTSTRAP`), parity runner `kind_kafka_message` (16 Python statuses flipped to `pass`). ci.yml patch (`.[dev,all,kafka]` on every leg) and CHANGELOG text handed to the coordinator. Not run on the owner's machine: CI is the first run. Design corrections MQ-D3, MQ-D6, MQ-D11, MQ-D17, MQ-D21, MQ-D24 |
| MX8 | Python `[rabbitmq]` + `ext/rabbitmq.py` (pika blocking/select, aio-pika): own patches of `basic_publish` / `Exchange.publish` (address from the connection parameters); automatic process span for `basic_consume` / `Queue.consume` callbacks; `process()` for `consume()` and `queue.iterator()`; default templates, anonymous/temporary; settlement interception; confirm nack on blocking channels and aio-pika (SelectConnection not mapped, MQ-D24); metrics; `register_queue_depth` with its own pika connection owned by a dedicated helper thread, the callback waiting with a timeout (MX13); contrib guard; MQ18 sentinels. ≥ 90 % | MX4 | MQ1–MQ14, MQ16–MQ18 | ◐ 2026-12-12 (code-review done, fixes applied; first CI run pending): `[rabbitmq]` extra (`pika>=1.3,<1.6`; aio-pika 9.4–10.2 checked at instrument time) and `staffops_otel_helper/ext/rabbitmq.py`: patches of pika `BlockingChannel` / `Channel` `basic_publish` and `basic_consume`, `Channel.basic_nack` / `basic_reject` / `queue_declare`, aio-pika `Exchange.publish`, `Queue.consume`, `IncomingMessage.nack` / `reject`; `process()` / `@processor`, outbox, send links, `send_template`, `nack` / `reject`; four metrics; `register_queue_depth` on its own pika connection owned by a dedicated thread; contrib guard; record scope via `_scope.RECORD_LOGGERS`. Tests: `tests/test_mx8_rabbitmq_unit.py` (fakes), `tests/test_mx8_rabbitmq_server.py` (broker, skips without `PARITY_RABBITMQ_URI`), `kind_amqp_message` (pika blocking; aio-pika with `PARITY_AMQP_CLIENT=aio-pika`), the 18 Python `amqp_message` statuses flipped to `pass`. ci.yml patch and CHANGELOG text handed to the coordinator. Not run on the owner's machine: CI is the first run. Design corrections MQ-D3, MQ-D6, MQ-D9 (first line), MQ-D11 (`Basic.Return` → `no-route`), MQ-D12 (tag 0 with `multiple` = all outstanding, every language), MQ-D13, MQ-D17; requirements MQ14. Review round 1 (REQUEST CHANGES: 1 BLOCKING, LOW 1–8) applied |
| MX9 | Node.js `@staffops/otel-helper-kafka` (kafkajs 2.x): own `InstrumentationBase` (`Kafka` constructor for `brokers`, send / sendBatch, `eachMessage`); `withProcessSpan`; last-wins carrier; outbox/send-links context keys; `error.type` by walking `.cause` to `KafkaJSProtocolError.type`; D15 record; metrics (no exemplars: documented); key option; `setup()` rejection of `KafkaJsInstrumentation`; shimmer-wrap guard; MQ18 sentinels. Package README (`check-pack.mjs`). ≥ 90 % | MX4 | MQ1–MQ12, MQ15–MQ18 | ◐ 2026-12-12 (review open): package `nodejs/packages/otel-helper-kafka` (`@staffops/otel-helper-kafka` 0.3.0-rc.2, kafkajs 2.0–2.2, read in the 2.0.0, 2.1.0 and 2.2.4 tarballs): own `InstrumentationBase` replacing the entry's `Kafka` class with a subclass that records `brokers` / `clientId`, `Kafka.prototype.producer` (send, sendBatch, `transaction()` sends) and `consumer` (`run({ eachMessage })`: automatic process span); `withProcessSpan(payload, fn, { consumer, linkOnly, links })` for `eachBatch`; `storeContext` / `withOutbox` / `withSendLinks` (context keys); last-wins carrier, injection into copied messages and headers; `error.type` by walking `.cause` to the protocol code, mapped through the `kerr` table (as Go and Python); D15 record under `StaffOps.OtelHelper.Kafka`; four metrics with the span's context (no exemplars, MQ-D14); key option; schema URL on tracer and meter; `setup()` rejects contrib `instrumentation-kafkajs`; shimmer guard at patch time and when a client builds a producer / consumer; tracing suppression honored; outbox line as MQ8 (owner ruling). Tests: `names`, `send`, `process`, `instrumentation`, `package`, `esm` (fakes), `broker.test.cjs` (gated on `PARITY_KAFKA_BOOTSTRAP`, fails with `PARITY_REQUIRE_KAFKA`); parity `kindKafkaMessage` (`eachBatch` + `withProcessSpan`), the 16 Node.js `kafka_message` statuses flipped to `pass`. Wiring: workspaces, lock file (workspace, link, kafkajs 2.2.4 with the registry integrity), `ci/version.mjs`, `ci/api-range-install.sh`, the six Dockerfiles that copy workspace manifests. ci.yml patch and CHANGELOG text handed to the coordinator. Not built or run on the owner's machine: CI is the first build, lint and run. Design corrections MQ-D3, MQ-D5, MQ-D6, MQ-D7, MQ-D9, MQ-D11, MQ-D14, MQ-D16, MQ-D17, MQ-D21, MQ-D24. Code-review (APPROVE WITH CHANGES) applied: the automatic `eachMessage` span starts from the root context, not the `consumer.run()` context (M2, MQ-D8); `test/contained.test.cjs` for the defensive branches (M3); `api-range-install.sh` checks the patch on kafkajs 2.0.0 and 2.1.0 too (M4, MQ-D3); the `bail` route of code 10 (L6, MQ-D11 / MQ-D21); README linger text (L8); `withProcessSpan` rejects a non-object payload (L9) |
| MX10 | Node.js `@staffops/otel-helper-rabbitmq` (amqplib 2.x): own `InstrumentationBase` (`connect` for the address, publish, sendToQueue, consume, ConfirmChannel); the process span ends when the handler settles; nack/reject/nackAll interception; default templates, anonymous/temporary; confirm nack; metrics; `registerQueueDepth` (MX13); `setup()` rejection of `AmqplibInstrumentation`; MQ18 sentinels. Package README. ≥ 90 % | MX4 | MQ1–MQ14, MQ16–MQ18 | ◐ 2026-12-12 (review round 1 REQUEST CHANGES applied: B1, H1, H2, M1–M3, L1–L3, L5–L7; first CI run pending): `nodejs/packages/otel-helper-rabbitmq` (amqplib **2.2.1 to 2.4** after review H2: 2.x is amqplib's current line, 2.4.4 of 2026-12-11; patch points read in 2.0.1 and 2.4.4; root dev pin `amqplib ~2.4.4`), its own `InstrumentationBase` on the core registry: `lib/connect.js` `connect` (+ the API entries, for an amqplib loaded before `setup()`) for the address, `Connection.prototype.open` / `toClosed` and `Channel.prototype.accept` / `toClosed` for the close reason of a lost confirm, and on both APIs' `Channel` `publish` (`sendToQueue` calls it), `consume` (automatic process span ended when the callback returns, throws or its promise settles), `get`, `nack` / `reject` / `nackAll`, `assertQueue`, and `ConfirmChannel` `publish` (span ended by the confirm: ack Unset, nack `broker-nack`, lost to a close the close reason). `withProcessSpan()`, `storeContext()` / `withOutbox()` (first line at once, then one per reason per 5 min), `withSendLinks()`, `withSendTemplate()`; four metrics with the template else the exchange; `registerQueueDepth()` (MX13: `checkQueue` on its own channel of a promise-API connection, abandon-and-close at the deadline); `setup()` rejects contrib `instrumentation-amqplib`, a foreign shimmer wrapper leaves its file unpatched; `suppressTracing()` honoured on sends. Tests: unit (amqplib's own channel classes on a fake connection; gauge with fakes), broker (`test/broker.test.cjs`, skips without `PARITY_RABBITMQ_URI`), `kindAmqpMessage` runner, the 18 Node.js `amqp_message` statuses flipped to `pass`. Workspace wiring (workspaces, `ci/version.mjs`, `ci/api-range-install.sh`, lock entries hand-written). ci.yml patch and CHANGELOG text handed to the coordinator. Not built or run on the owner's machine: CI is the first run (tsc, eslint, c8 ≥ 90 % unverified). Design corrections MQ-D3, MQ-D6, MQ-D11 (no `Basic.Return` mapping in Node.js), MQ-D12, MQ-D13, MQ-D17, MQ-D21, MQ-D24 |
| MX11 | .NET `StaffOps.OtelHelper.Kafka` (Confluent.Kafka, **helper-owned**, no contrib reference). `OtelHelperProducerBuilder<K,V>` / `OtelHelperConsumerBuilder<K,V>` subclasses holding the config (bootstrap, client id, group id, delivery-report and background-poll settings), returning decorators. Send span over `ProduceAsync` and `Produce(…, handler)`: handler wrapped, partition/offset after ack, ERROR on a failed report, headers replaced on a copy. `Activity.Current` restored on the caller after `Produce`, and set/restored around `Stop()` in the handler thread; a stopped saved activity is replaced by null, never restored; tests on both threads, including a producer built inside an activity that then stops (MQ-D24; `Activity.cs` at runtime v11.0.0, `Stop()` :848, `ValidateSetCurrent` :1439, because SM2's bump brings DiagnosticSource 11.0.0). Delivery reports off → span ends at enqueue, null handler passed through; background poll off → span ends in `Poll()` (tests). MQ18 sentinels (SASL config, headers, payload). `ProcessAsync` with link-only; `Baggage.Current` inject/extract; outbox and send links; Kafka name table by numeric code plus librdkafka local names; D15 record (`StaffOps.OtelHelper.Failure`) inside the wrapper; metrics recorded with the activity current; key option; `ActivitySourceOptions` scope + schema URL (verify the exporter emits it); contrib guard (verify the `Sample=None` listener technique). ≥ 90 % | MX3, MX4 | MQ1–MQ12, MQ15–MQ18 | ☐ |
| MX12 | .NET `StaffOps.OtelHelper.RabbitMQ` (RabbitMQ.Client ≥ 7.3.0, **helper-owned**). The native sources are not subscribed. `ConnectionTracingOptions.Propagator = DistributedContextPropagator.CreateNoOutputPropagator()` through `factory.UseOtelHelper()` (before the first connection; keeps the application's other tracing options; tests: called after a connection, application propagator replaced with one line), with a test that a second subscriber of `RabbitMQ.Client.Publisher` does not change the headers (MQ-D20; the r2 spike was answered by review round 2). Channel → address registry filled by `CreateOtelHelperChannelAsync` from `IConnection.Endpoint` (test with a list of endpoints), `WithServerAddress`, else no `server.*` (MQ-D6). `AddOtelHelperRabbitMQ` touches no factory (test). Cancellation only when the caller's token is cancelled; `ContinuationTimeout` is a failure (test). MQ18 sentinels (URI userinfo, vhost, headers, payload). `PublishAsync` extension: send span, copied headers, OTel propagator + baggage, metrics sampled or not, confirms when tracked. `OtelHelperAsyncConsumer(inner, queue)`: process span, settlement attribute via `NackAsync` / `RejectAsync`, metric, record. Default templates, anonymous/temporary; lower-hyphen AMQP names; outbox and links; gauge (MX13); native-source guard. ≥ 90 % | MX3, MX4 | MQ1–MQ14, MQ16–MQ18 | ☐ |
| MX13 | Gauge cross-check, inside MX6, MX8, MX10 and MX12: verify the passive-declare method per client and the 404 channel close and reopen. Verify abandon-on-timeout per client: Go closes the whole channel with a pending `QueueDeclarePassive` (the waiter gets an error, the connection stays usable, no reply mismatch on a new channel), and with `Config.Recovery` the gauge never blocks the application's connection recovery: missing queue (404), connection lost during a declare, connection lost just before the gauge's `Close()` (MQ-D13; fallback: a connection of its own); Python's owner thread closes and reopens while the callback times out. Name `otelhelper.rabbitmq.queue.messages` with the documented mapping to the receiver; the same diagnostics lines in the four languages | MX4 | MQ14 | ☐ |
| MX14 | Independent validation per package (AGENTS.md change loop step 3): an `observability` and a `dev` agent try to refute each of MX5–MX12 with file:line evidence. `code-review` on each diff. A CHANGELOG (Unreleased) entry per package | MX5–MX12 | all | ☐ |
| MX15 | k8s01 validation (MQ-D22): single-node Kafka (KRaft, a Service name different from the advertised listener) and RabbitMQ in `dev-otel-libs`. Producer and consumer services per language with distinct `service.name`; the cross-language ring per system; link-only and delayed-consume probes. Assertions: per-backend service-graph edges (+1 per message, expired-edge delta), Tempo shape, span-metric dimensions recorded, the four metrics with exemplars resolving to the right span (Node.js NA), Loki records by `messaging_system_name` + `error_type` with bounded-window absence checks and a positive control, gauge vs `messages_ready`. Record the Collector, Tempo and tail-sampling timing settings. Probes in rotation within the namespace capacity. The observability reviewer scores per language and check; the report goes in this spec | MX14 | MQ19 | ☐ |
| MX16 | Release plumbing: Node.js `ci/version.mjs` list and `verify-sums` count (+2), `check-pack.mjs`; .NET exactly-N package checks (`ci.yml:658-663, 853-858, 919`, +2); Go ext lists in `ci.yml` and `testing/verify.sh`; the Python extras in the release notes; the release skill's tag table and package lists; a `specs/README.md` reading-order entry | MX15 | MQ1 | ☐ |
| MX17 | Docs (last, inside A50): root README matrix, `CONSUMING.md`, per-language README/HOW-TO/TESTS. Package READMEs: parent/link mode and its service-graph effects, the outbox deviation from semconv, scope names and a TraceQL example, the settlement attribute (.NET: extensions only), a warning that `message_id` and `correlation_id` are exported on RabbitMQ spans and must not hold business identifiers (Q10), the gauge with its receiver mapping, the key option, double-instrumentation notes, the send-span end points, Python `poll()`. MkDocs library pages. "Known emitted-telemetry gaps" rows: Node.js no exemplars, client-side `error.type` per language, pika `SelectConnection` confirms, kafkajs batch span, `amq.gen-` detection only. CHANGELOG; dashboard panels on the data of the demo leg | MX16, MX21, A50 | MQ19 | ☐ |
| MX18 | Demo leg, backing services (design MQ-D25 items 2, 6, 9; MongoDB MG-D10): first confirm the revised MQ-D25 and MG-D10 (`spec-refuter`, against the demo and soak designs). Then `demo-kafka`, `demo-rabbitmq` and `demo-mongo` in `dev-otel-libs` as `Deployment`s by digest with `emptyDir`: Kafka with an explicit heap and short retention; RabbitMQ with `rabbitmq.conf` from a Secret, mode 0440; MongoDB with the idempotent replica-set start and an explicit cache. `demo.sh` `apply_backing` (all five services of one run, else partial state), `delete`, `render`, `run_cpu` / `run_memory` / `run_pods`, `env_name_denied`; `preflight.py` and hook tests. If the five services and the four languages do not fit together: **stop and ask the owner**, no rotation. Done when all five are Ready next to the four demo languages and come back Ready after each new pod is deleted once | MX15, MongoDB MT7 | MQ20 | ☐ |
| MX19 | Demo leg, producer and consumer per language (Go, Python, Node.js, .NET; MQ-D25 items 1–5): topology declaration and recovery; the api sends to Kafka and, through the outbox store and `demo.outbox.relay`, to RabbitMQ, `ok` only, under one bound; the worker processes both, nacks every tenth RabbitMQ message and registers the gauge on the dead-letter queue; shutdown order within the 15 s grace, `ShutdownBudget` tests extended; demo unit tests, lock files, image inputs in `demo-tag.sh`; application budgets measured again. Images are built **once, with the backends of MT11**. Done when the four languages run on k8s01 with both hops, and both hops resume in the four languages after each broker pod is deleted once under load (recovery time recorded, MQ-D25 item 6) | MX18, MongoDB MT11 (same change), semconv SM10 (same demo files) | MQ20 | ☐ |
| MX20 | Demo leg, `verify.py demo` (MQ-D25 item 8 and "Tools to change"; MongoDB MG-D10): per system and language the send and process spans, outbox parent and link, scope names, four metrics, exemplar (Node.js n/a), a nacked process span, the gauge cell; the messaging-edge threshold for three hops; Redis picks on `messaging.system.name=redis`; `e.edge.db` with both database nodes by name, `b.db_client` filtered on `db_system_name`, `b.mongo_client`; `BACKING_PODS`, `match_ok_trace` and its "13 expected items", `demofixtures.required_spans`; the demo design's "Expected trace" and "Scenario table"; `expected.json`, fixtures, `test_verify_demo.py`, with a test that a MongoDB edge alone fails `e.edge.db`. Done when a run on k8s01 gives the expected result in every cell, scored per language by an observability reviewer | MX19, MongoDB MT11 | MQ20, MG9 | ☐ |
| MX21 | Demo leg, soak tools (MQ-D25 items 6, 7 and "Tools to change"): `soakcount.py` `drain_check` per hop and the hourly K8a check per language and hop, MongoDB included, with a test of one stalled hop; `cal.py` `_drain`, `saturated`, `drain_summary`, `_drain_wait`, `k8b_rate` per hop, the rate cap from the slowest; fixed-family names and counts; `soakextras.py` `norm_span_name`, `sr10-gaps.json`; the backing-service list and the restart rule, outside `ROLL_LIST`, with tests of both outcomes; K-shut expectations; the `soak.py` dry-run seed; platform floors; the K8a rules copied as a dated note into `../soak-simulation/`. A K-cal dry run on k8s01 in which the copy totals are integral; A66's own K-cal measures the values again. Done when the dry run passes and the recovery time of item 6 is fixed; **A66 starts after it** | MX20 | MQ20, MG9 | ☐ |

Cross-spec dependencies:
- A64 (semconv v1.45 migration, `specs/semconv-v1.45/`) owns the .NET 1.21
  bump that MX11/MX12 build on (MX3). The Go, Python and Node.js packages do
  not wait for A64: they emit v1.45 from the start, with local constants.
- The R14 re-soak (A66) runs after MX16 and MX21, with the messaging demo leg
  (owner answer Q1, 2026-12-07). Order of the leg: MX15 → MX18 → MX19 → MX20 →
  MX21 → A66. MongoDB MT7 comes before MX18, and MT11 lands with MX19. MX19 also waits for semconv SM10, which edits the same demo files
  and `verify.py` lines.

## Review round 1 — dispositions (2026-12-04)

Source: the two reviews of r1 (`spec-refuter`, `observability`) and the owner
ruling that .NET spans are helper-owned. "Applied" names where r2 changed
the spec. "Moot" says why the .NET ruling removes the finding; where the
finding's rule still holds for helper-owned code, the row says where it was
kept.

### Spec reviewer

| Id | Finding (short) | Disposition |
|---|---|---|
| B1 | Release gates do not fail on `xfail:MX*` for Go/Python/Node.js | **Applied**: MQ19, MQ-D21 (release-gate text corrected), MX4 (gate extension + synthetic tests) |
| B2 | No .NET RabbitMQ publish-side metric path | **Moot** (native publish spans not used). Kept: the helper's .NET `PublishAsync` records the MQ10 metrics sampled or not (MQ-D2, MX12) |
| H1 | .NET contrib send side: no partition/offset after ack, fire-and-forget failure unmarked, headers appended | **Moot** (contrib not used). Kept for the helper's .NET producer: partition/offset after ack, wrapped `Produce` handler marks ERROR, headers replaced on a copy (MQ-D2, MQ4, MQ11, MX11); case `kafka.fire_and_forget_failure` (MQ-D21) |
| H2 | Duplicate `traceparent`: choose last-wins | **Applied**: MQ6, MQ-D7; case `kafka.duplicate_traceparent_last_wins` |
| H3 | confluent-kafka per-message callback replaces global `on_delivery`; poll/flush dependency | **Applied**: MQ-D24, MQ-D3 entry points take `conf`, MX7 |
| H4 | MQ19 allowed-differences list incomplete | **Applied** after the .NET ruling: MQ19 lists MQ-D5, D6, D11, D12, D13, D14, D24 |
| H5 | RabbitMQ clients are not an owner ruling; scope convention not in ADR-018 R9 | **Applied**: new MQ-D23, Q9; the requirements' rulings section marks the convention and the .NET ruling as not yet in ADR-018 (the coordinator amends; MX2) |
| H6 | .NET RabbitMQ native cleanup/baggage | **Moot** (native spans off). Kept: the .NET carrier propagates OTel `Baggage.Current` (MQ6, MQ-D7, MX12) |
| M1 | kafkajs wraps protocol errors in `.cause`; franz-go wraps `kerr` | **Applied**: MQ-D11 (unwrapping specified, "(not verified)" dropped), MX5, MX9 |
| M2 | Server-address source: amqp091 URL private, kafkajs brokers in a closure | **Applied**: MQ-D6 (source table, `Dial`/`WithServerAddress`, `Kafka` constructor patch), MX6, MX9 |
| M3 | Go: use the `…WithContext` publish APIs; define span end under confirms | **Applied**: MQ-D2 Go row, new MQ-D24, MX6 |
| M4 | DLQ gauge vs rabbitmqreceiver: Sum, resource attrs; "one query" false | **Applied**: MQ-D13 rewritten (helper-owned name, mapping documented, claim dropped), MQ14 |
| M5 | Gauge timeouts: no context in amqp091 `QueueDeclarePassive`, none in pika | **Applied**: MQ-D13 (abandon-and-close per language; 2 s marked chosen, not measured), MQ14, MX13 |
| M6 | Send-failure record: cite both precedents | **Applied**: Q2 |
| M7 | .NET core sanitizer rules = scope growth | **Moot**: no sanitizer rules; .NET spans helper-owned (MQ-D2 note) |
| M8 | .NET exemplars and cancellation | **Moot** for contrib/native. Kept: metrics recorded with the span current (MQ10, MQ-D14), and .NET cancellation → Unset (MQ-D11) |
| M10 | apache/kafka env-only config needs the full KRaft set + health command | **Applied**: MQ-D21 (env list, health command; MX4 checks the set against the pinned tag) |
| M11 | Outbox malformed-map diagnostics once per process per reason with a count | **Applied**: MQ8, MQ-D9 |
| LOW | Re-cite branch refs at tags | **Applied** as work: MX1 re-review |
| LOW | Drop resolved "(not verified)" items | **Applied**: removed for kerr/kafkajs names, .NET contrib items; remaining ones each name a task |
| LOW | 1.21 bump list incomplete (`Exporter.InMemory`, demo locks) | **Moved**: the bump belongs to A64/SV-D1 (MQ-D19 note, MX3) |
| LOW | Go settlement can be intercepted (`Acknowledger`, delivery.go:29) | **Applied**: MQ-D12, MX6 |
| LOW | Key string form / 256-char definition | **Applied**: MQ15, MQ-D15 (256 code points) |
| LOW | `message.id` / `conversation_id` vs R7 rationale | **Applied**: note in MQ-D15, owner question Q10 |
| LOW | MQ12 "the exception message" wording | **Applied**: MQ12 |
| LOW | README reading order | **Kept** in MX16 (no change to `specs/README.md` before commit) |
| Coverage | Missing tasks: release-gate extension, .NET publish path, propagator/baggage | **Applied**: MX4, MX12, baggage round trips in MX5/MX11/MX12 and case `*.headers_traceparent_baggage` |

### Observability reviewer

| Id | Finding (short) | Disposition |
|---|---|---|
| H1 | The Collector servicegraph correlates CONSUMER by links (≥ v0.160); Tempo is parent-only | **Applied**: MQ-D8 rewritten with a per-backend table; MX15 link-only probe and per-backend result |
| H2 | .NET contrib duration/exemplar | **Moot** (contrib not used). Rule kept: the process metric and the MQ12 record are written inside the wrapper with the process span current (MQ10, MQ-D11, MQ-D14) |
| H3 | Node.js metrics have no exemplars; record each metric in the span's context; check exemplars resolve | **Applied**: MQ10, MQ-D14, MQ19, MX15 (Node.js NA, exemplar pre-flight) |
| H4 | DLQ gauge: helper-owned name/keys | **Applied**: MQ14, MQ-D13; Q4 marked "recommended, owner to confirm" |
| H5 | RabbitMQ destinations: anonymous/temporary, default template exchange/queue, composite only in the span attribute | **Applied**: MQ2, MQ3, MQ5, MQ-D6, MQ-D14; Q3 marked "recommended, owner to confirm" |
| H6 | k8s01: distinct service names, cross-language ring, bootstrap name ≠ advertised listener | **Applied**: MQ-D22, MX15 |
| M1 | Carrier last-wins | **Applied** with spec H2 |
| M2 | Extra/ambient links create extra/expired Collector edges | **Applied**: MQ-D8 table, MQ-D10, MX15 (+1 per message, expired delta) |
| M3 | Connector TTL 2 s, Tempo wait 10 s, batch 5 s, tail-sampling decision wait | **Applied**: MQ-D8 (parent mode under lag), MQ-D22 (recorded settings, delayed-consume case) |
| M4 | Failure-record log scopes differ per language | **Applied**: MQ-D11 item 4 (select by `messaging.system.name` + `error.type`), MX15 |
| M5 | AMQP `error.type`: lower-hyphen names | **Applied**: MQ-D11 (`not-found`, …; `broker-nack`) |
| M6 | `operation.duration` end point per client | **Applied**: new MQ-D24, MQ10, parity compares no durations (MQ-D21) |
| M7 | Validation false passes: compressible payload, `messages_ready`, bounded absence windows, k8s01 capacity | **Applied**: MQ-D21 (incompressible bytes, no compression), MQ-D22 (`messages_ready`, positive control, capacity rotation) |
| LOW | Process operation name note | **Applied**: MQ-D6 (`process` for both; the semconv examples allow it) |
| LOW | `otelhelper.` prefix vs reverse-domain | **Applied** as owner question Q6 |
| LOW | Schema URL note | **Applied**: MQ-D16 (.NET `ActivitySourceOptions`, exporter check in MX11) |
| LOW | Verify the span-metrics dimensions claim | **Applied**: marked **(not verified)** in "Backend impact" and MQ-D22; MX15 records them |
| LOW | TraceQL scope query for the lab | **Applied**: MQ-D16, MX17 |
| LOW | Python meter scope until A64 | **Argued**: the messaging packages set their own scope and schema URL on `get_tracer` / `get_meter` (the API takes `schema_url` on the lower leg's SDK 1.42), independent of A64. Nothing waits on A64 in Python (MQ-D4) |
| LOW | Long chains vs Tempo per-trace size limit | **Applied**: MQ-D8 trade-off, promotion trigger below |
| Confirmed | Span kinds, send/process names, `amq.default`, units, buckets, key omission rules | No change |

## Review round 2 — dispositions (2026-12-05)

Source: the round-2 review of r2 (`observability`, upstream read at tags).
It verified most round-1 dispositions. "Partly applied" round-1 items are
completed by the rows below (B2/H1 → HIGH-1/2; H4 → MEDIUM-6; M2 → HIGH-1,
MEDIUM-1; M5 → MEDIUM-4; LOW re-cite → MEDIUM-7).

| Id | Finding (short) | Disposition |
|---|---|---|
| HIGH-1 | .NET `BuildWithOtelHelper` extensions cannot read the builder config (`Config` is `internal protected`, CKNET/ProducerBuilder.cs:65, ConsumerBuilder.cs:32); `IConsumer` has no group id | **Applied**: builder subclasses `OtelHelperProducerBuilder<K,V>` / `OtelHelperConsumerBuilder<K,V>` (MQ-D2, MQ-D3, MQ-D6, MX11) |
| HIGH-2 | .NET `Produce(…, handler)`: `Activity.Stop()` on the poll thread leaks `Activity.Current` (DNR/Activity.cs:845-865) | **Applied**: MQ-D24 lifecycle (restore on the caller; set/stop/restore in the handler; synchronous throw ends the span), with tests on both threads (MX11) |
| HIGH-3 | Native RabbitMQ injects only with its own send activity, but another subscriber makes it overwrite `traceparent` | **Applied**: MQ-D20 sets `ConnectionTracingOptions.Propagator` to the no-output propagator unconditionally on helper-configured factories; spike, conditional wording and "(not verified)" dropped. MQ17 and MQ-D17: guaranteed on helper-configured factories, warned elsewhere; the guard listener's effect on `PublisherHasListeners` documented as harmless (MX12) |
| HIGH-4 | The .NET 1.21 bump was orphaned/circular between messaging and SV-D1 | **Applied** (coordinator decision): A64 task SM2 owns it, with the full list, `Exporter.InMemory` and the demo lock files; MQ1, the R6 row, MQ-D19 and MX3 now say so, and verify only. No "A62/R6 owns" wording is left on the messaging side; the coordinator aligns SV-D1 and ADR-018 (MX2 (b), (c)) |
| MEDIUM-1 | .NET RabbitMQ `server.address`: `IChannel` exposes no connection | **Applied**: a `ConditionalWeakTable<IChannel, Address>` registry filled by the helper's `CreateChannelAsync` / factory extensions, or `WithServerAddress`; otherwise no `server.*` (MQ-D6, MX12) |
| MEDIUM-2 | Go deferred confirm reports not-acked on channel close (AMQPGO/confirms.go:199-214) | **Applied**: `error.type` = the close reason when the channel closed, not `broker-nack` (MQ-D11, MQ-D24, MX6 test) |
| MEDIUM-3 | Confluent.Kafka delivery-report modes (reports off: enqueue return, handler forbidden; background poll off) | **Applied**: MQ-D24 .NET row, MX11 tests (they rely on HIGH-1's config access) |
| MEDIUM-4 | Abandon-on-timeout unverified; pika not thread-safe from the reader thread; Go reply mismatch risk | **Applied**: MQ-D13 marks it (not verified) with MX13; Python uses a dedicated thread that owns the connection; Go never reuses the closed channel |
| MEDIUM-5 | Contract rows A62/A63 and ADR-018:145 are stale | **Listed in MX2** (coordinator changes (a)–(c)); not edited here, per the coordinator |
| MEDIUM-6 | MQ19 omits MQ-D17 and the raw publish paths without a span | **Applied**: MQ19 list; "Paths that give no span" in MQ-D2; MQ-D3 send row |
| MEDIUM-7 | RMQN citations not at the tag | **Applied**: RMQN = v7.3.0; the reference row and MQ-D20 re-cited (sources :55-65, keys :26-35, anonymous :29, injection Channel.BasicPublish.cs:169-183 and :446-493, `linkedContext` :285-301 kept in the MQ-D20 r2 note as history); #2055 marked "not re-checked; nothing depends on it"; MX12 spike dropped |
| LOW | AMQP parity cases listed explicitly | **Applied**: MQ-D21 |
| LOW | .NET `ContinuationTimeout` surfaces as `OperationCanceledException` | **Applied**: MQ-D11 (cancellation only with the caller's token cancelled), MX12 test |
| LOW | Settlement with `multiple=true` / `nackAll` | **Applied**: MQ-D12 (every still-active span covered), MX6 |
| LOW | `messaging/dup` across packages | **Applied**: note in MQ-D4 |
| LOW | MQ-D22 reversal should name the compose alternative | **Applied**: MQ-D22 reversal |
| LOW | KOTEL error lines :264-266 | **Applied**: reference table (at tag `plugin/kotel/v1.7.1`) |
| LOW | amqplib `censorPassword` cite | **Applied**: MQ-D18 |
| LOW | `DeliveryResult.Message` is the helper's copy | **Applied**: MQ-D7 note |
| LOW | MQ18 sentinels in MX6–MX12 | **Applied**: MX5–MX12 rows |

The MQ-D20 r2 note keeps r2's `main`-ref citation
(`RabbitMQActivitySource.cs:288-304`, `Channel.BasicPublish.cs:178-192`) as
written then. The tag lines are in the r3 note and the choice.

## Review J1 of the demo leg — dispositions (2026-12-07, applied in r4.2)

| Id | Finding (short) | Disposition |
|---|---|---|
| B1 BLOCKING | Nothing creates the topology; a replaced broker loses it | **Applied**: declared by the apps, latched readiness, pod-deletion test (MQ-D25 item 2; MX18, MX19). Added: the Kafka consumer is built again after an unknown-topic or topic-id error |
| H1 | One process span name for both hops | **Applied**: names per system (item 1) |
| H2 | K8a can pass with the leg dead | **Applied**: hourly check per hop (item 7; MX21) |
| H3 | No calls, bounds or shutdown order | **Applied**: items 3–5. The workers leave 2 s of the 15 s grace, so the consumer stops during the drive grace |
| H4 | Broker restart rule | **Applied** as the owner ruled, with its own service list (item 6) |
| H5 | Tools missing from MX20 and MX21 | **Applied**: "Tools to change" |
| M1 | Outbox, nack, gauge | **Applied** (owner): items 4, 5, 8, 10. Added: a relay span, so that the link differs from the parent |
| M2 | Heap, retention, no rotation | **Applied**: item 9 |
| M3 | `apply_backing` early return | **Applied**: item 9; MX18 |
| M4 | RabbitMQ credentials | **Applied**: item 9 |

No finding was rejected.

## Promotion triggers (deferred work)

- **Batch processing spans:** a consumer processes batches (kafkajs
  `eachBatch`, confluent-kafka `consume(n)`) and needs one span per batch,
  with per-message links.
- **Receive / settle spans:** an incident where poll latency or settlement
  failures were not visible (MQ-D5 reversal).
- **Node.js Confluent client:** kafkajs breaks on a supported Node.js line,
  or a security fix is not released → port the helper's instrumentation to
  `@confluentinc/kafka-javascript` (design Q8).
- **`kafka.cluster.id`:** a dashboard or the lab needs it (MQ-D6).
- **Other clients** (aiokafka, sarama, kombu/Celery, MassTransit): a service
  that uses one needs messaging visibility.
- **pika `SelectConnection` confirms:** a service on the select connection
  needs publish-nack visibility (MQ-D24).
- **Long consumer chains:** Tempo rejects or truncates a trace for its size
  limit on a parent-mode consumer chain (MQ-D8) → offer link-only per hop as
  the documented fix, or flip the default.
- **Contrib reaches the shape:** an upstream emits v1.45 keys with parent +
  link and ADR-014 errors, and is cheaper to wrap → MQ-D2 reversal for that
  package.

## Review round 3 — dispositions (2026-12-07)

Findings of 2026-12-05 on r3. The four round-2 HIGHs were confirmed as fixed.
The upstream lines were re-read on 2026-12-07 at the release tags.

| Id | Finding (short) | Disposition |
|---|---|---|
| MEDIUM-A | .NET Kafka: restoring a stopped activity is refused, so the caller's activity leaks on the poll thread | **Applied**: clear, then restore only an activity that is not stopped (MQ-D24, MX11 test). `SuppressFlow()` is the recorded alternative |
| MEDIUM-B | Go RabbitMQ with `Config.Recovery`: false `broker-nack`, or a span that never ends | **Applied**: close generation and confirm timeout (MQ-D11, MQ-D24, Q11, MX6 tests). Two remaining limits recorded. Extra, found while reading the recovery code: the Go gauge's `Close()` could block connection recovery (MQ-D13, MX13; **not verified**) |
| MEDIUM-C | .NET RabbitMQ entry points have no usable name or timing | **Applied**: `UseOtelHelper()`, `CreateOtelHelperChannelAsync`, address from `IConnection.Endpoint`; `AddOtelHelperRabbitMQ` reaches no factory (MQ-D2, MQ-D3, MQ-D6, MQ-D20, MQ17, MX12) |
| MEDIUM-D | semconv SV-D1 and the SM2 row do not say that SM2 owns the 1.21 bump | **Applied on this side only**: MX2 (c) covers both places (note in MQ-D19). `specs/semconv-v1.45/` is edited separately; closed 2026-12-07, both places are aligned |
| MEDIUM-E | MQ17 and MQ-D17 contradict the .NET RabbitMQ row | **Applied**: exception stated in both |
| LOW | Requirements text on ADR-018 is stale | **Applied**: cites the 2026-12-05 amendment |

No finding was rejected.
