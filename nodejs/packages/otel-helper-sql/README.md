# @staffops/otel-helper-sql

SQL instrumentation for [`@staffops/otel-helper`](https://github.com/StaffOps/otel-libs/blob/main/nodejs/README.md): `pg`
(node-postgres, with `pg-pool`) and `mysql2`, through the official
`@opentelemetry/instrumentation-pg` and `-mysql2`.

> **Release candidate `0.3.0-rc.2`**, published to npmjs (dist-tag `next`, with
> provenance) and to GitHub Packages. Install an exact version, the same as
> the core's (the peer dependency pins it):
> `npm install @staffops/otel-helper@0.3.0-rc.2 @staffops/otel-helper-sql@0.3.0-rc.2`.
> Never a bare `npm install @staffops/otel-helper-sql`: until the first
> stable release, `latest` is a deprecated `0.0.0-bootstrap.0` placeholder.

```js
const { setup } = require('@staffops/otel-helper');
const { sqlInstrumentation } = require('@staffops/otel-helper-sql');

setup({ instrumentations: [sqlInstrumentation()] }); // or sqlInstrumentation({ pg: true, mysql2: false })
const pg = require('pg'); // after setup()
```

- Spans carry `db.system.name` and, until 1.0, the legacy `db.system` and
  `db.statement` (= `db.query.text`)
  (`OTEL_SEMCONV_STABILITY_OPT_IN=database` drops the legacy keys; `db.system.name` is always written), `db.query.text` as
  written — never the bound values — and `server.address`, `server.port`,
  `db.namespace`. No connection string or credentials.
- A failed query keeps status ERROR without a description, with
  `db.response.status_code` and `error.type` = the PostgreSQL SQLSTATE
  (`23505`) or the MySQL server error number (`1062`), pool queries included;
  without one (a refused
  connection, a client error, the mysql2 streaming form) `error.type=_OTHER`.
  Message text never reaches these attributes. The exception event keeps
  only `exception.type` (pg; mysql2 records none), and one ERROR record in
  the span's context (logger `otel-helper`: OTLP, else a stdout JSON line
  with `trace_id` / `span_id`) carries the message, `db.system.name`,
  `db.response.status_code`, `error.type`, and the error's stack
  (ADR-014, task A36): mysql2's error object, and pg's, kept where pg hands
  it to the query's callback or promise (instrumentation-pg records only a
  sanitized text). pg connects and the mysql2 streaming form have no stack.
  mysql2 codes are read through a private method of
  instrumentation-mysql2; without it, `_OTHER` and one WARN line.
- One span per call (specs/semconv-v1.45 SV12, task SM15): pg's `pg.connect`
  and `pg-pool.connect` spans are exported only when the connect fails (one
  ERROR span and one record; a pool connect failing with its `pg.connect`'s
  error is that one span); a successful `pool.query()` has its query span
  only. mysql2 has no connect span; a `pool.query()` / `pool.execute()` whose
  pool cannot connect gets one helper ERROR span, one record and one point
  (ruling Q17; HOW-TO). Not covered: an application's own `getConnection()`
  and `PoolCluster` queries.
- Metrics: `db.client.operation.duration` (seconds), one point per query span
  that ends, sampled or not, recorded by the helper for both drivers (scope
  `StaffOps.OtelHelper.Sql`; instrumentation-pg's own is off). A failure has
  `error.type` and, with a code of the server, `db.response.status_code`, in
  every form, with the values of the span unless a span processor of yours sets
  them. Pool metrics (`db.client.connection.count`, `.limit`,
  `.pending_requests`; `.limit` was `.max` before semconv v1.45) for pg only.
  Legacy keys on the duration (gap note, 2026-12-10): the legacy keys are guaranteed on spans only. On `db.client.operation.duration` the languages differ (measured on k8s01, SM11 runs sm11a and sm11b, 2026-12-10): Go and Python also write `db.system` and `db.name` (Prometheus `db_system`, `db_name`), Node.js (this package) only `db.system`, .NET neither. Select the metric by `db_system_name` (and `db_namespace`).
  The event forms of both drivers can leave the span open, without a point
  (HOW-TO).
- Scope (task SM14): every pg and mysql2 span and every metric is under
  `StaffOps.OtelHelper.Sql` with this package's version and, for the metrics,
  schema URL `https://opentelemetry.io/schemas/1.45.0`; before, pg's spans and
  pool metrics were under `@opentelemetry/instrumentation-pg` and mysql2's spans
  under `@opentelemetry/instrumentation-mysql2`. Go and Python use the same name.
- A Unix socket is its path in `server.address` (pg `<dir>/.s.PGSQL.<port>`),
  without `server.port`.
- A row value that a pg type parser or a mysql2 `typeCast` function (mysql2 2.2.0
  or newer) rejects is not a database failure: the span is Unset, the point a
  success, and there is no record; the application gets its error. Not covered:
  the mysql2 event form and pg's native client, which give an ERROR span and a
  record whose message may quote the value.
- One `sqlInstrumentation()` per process and per `setup()`; create it
  before loading the libraries (before or after requiring
  `@staffops/otel-helper`: its first call builds the core instrumentations
  first, task A41). `pg` and `mysql2` stay your app's
  dependencies. This package installs `@types/pg` and `@types/pg-pool`
  (runtime dependencies of `@opentelemetry/instrumentation-pg`).

Exports (the 0.x API contract, [API stability](https://github.com/StaffOps/otel-libs/blob/main/nodejs/README.md#api-stability-0x)):
`sqlInstrumentation(options?)`, `VERSION`; types `SqlInstrumentationOptions`, `SqlInstrumentation`.

Details and caveats: [HOW-TO §9](https://github.com/StaffOps/otel-libs/blob/main/nodejs/HOW-TO.md#sql-staffopsotel-helper-sql).
Peer dependencies: `@staffops/otel-helper` (same version),
`@opentelemetry/api` `>=1.10.0 <1.11.0`. Node.js 22.15.0 or newer.
License: Apache-2.0.
