# MX15 messaging probe contract (testing/k8s/messaging/)

Every probe program (one per language: go, python, node, dotnet) implements this contract. The
checker `testing/k8s/messagingprobe.py` (verify.py messaging) relies on it exactly. Programs are
test tools: plain, readable, no library code. In-code comments in English. Never print secrets
(the RabbitMQ password, the AMQP URL), payloads or header values; print queue/topic names and
error *types* only.

## Pods and processes

A *leg* is one Kubernetes Job = one pod. Each container is one process of one language, one
system (kafka or rabbitmq) and one role. Containers of a pod share an emptyDir at
`$PROBE_SYNC_DIR` (default `/sync`) for start/stop coordination (files, see below).

Leg kinds:
- language leg `<lang>-<system>`: four containers, all the same language image:
  `producer`, `producer-off`, `consumer`, `linkonly`.
- ring leg `ring-<system>`: four containers, one per language (go, dotnet, python, node), role `ring`.

## Environment (set by probe.sh; the program validates what it uses and exits 1 on a bad value)

- `PROBE_LANG` go|python|node|dotnet; `PROBE_SYSTEM` kafka|rabbitmq;
  `PROBE_ROLE` producer|producer-off|consumer|linkonly|ring; `PROBE_RUN` the run id ([a-z0-9-]).
- `PROBE_PREFIX` = `mq.<run>.<lang>` (language legs). Names derived from it (topics for Kafka,
  queues for RabbitMQ): `<prefix>.main`, `<prefix>.linkonly`, Kafka `<prefix>.big`,
  RabbitMQ `<prefix>.rpc`, `<prefix>.dlq`, `<prefix>.missing` (never created).
- `PROBE_DELAY_S` (default 40): the delayed message's handler sleeps this long.
- `PROBE_TIMEOUT_S` (default 240): overall deadline; on expiry exit 1.
- `PROBE_LINGER_S` (default 6): after the role's work, keep running this long (metric export,
  gauge collection) before the helper's shutdown/flush.
- `PROBE_SYNC_DIR` (default /sync).
- Kafka: `KAFKA_BOOTSTRAP` = `probe-kafka-bootstrap:9092` (a Service name that differs from the
  broker's advertised listener `broker.probe-kafka.<ns>.svc.cluster.local:9092`; give the helper
  / client exactly this bootstrap). `KAFKA_GROUP` = consumer group id for consumer roles.
  Topics are created by probe.sh before the pod starts (1 partition; `<prefix>.big` has
  `max.message.bytes=1024`). Auto topic creation is OFF on the broker.
- RabbitMQ: `RABBITMQ_HOST` (`probe-rabbitmq`), `RABBITMQ_PORT` (5672), `RABBITMQ_USER`,
  `RABBITMQ_PASSWORD` (from a Secret), `RABBITMQ_VHOST`. Connect with these parts (host and port
  given to the client as host/port or in a URL the program builds in memory; never logged).
  The user, password and vhost all start with `parity-secret` (MQ18 sentinels).
- Ring: `PROBE_RING_PREFIX` = `mq.<run>.ring`; `PROBE_RING_IN` = index i to consume from
  `<ring prefix>.<i>` (empty = none); `PROBE_RING_OUT` = index j to send to `<ring prefix>.<j>`
  from inside each process span (empty = none); `PROBE_RING_START` = index to start the ring on
  (only go: 0), `PROBE_RING_MESSAGES` (default 2); `PROBE_RING_PEERS` = the other ring languages
  (go waits for their ready files).
- Standard OTel vars come from probe.sh (`OTEL_SERVICE_NAME`, `OTEL_RESOURCE_ATTRIBUTES`,
  `OTEL_EXPORTER_OTLP_ENDPOINT`, `OTEL_EXPORTER_OTLP_PROTOCOL=grpc`, `OTEL_METRIC_EXPORT_INTERVAL=1000`,
  `OTEL_BSP_SCHEDULE_DELAY=1000`, and `OTEL_TRACES_SAMPLER=always_off` for `producer-off`).
  The program uses the helper's normal setup (as the MongoDB probe of the same language does) and
  its shutdown/flush at the end. Service names: `mq-<lang>-<system>-<role>`.

## Coordination files (in PROBE_SYNC_DIR)

- `consumer-ready`: written by `consumer` after its subscription/consume is active (Kafka: after
  the group assignment or first poll returned; RabbitMQ: after declares, gauge registration and
  basic_consume).
- `linkonly-ready`: written by `linkonly` likewise.
- `producer` and `producer-off` wait (poll every 200 ms, up to PROBE_TIMEOUT_S) for BOTH ready
  files before sending.
- Ring: each ring container writes `ring-ready-<lang>` after its declares and its consume is
  active; go waits for its own consume and the files of `PROBE_RING_PEERS`, then starts.
Writes are create-and-close of an empty file; nothing else is shared.

## Spans the probe itself creates (tracer/ActivitySource scope `mq-probe`)

- `producer` and `producer-off`: one root span `mq.probe` (INTERNAL, no parent) for the whole
  run, attributes `probe.lang`, `probe.system`; one child `mq.probe.step` (INTERNAL) per step,
  attribute `probe.step` = the step name. Every send of a step happens with its step span current
  (so the helper's send span is a child of the step span).
- `ring` go starter: per ring message one root span `mq.probe.ring` (INTERNAL), attribute
  `probe.ring.message` = 1..N (int); the send to ring.<start> happens under it.
- No other probe spans. Consumers create no spans of their own: the helper's process wrapper
  makes the process span (use the language's documented process wrapper / consume helper; the
  automatic one where the package has one).

## Message markers and sentinels

Every message carries header `x-probe-case` = the case (below) and header
`x-probe-secret` = `parity-secret-header`. The payload is the JSON
`{"case":"<case>","secret":"parity-secret-payload"}` (bytes, UTF-8), except `<prefix>.big`
(4096 bytes: that JSON padded with spaces). Kafka messages carry the key `parity-secret-key`.
Never put a sentinel into a message id, correlation id, client id or group id.

## Handler outcomes by `x-probe-case` (consumer, linkonly and ring roles)

- `ok`, `ok-acks0`, `linkonly`, `ring`: success.
- `fail`: the handler raises/returns an error whose `error.type` is `ProbeHandlerError`, set
  through the language's D15 override (Go `ErrorType() string`, Python `__otel_error_type__`,
  Node.js `Symbol.for('otel.error_type')`, .NET `exception.Data["otel.error_type"]` or the type
  name if that is how D-NET17 works: the resulting value must be exactly `ProbeHandlerError`).
- `unsampled`: same, `error.type` = `ProbeUnsampledError`.
- `delayed`: sleep PROBE_DELAY_S inside the handler (inside the process span), then success.
- `nack` (RabbitMQ only): inside the handler, nack the delivery with requeue=false through the
  package's settlement path (so the span gets `otelhelper.messaging.settlement=nack`); no error.
- `rpc` (RabbitMQ only, queue `<prefix>.rpc`): inside the handler publish the reply through the
  helper to the default exchange ("") with routing key = the request's `reply_to`, the request's
  correlation id, header `x-probe-case` = `rpc-reply` (and the secret header, payload as above);
  then success.
RabbitMQ settlement: success → ack; `fail` / `unsampled` → after the process wrapper finished with
the error, nack requeue=false (the message dead-letters into `<prefix>.dlq`); `nack` → settled
inside the handler as above. The consumer catches the handler errors it expects (fail,
unsampled) and continues; any other error is a probe failure (exit 1 at the end).

## Roles, language legs

### Kafka

- `consumer` (group `KAFKA_GROUP`, `auto.offset.reset=earliest`, default process mode):
  consumes `<prefix>.main` until it processed **7** messages (ok x3, fail, ok-acks0, delayed,
  unsampled), each through the helper's process wrapper, commits, lingers, flushes, exits.
- `linkonly`: same on `<prefix>.linkonly` with the package's **link-only** option
  (Go `WithLinkOnly()`, Python `link_only=True`, Node.js `{ linkOnly: true }`,
  .NET `LinkOnly = true`), until **2** messages.
- `producer` (helper-instrumented producer, `acks=all`), steps in this order, each under its
  `mq.probe.step` span:
  1. `send`: 3 messages case `ok` to `<prefix>.main` (each awaited / delivery confirmed).
  2. `fail`: 1 message case `fail` to `<prefix>.main`.
  3. `acks0`: a second helper-instrumented producer with acks=0 (franz-go
     `RequiredAcks(NoAck())` + `DisableIdempotentWrite()`, librdkafka `acks=0`, kafkajs
     `send({acks: 0})`, Confluent.Kafka `Acks.None`) sends 1 message case `ok-acks0` to `<prefix>.main`.
  4. `linkonly`: 2 messages case `linkonly` to `<prefix>.linkonly`.
  5. `broker_error`: 1 message case `big` (4096-byte payload) to `<prefix>.big`; the broker
     answers MESSAGE_TOO_LARGE. The error is expected: catch it, log its type, continue. If the send
     unexpectedly succeeds, that is a probe failure.
  6. `delayed`: 1 message case `delayed` to `<prefix>.main`.
  Then flush producers, linger, shutdown, exit.
- `producer-off` (process sampler always_off): one root `mq.probe` with one step `unsampled`:
  1 message case `unsampled` to `<prefix>.main`. Linger, shutdown, exit.

### RabbitMQ

All publishes go through the helper's publish path with **publisher confirms on** (wait for the
confirm of each publish).
- `consumer`: declares (durable, not exclusive, not auto-delete) `<prefix>.dlq`;
  `<prefix>.main` with arguments `x-dead-letter-exchange=""` and
  `x-dead-letter-routing-key=<prefix>.dlq`; `<prefix>.linkonly`; `<prefix>.rpc`. Registers the
  package's queue-depth gauge for exactly [`<prefix>.dlq`, `<prefix>.missing`] (the missing queue
  is expected: no data point, one diagnostics line). Consumes `<prefix>.main` and `<prefix>.rpc`
  (manual ack, prefetch 1) through the helper (default process mode) until it processed **7**
  main messages (ok x3, fail, nack, delayed, unsampled) and **1** rpc request. Lingers (the gauge
  must export the final DLQ depth 3), shutdown, exit. Never consumes the DLQ.
- `linkonly`: declares `<prefix>.linkonly` (same arguments as the consumer), consumes it with the
  link-only option until **2** messages.
- `producer`, steps in order, each under its `mq.probe.step` span, default exchange "" with
  routing key = the queue name unless stated:
  1. `send`: 3 x case `ok` → `<prefix>.main`.
  2. `fail`: 1 x `fail` → `<prefix>.main`.
  3. `nack`: 1 x `nack` → `<prefix>.main`.
  4. `rpc`: declare a server-named exclusive auto-delete queue (`""` → `amq.gen-…`), consume it
     through the helper (it is anonymous), publish 1 x `rpc` → `<prefix>.rpc` with `reply_to` =
     that queue and a correlation id; wait (max 30 s) until the reply was processed by the helper's
     process wrapper in this process (handler: success, ack).
  5. `linkonly`: 2 x `linkonly` → `<prefix>.linkonly`.
  6. `broker_error`: on a dedicated channel (confirms on), publish 1 x `ok` to the exchange
     `<prefix>.no-such-exchange` (never declared): the broker closes the channel with 404; the
     publish/confirm fails with `error.type` `not-found`. Expected: catch, continue.
  7. `closed_channel`: open a channel, close it yourself, then publish 1 x `ok` → `<prefix>.main`
     on it: expected failure `channel-error` (MX14 fix). Catch, continue. (It never reaches the queue.)
  8. `delayed`: 1 x `delayed` → `<prefix>.main`.
  Then linger, shutdown, exit.
- `producer-off`: as Kafka: 1 x `unsampled` → `<prefix>.main`.

## Ring leg (one system per leg)

Containers go, dotnet, python, node, role `ring`, service `mq-<lang>-<system>-ring`:
go: START=0, IN=3, OUT=empty; dotnet: IN=0 OUT=1; python: IN=1 OUT=2; node: IN=2 OUT=3.
Each container consumes `<ring prefix>.<IN>` through the helper (default mode; Kafka group
`KAFKA_GROUP`, earliest), and inside each process span sends one message case `ring` to
`<ring prefix>.<OUT>` through the helper (when OUT is set). RabbitMQ: each container declares its
IN and OUT queues (durable, no arguments) before writing its ready file. go, after its consume is
active and the peers' ready files exist, sends PROBE_RING_MESSAGES messages case `ring` to
`<ring prefix>.<START>`, each under its own root `mq.probe.ring` span, then waits until it
processed the same number from `<ring prefix>.<IN>`. Every relay exits after processing
PROBE_RING_MESSAGES messages (+ linger). Kafka ring topics are pre-created by probe.sh.

## Exit status and logs

Exit 0 when the role did exactly what this contract says (expected errors seen as expected,
counts reached before the deadline, flush succeeded), else 1. Log lines to stdout/stderr: one
per step or case with the outcome and, for failures, the error *type* only.

## Choices the programs made where this contract left room (2026-12-14, before the first run)

- `<prefix>.linkonly` is declared without arguments by both RabbitMQ roles that declare it.
- RabbitMQ `broker_error` uses the routing key `<prefix>.main` (Go, Node.js).
- Go RabbitMQ consumes the RPC reply queue with `WithQueueFlags(Anonymous, Temporary)`; .NET marks it
  `Anonymous` only (no `messaging.destination.temporary`); Python and Node.js take the flags from the
  declare. The checker asserts `anonymous` only.
- Node.js Kafka `consumer` uses `eachBatch` + `withProcessSpan` (an `eachMessage` handler that throws
  is redelivered by kafkajs) and heartbeats while the delayed handler sleeps; `linkonly` and `ring`
  use the automatic `eachMessage` span.
- Python sets the RabbitMQ heartbeat to at least 3 x `PROBE_DELAY_S` (the delayed handler blocks the
  BlockingConnection) and silences pika's logger (its lines can quote the vhost).
- Kafka producers disable compression (and .NET idempotence) so the 4 KiB message reaches the broker
  over its 1024-byte limit.
- .NET and Node.js nack a failed RabbitMQ delivery from a wrapper around the helper's consumer, after
  the process span ended.
