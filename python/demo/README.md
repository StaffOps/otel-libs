# Python demo apps

The Python language set of the otel-libs demo — `worker` → `api` → `backend`,
PostgreSQL and a Redis Streams queue — as specified in
[`specs/demo-environment/`](../../specs/demo-environment/) (task DE3b). The
shared contract (proto, schema, connection table) is in [`demo/`](../../demo/README.md).

| App | File | Role |
|---|---|---|
| worker | [`worker/worker.py`](worker/worker.py) | One `POST <DEMO_API_URL>/orders` at a fixed rate of one per `DEMO_INTERVAL_SECONDS` (5; a tick, each request its own task) in a root span `demo.drive`, cycling `ok ok business_error ok ok db_error ok ok unhandled ok` (DE-D7); polls `demo:python:orders` every `DEMO_POLL_SECONDS` (2) with `XREADGROUP COUNT 10` (no `BLOCK`) and processes each event in a CONSUMER span whose parent and link are the producer (DE-D6) |
| api | [`api/api.py`](api/api.py) | FastAPI on `DEMO_HTTP_PORT` (8080), `GET /health`: demo span `demo.order.accept`, Redis quote cache (TTL 30 s), `grpc.aio` call to `PlaceOrder`, PRODUCER span `send demo:python:orders` + `XADD` with `traceparent`/`tracestate`/`baggage` fields; answers 201 / 400 (invalid body) / 422 / 409 / 502 (any other gRPC failure) / 500 (`unhandled`); a cache or publish failure is one WARN and the answer stays 201 |
| backend | [`backend/backend.py`](backend/backend.py) | `grpc.aio` server on `DEMO_GRPC_PORT` (50051) with `grpc.health.v1`: applies `demo/sql/schema.sql` at start (one command, no bind parameters), validates `scenario` (`INVALID_ARGUMENT`), demo span `demo.order.process` (any failure there, expected or not, follows ADR-014; an unexpected one answers `INTERNAL` `order failed`) with the custom metrics `demo.orders.processed` / `demo.order.duration`, SQLAlchemy 2 + psycopg 3 |
| shared | [`common/democommon.py`](common/democommon.py) | Settings, scenario cycle, error types (pinned `error.type` through `__otel_error_type__`), the metric `error.type` value |
| shared | [`common/demobrokers.py`](common/demobrokers.py) | The Kafka and RabbitMQ hops of the api and the worker: names, topology declaration loops, Kafka sender (poll thread) and consumer (own thread), RabbitMQ link, the every-10th nack, bounded closes |

### Kafka, RabbitMQ and MongoDB legs

[MQ-D25](../../specs/messaging-instrumentation/design.md) and
[MG-D10](../../specs/mongodb-instrumentation/design.md), through the helper's opt-in
`kafka`, `rabbitmq` and `mongo` packages:

- **api**, `ok` orders only, after the Redis event: a Kafka send to
  `demo.python.orders.kafka` (`kafka_producer(conf)`, `acks=all`; a dedicated poll
  thread serves the delivery reports) and, at the same time, a RabbitMQ publish through
  the outbox: `demo.order.accept` stores its context, an INTERNAL span
  `demo.outbox.relay` publishes inside `rabbitmq.outbox(stored)` (send span: child of
  `demo.order.accept`, link to the relay). Exchange `demo.python.orders.rabbitmq`
  (direct), routing key `order`, `mandatory`, on a channel opened with
  `publisher_confirms=True, on_return_raises=True` (a returned message raises). Both
  sends share one bound of 2 s; a failure, a return or the bound is one WARN
  `order event not published` per hop (`messaging.system.name`, `error.type`), and
  the answer stays 201. `GET /health` is 200 only after both brokers' topology was
  declared once (latched: a later outage does not make the api unready).
- **worker**: a Kafka consumer in its own thread (group `demo-workers-python`,
  `earliest`, auto-commit off): `consumer.process(msg)`, then a synchronous commit,
  one more commit at shutdown; an aio-pika consumer on `demo.python.orders.rabbitmq`
  that nacks every tenth message without requeue (dead-lettered to
  `demo.python.orders.rabbitmq.dlq`, `x-max-length` 10) and acks the others; the gauge
  `otelhelper.rabbitmq.queue.messages` on the dead-letter queue.
- **Topology**: the api and the worker each declare everything (both exchanges, both
  queues with their arguments, both bindings, the Kafka topic with 1 partition), at
  start, after a reconnect or a lost channel, and after an unknown-topic or AMQP 404
  error; "already exists" is success. One loop per broker and process, backoff 0.5 s
  doubling to 10 s, one WARN when it starts failing and one INFO when it recovers.
  After an unknown-topic or topic-id error the Kafka consumer is closed and rebuilt, after a
  backoff that resets only once a message was consumed (one WARN per series). A failing
  handler is one WARN and the consumer goes on. A recreated topic need not raise an error
  (librdkafka can keep the deleted topic's id), so every 10 s the consumer thread also checks
  what it holds: no partition for 60 s, or a partition with unread messages (or a position past
  the end) and nothing consumed for 60 s, declares the topic and rebuilds the consumer
  (WARN `kafka consumer stalled, ...`, `demo.reason` = `no-assignment` / `stalled`). A RabbitMQ queue deleted while the
  connection stays up (`basic.cancel`) is not noticed until the channel or connection is lost.
  The WARN `error.type` values are the helper's send-span names (`UNKNOWN_TOPIC_OR_PARTITION`,
  `_QUEUE_FULL`, `no-route`, `broker-nack`), plus `TimeoutError` at the bound.
- **backend**: after PostgreSQL, an `ok` order is upserted (`update_one`) and read back
  (`find_one`) in `demo_mongo_python.orders`, `_id` = the order id, both under one
  `pymongo.timeout(1.0)` (server selection and connect also 1 s). A failure is one WARN
  `order not mirrored to MongoDB`; the order still succeeds and `demo.order.process`
  stays Unset (the helper's package writes its own ERROR record on the CLIENT span).
- **PostgreSQL replaced** (MQ-D25 item 6): an order whose database work fails with SQLSTATE 42P01
  (undefined table) or 42883 (undefined function) makes the backend apply `demo/sql/schema.sql`
  again (idempotent, the same text as at start; serialized, at most once per 5 s) and retry the
  order once; one WARN `postgres schema missing: applied again` per series (it ends at the next
  order whose database work succeeds).
- **Shutdown**: the consumers stop during the worker's 8 s drive grace; then each
  flush or close has its own timeout (Kafka poll + flush 0.55 s or consumer commit + close
  0.7 s, RabbitMQ channel 0.3 s before its connection 0.3 s, the gauge 0.2 s), together
  at most 1.5 s, before the 5 s telemetry flush. An overrun abandons that call. The
  backend closes the MongoDB client within 1 s.

Telemetry comes from `staffops-otel-helper` with the `redis`, `sql`, `kafka`,
`rabbitmq` and `mongo` extras (plus `aio-pika`), installed from the local tree;
`instrument_redis()` / `instrument_sql()` / `instrument_rabbitmq()` /
`instrument_mongo()` are called before `setup_telemetry()`. Demo spans and instruments use the scope
`otel-libs-demo`. Every failure follows ADR-014 in its owning span
(`demo.order.process`, `demo.order.accept`), which runs in the helper's
`staffops_otel_helper.traced` (contract design D15, A45): status ERROR without
description, `error.type` (`OrderRejectedError`, `OrderExistsError`,
`DemoUnhandledError`, from each class's `__otel_error_type__`), no `exception`
event, and one ERROR record on the logger `staffops_otel_helper.failure` in that
span's context, with `exception.message` and `exception.stacktrace`. Spans that
only propagate a failure (`demo.order.accept` on 422/409/502, `demo.drive`) are
marked by hand and write no failure record.

## Configuration

Environment only (DR0, DE-D13). Passwords are read once from files and never
logged:

| Variable | App | Default |
|---|---|---|
| `DEMO_API_URL` | worker | `http://demo-python-api:8080` |
| `DEMO_INTERVAL_SECONDS`, `DEMO_POLL_SECONDS` | worker | `5`, `2` |
| `DEMO_HTTP_PORT` | api | `8080` |
| `DEMO_BACKEND_ADDR` | api | `demo-python-backend:50051` |
| `DEMO_REDIS_ADDR`, `DEMO_REDIS_PASSWORD_FILE` | worker, api | `demo-redis:6379`, — (required) |
| `DEMO_GRPC_PORT` | backend | `50051` |
| `DEMO_PG_HOST`, `DEMO_PG_DB`, `DEMO_PG_USER`, `DEMO_PG_PASSWORD_FILE` | backend | `demo-postgres` (`host[:port]`), `demo_python`, `demo_python`, — (required) |
| `DEMO_SCHEMA_FILE` | backend | `/etc/otel-libs-demo/schema.sql` (baked into the image) |
| `DEMO_KAFKA_BOOTSTRAP` | worker, api | `demo-kafka:9092` |
| `DEMO_RABBITMQ_HOST`, `DEMO_RABBITMQ_PORT_AMQP`, `DEMO_RABBITMQ_USER`, `DEMO_RABBITMQ_PASSWORD_FILE` | worker, api | `demo-rabbitmq`, `5672`, `demo`, — (required) |
| `DEMO_MONGO_URI` | backend | `mongodb://demo-mongo:27017/?replicaSet=demo` |

`DEMO_KAFKA_PORT` and `DEMO_RABBITMQ_PORT` are never read: Kubernetes sets
service-link variables with those names.

`seq` starts at 1; order ids are `ok-<seq mod 500>` and `ord-<seq mod 500>`;
customers `cust-a`, `cust-b`, `cust-c`; amounts `10 + seq mod 90`, except
`business_error`, which sends 5000 (the backend rejects any amount over 1000).
`db_error` is a plain `INSERT` of `dup-<run>`. The consumer group is created at
`$` with `MKSTREAM` after an existence check (no failing command on a normal
start); the worker recreates it after a `NOGROUP` reply. Invalid numeric
settings fall back to the default with one warning (DE-D7 r3.4/r3.5). On a
4xx the api's `demo.order.accept` is ERROR with no description, `error.type`,
event or log. The run id of the run tokens (`rej-<run>`, `dup-<run>`, `unh-<run>`) is read
from `otel_libs.run` in `OTEL_RESOURCE_ATTRIBUTES` (`local` when absent); the
apps set no resource attribute themselves.

## Build and test (Docker only)

```bash
# Images, from the repository root (each Dockerfile has a Dockerfile.dockerignore allow-list)
docker build --platform linux/amd64 -f python/demo/backend/Dockerfile -t otel-libs-demo-python-backend:dev .
docker build --platform linux/amd64 -f python/demo/api/Dockerfile     -t otel-libs-demo-python-api:dev .
docker build --platform linux/amd64 -f python/demo/worker/Dockerfile  -t otel-libs-demo-python-worker:dev .

# Unit tests, coverage gate 90 % (also: testing/verify.sh --only demo-python)
python/demo/run-tests.sh

# Regenerate the hashed lock after changing requirements.in
python/demo/lock.sh
```

Images: `python:3.11-slim` by digest (the tests run on the same digest), a venv from
[`requirements.lock`](requirements.lock) (`--require-hashes --no-deps`), the
helper from `python/` with `--no-deps --no-build-isolation` (its build backend
`hatchling` is in the lock and removed afterwards), stubs generated from the shared proto
at build time (`grpcio-tools` is removed from the runtime image), bytecode
compiled at build (read-only root filesystem works), user `65532`.
