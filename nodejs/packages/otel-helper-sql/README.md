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
  `db.response.status_code`, `error.type`, and for mysql2 the stack
  (ADR-014, task A36; pg hands the span no error object, so no stack). pg's
  `db.client.operation.duration` keeps upstream's `error.type` (callback
  form only). mysql2 codes are read through a private method of
  instrumentation-mysql2; without it, `_OTHER` and one WARN line.
- pg also records `db.client.operation.duration` and pool metrics
  (`db.client.connection.count`, `.limit`, `.pending_requests`; `.limit` was
  `.max` before semconv v1.45); mysql2 records none.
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
