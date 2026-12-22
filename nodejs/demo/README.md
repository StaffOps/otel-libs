# Node.js demo apps (`demo-node-*`)

The Node.js set of the otel-libs demo — `worker` → `api` → `backend` with the
shared PostgreSQL and Redis — specified in
[`specs/demo-environment/`](../../specs/demo-environment/) (task DE3c). The
shared contract (proto, schema, connection table) is described in
[`demo/README.md`](../../demo/README.md).

| App | Service | Role | Helper packages |
|---|---|---|---|
| `worker/` | `demo-node-worker` | load driver (`POST /orders` every `DEMO_INTERVAL_SECONDS`, root span `demo.drive`, scenario cycle of DE-D7) and queue consumer (`XREADGROUP` without `BLOCK` every `DEMO_POLL_SECONDS`, CONSUMER span `process demo:node:orders` with a link to and parent = the producer); Kafka consumer (`eachMessage`, commit after each message) and RabbitMQ consumer (every tenth message nacked into the dead-letter queue, whose depth gauge it registers) | core, `-redis` (node-redis), `-kafka` (kafkajs), `-rabbitmq` (amqplib), `-pino` |
| `api/` | `demo-node-api` | express `POST /orders` (span `demo.order.accept`), Redis quote cache, gRPC client of `PlaceOrder`, PRODUCER span `send demo:node:orders` + `XADD`; for an `ok` order a Kafka send and a RabbitMQ publish through the outbox (span `demo.outbox.relay`) | core, `-redis` (node-redis), `-kafka` (kafkajs), `-rabbitmq` (amqplib), `-pino` |
| `backend/` | `demo-node-backend` | gRPC `demo.v1.OrderService` (proto loaded at run time), span `demo.order.process`, `pg` upsert + read-back, for an `ok` order a MongoDB `updateOne` (upsert) + `findOne`, metrics `demo.orders.processed` / `demo.order.duration` | core, `-sql` (pg), `-mongo` (mongodb), `-pino` |

Each app's `main.js` requires the helper first, calls one
`setup({ instrumentations: [<factory>()] })` with the opt-in factory created
inside the call (load order, HOW-TO §9), then loads `app.js`.

Start-up and idle behaviour (design DE-D11 r3.6): the api's `GET /health`
answers 200 only when Redis is connected and the backend's `grpc.health.v1`
answers SERVING; the worker sends its first order only after that 200 (probed
with tracing suppressed). The queue read (`XREADGROUP`) always runs with
tracing suppressed, as in the other languages; each message's CONSUMER span
and its `XACK` are traced.

## Messaging and MongoDB legs

Specified in
[`specs/messaging-instrumentation/design.md`](../../specs/messaging-instrumentation/design.md)
MQ-D25 and
[`specs/mongodb-instrumentation/design.md`](../../specs/mongodb-instrumentation/design.md)
MG-D10 (tasks MX19, MT11).

| Object | Name |
|---|---|
| Kafka topic (1 partition, replication 1), group, `client.id` | `demo.node.orders.kafka`, `demo-workers-node`, `demo-node-api` / `demo-node-worker` |
| RabbitMQ direct exchange and queue, routing key | `demo.node.orders.rabbitmq`, `order` |
| Dead-letter exchange (`fanout`) and queue (`x-max-length` 10) | `demo.node.orders.rabbitmq.dlq` |
| MongoDB database, collection | `demo_mongo_node`, `orders` (`_id` = the PostgreSQL order id) |

- **Topology**: the api and the worker each declare all of it (`lib/kafka.js`,
  `lib/rabbitmq.js`) at start, on every new RabbitMQ channel (after a reconnect
  or a channel closed by an AMQP 404), and after a failed Kafka send or an
  unknown-topic consumer crash (the consumer is closed and built again).
  "Already exists" is success. Declaration loops back off from 0.5 s to 10 s.
  The api's `GET /health` answers 200 only after both topologies were declared
  once; the state is latched.
- **api, `ok` only** (`lib/order-events.js`): a Kafka send (`acks: -1`) and a
  RabbitMQ publish through the outbox: `demo.order.accept` stores its context
  with `storeContext()`, the INTERNAL span `demo.outbox.relay` publishes inside
  `withOutbox()`, so the publish span is a child of `demo.order.accept` and
  links to `demo.outbox.relay`. Publishes are `mandatory` on a confirm channel
  with a `messageId` each; a `'return'` with that id before the confirm is a
  failure (`MessageReturnedError`); the message id is an opaque uuid in hex.
  Messages are published with `persistent: false`: the brokers run on
  `emptyDir`, so persistence would buy nothing (MQ-D25 item 9). Exchanges,
  queues and the dead-letter objects are declared durable.
  Both hops run at once under one bound of 2 s; a failure, a return or the
  bound (`TimeoutError`) is one WARN record per hop (`order event not
  published`, `messaging.system.name`, `error.type`) and the order is still
  answered 201. The WARN's `error.type` is the one the helper's send span
  gets: the Kafka protocol name (`UNKNOWN_TOPIC_OR_PARTITION`), the AMQP reply
  name of a return (`no-route`). A Kafka send whose declaration is still
  pending at the bound is skipped, never sent late. `demo.outbox.relay` stays
  Unset on a failure: the send span carries the error.
  One Kafka send ends within 10 s: connection timeout 1 s, request timeout
  1.5 s, produce acknowledgement timeout 1 s, one retry with at most 0.36 s of
  backoff (kafkajs has no single delivery timeout; `kafkaSendWorstCaseMs` adds
  the parts up, 7.36 s, not measured).
- **worker**: Kafka `eachMessage` (the package's process span) logs the event
  and commits offset + 1 inside it, on the consumer that delivered it
  (`autoCommit: false`, `fromBeginning: true`). A crash kafkajs does not
  restart (`restart: false`) builds a new consumer; an unknown-topic crash
  that kafkajs restarts only declares the topic again;
  RabbitMQ `consume` with manual acks: every tenth message is nacked without
  requeue (the broker dead-letters it), the others acked, inside the callback;
  a handler failure is one WARN and the message is still settled. A RabbitMQ
  connection attempt times out after 5 s.
  The gauge `otelhelper.rabbitmq.queue.messages` is registered for the
  dead-letter queue on every new connection.
- **backend** (`lib/mongo.js`): after the PostgreSQL work of an `ok` order,
  `updateOne` with upsert and `findOne` on the same `_id`, best effort under one
  bound of 1 s (also the driver's `serverSelectionTimeoutMS`); a failure or the
  bound is one WARN (`order not mirrored to MongoDB`, `error.type` = the
  server code as the helper's span has it) and the order succeeds. The 1 s is
  also the driver's `connectTimeoutMS` and `timeoutMS` (client-side operation
  timeout), so an abandoned call ends in the driver too.
- **PostgreSQL replaced** (`backend/service.js`): a new `demo-postgres` pod
  (`emptyDir`) has the roles but not the schema. When an order's query fails
  with 42P01 (undefined table) or 42883 (undefined function), the backend
  applies `schema.sql` again (idempotent, the start-up statement; serialized,
  at most once per 5 s), writes one WARN per series (`postgres schema missing:
  applied again`), and retries that query once (MQ-D25 item 6).
- **Shutdown** (`lib/shutdown-plan.js`): stop the server or the consumers (the
  worker's during its drive grace, 7.5 s since MX19, was 8 s; the final Kafka
  commit runs before kafkajs `stop()`, then the current message and its commit
  finish), flush the producers (RabbitMQ confirms, Kafka disconnect), close the
  clients, RabbitMQ channel before its connection, each call with its own
  timeout, 1.5 s together per app; the Redis close (api, worker) and the
  PostgreSQL pool end (backend) 0.3 s each; then the telemetry flush (5 s). The
  backend closes the MongoDB client (1 s) after the PostgreSQL pool. Worker:
  7.5 + 1.5 + 0.3 + 5 = 14.3 s of the 15 s pod grace.

`lib/` holds the logic the three share (scenario cycle, error types,
gRPC status mapping, messaging attributes and propagation, order
processing); it is unit-tested in `test/`. The owning spans
`demo.order.process` and `demo.order.accept` run in the helper's `withSpan`
(contract design D15, A45): a failure leaving them sets status ERROR without
description and `error.type` (the class's `Symbol.for('otel.error_type')`
value: `OrderRejectedError`, `OrderExistsError`, `DemoUnhandledError`), no
`exception` event, and one correlated ERROR record with the message and the
stack. Spans that only propagate a failure are marked by hand (`lib/failure.js`
`markPropagated`, or a plain status) and write no failure record. The unit
tests install the published helper pins, so `withSpan` itself is exercised by
the image smoke, not by `test/`.

## Environment

Every setting comes from the environment (DE-D2, DE-D13); passwords are read
once from files and never logged.

| Variable | App | Default |
|---|---|---|
| `OTEL_SERVICE_NAME`, `OTEL_RESOURCE_ATTRIBUTES` (with `otel_libs.run=<run>`), `OTEL_EXPORTER_OTLP_ENDPOINT`, `OTEL_EXPORTER_OTLP_PROTOCOL`, `OTEL_METRIC_EXPORT_INTERVAL` | all | helper defaults |
| `DEMO_API_URL` (base URL; `/orders` is appended) | worker | `http://demo-node-api:8080` |
| `DEMO_REDIS_ADDR` (`host[:port]`), `DEMO_REDIS_PASSWORD_FILE` | worker, api | `demo-redis:6379`; file required |
| `DEMO_INTERVAL_SECONDS`, `DEMO_POLL_SECONDS` | worker | `5`, `2` |
| `DEMO_HTTP_PORT`, `DEMO_BACKEND_ADDR` (`host:port`) | api | `8080`, `demo-node-backend:50051` |
| `DEMO_GRPC_PORT`, `DEMO_PG_HOST` (`host[:port]`), `DEMO_PG_DB`, `DEMO_PG_USER`, `DEMO_PG_PASSWORD_FILE` | backend | `50051`, `demo-postgres`, `demo_node`, `demo_node`; file required |
| `DEMO_SCHEMA_FILE` | backend | `/etc/otel-libs-demo/schema.sql` (baked into the image) |
| `DEMO_KAFKA_BOOTSTRAP` (comma-separated `host:port`) | worker, api | `demo-kafka:9092` |
| `DEMO_RABBITMQ_HOST`, `DEMO_RABBITMQ_PORT_AMQP`, `DEMO_RABBITMQ_USER`, `DEMO_RABBITMQ_PASSWORD_FILE` | worker, api | `demo-rabbitmq`, `5672`, `demo`; file required (vhost `/`) |
| `DEMO_MONGO_URI` | backend | `mongodb://demo-mongo:27017/?replicaSet=demo` |

`DEMO_KAFKA_PORT`, `DEMO_RABBITMQ_PORT` and `*_SERVICE_HOST` are never read:
Kubernetes service-link variables of the `demo-kafka` / `demo-rabbitmq`
Services use those names.

The run id in the scenarios' error messages (`rej-<run>`, `dup-<run>`,
`unh-<run>`) is `otel_libs.run` from `OTEL_RESOURCE_ATTRIBUTES`, else `local`
(design DE-D7 r3.4). The api serves `GET /health` (503 until Redis is connected and the backend is SERVING); the backend serves
`grpc.health.v1.Health` (`""` and `demo.v1.OrderService` are `SERVING` once the
schema is applied).

## Build and test

Images build from the repository root; the helper packages are built and
packed from the workspace source and installed over the published pins of
`package.json` / `package-lock.json`, so an image always runs the helper code
of its commit. After that install the build checks `npm ls --omit=dev`
against the locked tree and fails on any drift. The `-kafka`, `-rabbitmq`
and `-mongo` packages are not published yet: `package.json` lists them as
optional peer dependencies (`0.3.0-rc.2`), so `npm ci` neither locks nor
fetches them, the images install them from the same workspace tarballs, and
the optional peer edge keeps `npm ls` free of extraneous packages. Once they
are on npmjs they move to `dependencies` like the other helper packages. Base
images are pinned by digest:

```bash
docker build --platform linux/amd64 -t otel-libs-demo-node-backend:dev -f nodejs/demo/backend/Dockerfile .
docker build --platform linux/amd64 -t otel-libs-demo-node-api:dev     -f nodejs/demo/api/Dockerfile .
docker build --platform linux/amd64 -t otel-libs-demo-node-worker:dev  -f nodejs/demo/worker/Dockerfile .
```

Unit tests (coverage gate 90 % on `lib/`): `testing/verify.sh --only demo-node`.

`nodejs/demo` is its own npm package with its own lockfile, **not** a member
of the `nodejs/` workspace: the workspace's lint, typecheck, pack, version
and publish checks cover the published packages only.
