# Semantic conventions v1.45 migration — requirements

**Status**: r7.1 — r4.2 was reviewed and the owner questions answered 2026-12-07; r5 carries the corrections measured in the Go part, r6 those of the .NET part, r7 those of the Python part, r8 those of the Node.js part, r8.1 those of its review.
r1 (2026-12-04), r2 (2026-12-05), r3 and r4 (2026-12-07) were reviewed; every finding's disposition is in
[tasks.md](tasks.md) ("Review r1 dispositions", "Review round 2 dispositions", "Review of r3").
Origin: task A64 of
[`../config-contract-v0.3/tasks.md`](../config-contract-v0.3/tasks.md),
[ADR-018](../decisions/ADR-018-0.3.0-scope-expansion.md) rulings R9, R10, R12
and R13, and two owner rulings of 2026-12-04 relayed by the coordinator (scope
names `StaffOps.OtelHelper.<Package>` for the existing opt-ins; one database
span per API call), and the owner ruling of 2026-12-07 on Q13 (all of Go
contrib to v0.73.0). Design: [design.md](design.md). Tasks: [tasks.md](tasks.md).

> *Corrected 2026-12-05 (r2, review r1):*
> 1. SV3 said "no `messaging.system` by default" and design SV-D4 claimed the
>    messaging transition plan has no spec basis. Semconv
>    `docs/messaging/messaging-spans.md:48-73` defines `messaging` and
>    `messaging/dup` and says existing instrumentations SHOULD NOT change
>    their default before the conventions are stable (H1). SV2/SV3 now follow
>    one rule (design SV-D3): a key carried by **released 0.2.x output** stays
>    by default next to its v1.45 replacement; a key only 0.3 release
>    candidates carried is replaced. Adding the v1.45 key by default departs
>    from that SHOULD by owner ruling R10.
> 2. SV2 covered only the status key; Python and Node.js gRPC lacked
>    `rpc.system.name` and the stable `rpc.method` (H2).
> 3. SV6's unsampled-exemplar acceptance was impossible with the `trace_based`
>    filter (M7); SV12 overreached on `network.peer.*` and called the one-span
>    rule a semconv requirement (M8); SV10 allowed `xfail` at 0.3.0 final,
>    weaker than ADR-018 (M4).
> 4. Missing: Go MySQL `driver.ErrSkip` (X1, S-H1), R10's "core-emitted keys"
>    beyond gRPC (M13), the Go v1.48 bump effects (H6), version-dependent
>    Python pool names (M2), the Collector span-metrics dimensions (found in
>    r2), and the Python driver-instrumentation rules (S-H5).

> *Amended 2026-12-09 (r12, SM16; owner rulings of 2026-12-09; design SV-D13 r12 note):* SV13
> gains the units and attribute keys of the Python system metrics, the disabled-metric rule for
> their old and new names, the removal of `process.runtime.*`, and the httpx / requests
> `network.peer.*` rule; SV10 gains B66–B71.

> *Amended 2026-12-09 (r13, SM14; design SV-D11 r13 note):* SV11's scope version is the package
> version in the language's own spelling (.NET the informational version, not `0.3.0.0`); a
> missing Python distribution leaves it empty, warned once. The 1.45.0 schema URL also covers the
> Python system-metrics meter (SM16 rewrites every instrument of it); its name stays upstream's,
> because SV11 names only the opt-in packages. A disabled-metric rule keyed on a scope keys on the
> emitted name, and in Python also on contrib's name for an application's own instrumentor.
> SV10 gains B72–B77.

> *Corrected 2026-12-08 (r8.1, review of the Node.js change and owner answer on B49; design r8.1 note):*
> SV3 removes the older destination keys of Node.js in every mode; B51 is gone.

> *Corrected 2026-12-08 (r8, measured in the Node.js part; design r8 note):* SV10 missed B49 and B50. SV2's
> "every gRPC span" does not hold for a Node.js client failure without a gRPC status. SV3 gains the
> older messaging keys of Node.js.

> *Corrected 2026-12-07 (r7.1, review of the Python change; design r7.1 note):* SV3 names
> `aws.queue_url` and `http.status_code` for Python too; SV2 excepts a closed server stream whose
> status is not known; SV10 gains B48.

> *Corrected 2026-12-07 (r7, measured in the Python part; design r7 note):* SV10 missed B42–B47.
> SV2 said every gRPC span carries `rpc.status_code`; a Python client failure without a gRPC
> status (a closed channel) has none. SV1 gains the Python SDK effects.

> *Corrected 2026-12-07 (r6, measured in the .NET part; design r6 note):* SV10 missed B37–B41.
> No requirement changed its meaning; "Go or .NET record `rpc.server.call.duration`" (SV2)
> holds for Go only, because .NET records no RPC metric.

> *Corrected 2026-12-07 (r5.1, independent review of the Go change; design r5.1 note):*
> SV14 gains the size limit and the panic text as a third limit; B27 covers older helpers.

> *Corrected 2026-12-07 (r5, measured in the Go part; design r5 note):* SV10 missed
> B34–B36. SV14 keeps its text: the rule it points to (design SV-D14 item 3) also hides a
> name that carries an encoded separator (`token%3Dsecret=1`).

> *Corrected 2026-12-07 (r4.2, upstream re-check J2; owner answer):* SV1 covered the
> Go SDK's side effects but not those of the .NET 1.21 bump; SV10 missed B31–B33.

> *Amended 2026-12-07 (r4.1, owner answers):* every question is answered
> ([tasks.md](tasks.md), "Owner questions"). No requirement changed its meaning; SV2,
> SV3, SV4, SV7, SV12 and SV13 now cite the answer they rest on.

> *Corrected 2026-12-07 (r4, review of r3; Q14 answered by the owner):* SV6 and
> SV12 allowed a suppressed span to hide a failure (S1); SV7 did not require the
> SQLAlchemy label set (S5); SV9's syntax error was not parameterized (S1); SV14
> promised more than names-only redaction gives, covered spans the helper does not
> create, and overrode the user's upstream variable (S2, S3, S6); SV10 missed
> B27–B30.

> *Corrected 2026-12-07 (r3, review round 2; Q13 ruled by the owner):*
> 1. "Go contrib v0.73 bump" was out of scope as unreleased. It was released on
>    2026-12-05 and the owner ruled on 2026-12-07 that **all** of Go contrib moves
>    to v0.73.0 in A64, `otelhttp` and `runtime` included. SV14 and SV15 are new;
>    SV1, SV2 and SV10 changed (H1).
> 2. SV2 promised the `rpc/old` / `rpc/dup` metrics of otelgrpc; v0.73.0 removed
>    the modes. It also missed Python's `net.peer.*` and `rpc.user_agent` (M7).
> 3. SV6 said no span for any skipped MySQL attempt; that holds only with
>    interpolation off (M1). It now also names unsampled parents (B1).
> 4. SV7 did not cover a caller's `cursor_factory`, `AsyncConnection` (H2), or an
>    application that instruments the driver after the helper (M6).
> 5. SV11 kept the upstream schema URL on rewritten instruments (M3).

## Context

The four helpers declare the resource schema `https://opentelemetry.io/schemas/1.43.0`
(`go/resource.go:26`, `python/staffops_otel_helper/setup.py:200`,
`nodejs/packages/otel-helper/src/internal/setup.ts:249`,
`dotnet/StaffOps.OtelHelper/ResourceSetup.cs:31`), and the SQL, Redis and AWS
opt-ins, the gRPC failure rules (D16) and the exception-detail records
(ADR-014) are written against semconv v1.43.0. ADR-018 R10 moves every helper,
the existing opt-ins included, to **v1.45.0** in 0.3.0.

What changes between v1.43.0 and v1.45.0 for the keys these helpers touch
(verified 2026-12-04, re-confirmed by the r1 spec review; sources: schema files
`https://opentelemetry.io/schemas/1.44.0` and `/1.45.0`, release notes v1.44.0
(2026-08-04) and v1.45.0 (2026-11-02), a diff of `model/` at the two tags;
full list in design "Semantic-convention changes"):

- `rpc.response.status_code` → `rpc.status_code` (stable); RPC spans,
  `rpc.method`, `rpc.system.name` and `rpc.*.call.duration` are stable.
- `messaging.system` → `messaging.system.name`; `aws_sqs` → `aws.sqs`.
- metrics `db.client.connection.max` and `db.client.connections.max` →
  `db.client.connection.limit`; pool metrics gain `db.system.name`,
  `db.namespace`, `server.address`, `server.port`.
- `system.memory.state` keeps only `used` and `available` (`free`, `buffers`,
  `cached` deprecated).
- recommended `rpc.*.call.duration` buckets changed.
- unchanged: `db.client.operation.duration`, database span keys of PostgreSQL,
  MySQL, SQL Server, Redis, DynamoDB, HTTP, `error.type`, `aws.*`, `go.*` and
  `dotnet.*` runtime metrics.

Requirement ids use the prefix `SV`; task SM0 adds it to
`tools/trace_matrix.py` `ID_PATTERN` (`tools/trace_matrix.py:62`).

## Requirements

### SV1 — Resource schema URL 1.45.0

- WHEN any helper builds its resource THEN the resource's schema URL SHALL be
  `https://opentelemetry.io/schemas/1.45.0`, the same literal in four
  languages.
- WHEN the .NET helper declares 1.45.0 THEN it SHALL reference OpenTelemetry
  .NET core 1.21.x (which declares 1.45.0), so an application's `AddService`
  produces no schema merge conflict. A64 task SM2 makes that bump, in every .NET
  project and the demo lock files.
- WHEN Go imports semconv for a key THEN it SHALL import
  `go.opentelemetry.io/otel/semconv/v1.45.0` (the legacy `v1.26.0` import for
  legacy `db.system` values stays).
- WHEN the Go SDK moves to v1.48.0 THEN behavior changes it brings (the
  `otel/log/global` move, stdout exporter output, `TracerProvider.Shutdown`)
  SHALL be handled or recorded as breaking rows (design SV-D1).
- WHEN the .NET core moves to 1.21.0 THEN the behavior changes it brings (design
  SV-D1, ".NET effects") SHALL be handled or recorded as breaking rows. The helper
  SHALL NOT change the propagator: the `traceparent` flags .NET now sends SHALL be
  documented with the upgrade order, Go before .NET (owner, 2026-12-07).
- *(r7)* WHEN the Python caps move to SDK 1.46 / contrib 0.67 THEN the lower bounds
  SHALL stay, both ends SHALL be tested, and the behavior changes (design SV-D1, "Python
  effects") SHALL be handled or recorded as breaking rows.
- WHEN A64 lands in Go THEN `otelhttp`, `otelgrpc`, `runtime` and `otelaws` SHALL
  be v0.73.0 and `otelslog` v0.21.1 in every Go module of the repository (owner,
  2026-12-07), and the CHANGELOG SHALL name the minimum versions consumers
  inherit (Go, grpc, aws-sdk-go-v2).

### SV2 — gRPC keys

- WHEN a gRPC CLIENT or SERVER span ends THEN it SHALL carry
  `rpc.status_code` = the canonical code name (`OK`, `NOT_FOUND`, …) and
  `rpc.system.name=grpc`, in every language, OK and failed calls alike (*r7*: not a Python
  client call that failed without a gRPC status, nor a Python server stream that grpcio closed
  without a cancel, nor, *r8*, a Node.js client call that failed locally without a code or a Node.js call whose error has a negative code: they carry no status key).
- WHEN Go or .NET export a gRPC span THEN it SHALL NOT carry
  `rpc.response.status_code` (a key only 0.3 release candidates carried).
- WHEN Python or Node.js export a gRPC span THEN the 0.2.x keys
  (`rpc.grpc.status_code`, `rpc.system`, `rpc.service`, `rpc.method` with the
  method name only) SHALL follow the RPC opt-in rule of design SV-D3: kept by
  default (owner, Q1, 2026-12-07); with `rpc` in `OTEL_SEMCONV_STABILITY_OPT_IN` (and no `rpc/dup`)
  removed and `rpc.method` set to the fully-qualified method; with `rpc/dup`
  kept, `rpc.method` fully qualified.
- WHEN Go or .NET record `rpc.server.call.duration` or
  `rpc.client.call.duration` THEN a status attribute on the point SHALL be
  `rpc.status_code`.
- WHEN a Python gRPC SERVER span carries `net.peer.ip`, `net.peer.port` or
  `rpc.user_agent` THEN it SHALL also carry `network.peer.address`,
  `network.peer.port` (integer) and `user_agent.original`, and the old keys
  (`net.peer.name` included) SHALL follow the same opt-in rule.
- WHEN the D16 server-failure rule or the ADR-014 record reads a gRPC code THEN
  it SHALL read `rpc.status_code` first and fall back to the deprecated keys.

### SV3 — AWS messaging keys

- WHEN an AWS SDK span targets SQS or SNS THEN it SHALL carry
  `messaging.system.name` = `aws.sqs` or `aws.sns` in every language.
- WHEN `OTEL_SEMCONV_STABILITY_OPT_IN` holds no `messaging` token, or holds
  `messaging/dup`, THEN the span SHALL also carry `messaging.system` with the
  v1.43 registry value (`aws_sqs`, `aws.sns`) (design SV-D4; owner, Q2, 2026-12-07).
- WHEN it holds `messaging` without `messaging/dup` THEN the span SHALL NOT
  carry `messaging.system`.
- WHEN the helper detects a messaging span THEN it SHALL accept either key and
  either SQS value as input.
- WHEN Python botocore writes the pre-v1.43 keys `messaging.url`,
  `messaging.destination`, `messaging.destination_kind`, or .NET AWS or (*added 2026-12-07, r7.1*)
  Python botocore writes `http.status_code` / `aws.queue_url`, THEN the helper SHALL map them to their
  v1.45 keys (`aws.sqs.queue.url`, `messaging.destination.name`,
  `http.response.status_code`) or drop them where v1.45 has no key (M13).
- *(r8.1; owner, 2026-12-08)* WHEN Node.js instrumentation-aws-sdk writes `messaging.destination` or
  `messaging.destination_kind` THEN the helper SHALL remove them in every mode, mapping the first to
  `messaging.destination.name` where that key is absent; the SQS queue URL SHALL be `aws.sqs.queue.url`.

### SV4 — Database connection-pool metric names

- WHEN an upstream the helper wires records `db.client.connection.max` (Node.js
  `instrumentation-pg`, .NET Npgsql) THEN the exported name SHALL be
  `db.client.connection.limit`.
- WHEN the Python `[sql]` extra attaches SQLAlchemy pool metrics itself THEN it
  SHALL use the same instrument name the installed contrib uses for its own
  engines (feature-detected), never a second name for the same pool.
- WHEN an upstream emits the pre-stable `db.client.connections.*` family (Go
  redisotel, .NET MySqlConnector) THEN the helper SHALL leave the family
  unchanged, including `db.client.connections.max` that the v1.45 schema maps to
  `db.client.connection.limit`, and the departure SHALL be documented (design
  SV-D5; owner, Q3, 2026-12-07).
- WHEN `OTEL_HELPER_DISABLED_METRICS` names a pool metric THEN both the old and
  the renamed name SHALL disable it.

### SV5 — Database and Redis spans re-verified on v1.45

- WHEN the SQL and Redis opt-ins emit spans and `db.client.operation.duration`
  THEN keys, units and buckets SHALL match v1.45.0 (unchanged from v1.43.0),
  proven by the existing tests with their citations moved to v1.45.0.

### SV6 — Go SQL duration recorded in the DB CLIENT span context (A43, R13)

- WHEN Go `ext/otelsql` records `db.client.operation.duration` for a statement
  that has a span THEN it SHALL record it with a context whose active span is
  that DB CLIENT span, sampled or not.
- WHEN the exemplar filter is `trace_based` and the span is sampled THEN the
  exemplar's span id SHALL be the DB CLIENT span's id; WHEN it is unsampled THEN
  no exemplar SHALL be attached.
- WHEN the helper records the point THEN XSAM's point for the same statement
  SHALL NOT be exported (one point per statement), and the point SHALL carry the
  same `error.type` as today (driver code, else `_OTHER`) and the bucket advice
  `0.001 … 10`.
- WHEN the driver returns `driver.ErrSkip` (go-sql-driver/mysql with arguments
  and interpolation off, or a statement it cannot interpolate) THEN the skipped
  attempt SHALL produce no duration point and no correlated record; for the
  MySQL driver with interpolation off it SHALL produce no span either; the
  fallback statement SHALL produce exactly one span and one point (design SV-D7).
- WHEN the server rejects the fallback's PREPARE, or an explicit one, THEN the call
  SHALL give one ERROR CLIENT span named by the statement summary, with the
  server code, one duration point and one correlated record; the point and the
  record also when unsampled.
- WHEN a connect or a row fetch fails THEN the helper SHALL emit an ERROR CLIENT span
  and one correlated record; WHEN a prepare, connect or fetch succeeds THEN it SHALL
  emit no span for it.
- WHEN the parent is remote and unsampled THEN each statement SHALL still give
  exactly one duration point.
- WHEN the demo runs THEN `go/b.db_client` SHALL pass.

### SV7 — Python raw DB-API drivers in `[sql]` (R12)

- WHEN `instrument_sql()` runs and PyMySQL, mysqlclient, psycopg or psycopg2 is
  importable THEN the helper SHALL instrument it through the official contrib
  DB-API instrumentation with the helper's tracer and meter provider wrappers,
  so its CLIENT spans get the helper's span rules (ERROR without description,
  `error.type` and `db.response.status_code` from the driver code, query-summary
  span name, ADR-014 record, legacy-key rule).
- WHEN a driver statement completes THEN exactly one
  `db.client.operation.duration` point SHALL be exported, in the driver span's
  context, sampled or not, with the same label set as the SQLAlchemy path (legacy
  keys by the opt-in rule, `db.response.status_code` and `error.type` on failure, no
  `db.operation.name`); `db.client.response.returned_rows` SHALL NOT be
  exported (design SV-D8; owner, Q7, 2026-12-07).
- WHEN SQLAlchemy runs over an instrumented driver THEN one statement, a pool
  pre-ping included, SHALL produce one CLIENT span and one point (the SQLAlchemy
  one), with the sync and the asyncio engine.
- WHEN a driver is not installed THEN nothing SHALL be enabled or written; WHEN
  the application already instrumented the driver THEN the helper SHALL not
  instrument it again and SHALL warn once through the `staffops_otel_helper`
  logger (`[OtelHelper]` prefix); WHEN the application calls the driver
  instrumentor's `instrument()` after the helper THEN a statement SHALL still
  give one span.
- WHEN the application passes its own `cursor_factory` (psycopg2, psycopg) or uses
  `psycopg.AsyncConnection` THEN its cursor type SHALL keep working and its
  statements SHALL be instrumented.

### SV8 — Node.js SQL duration histogram (mysql2; pg since 2026-12-08)

- WHEN `@staffops/otel-helper-sql` instruments mysql2 and a query span ends THEN
  the helper SHALL record `db.client.operation.duration` (unit `s`, buckets
  `0.001 … 10`, `db.system.name=mysql`, `db.namespace`, `server.address`,
  `server.port`, on failure `error.type` and `db.response.status_code`, no
  `db.operation.name`) in that span's context.
- *(Owner, 2026-12-08, design SV-D10 R1)* WHEN a pg query span ends THEN the helper SHALL
  record the same metric with `db.system.name=postgresql`, with the two failure labels in the
  callback, promise and pool forms, and instrumentation-pg's own duration SHALL NOT be
  exported; its pool metrics SHALL be.
- *(Owner, 2026-12-08, design SV-D10 R2)* WHEN a pg type parser or a mysql2 `typeCast` function rejects a
  row value THEN the span SHALL be Unset, the point a success, no record written, and the
  application SHALL get its error; a protocol, server or connection error SHALL stay a failure.

### SV9 — MySQL validated on k8s01 in four languages (R12)

- WHEN the MySQL probe runs on `k8s01` (namespace `dev-otel-libs`, one MySQL
  pinned by digest) THEN, per language, the checks of design SV-D9 SHALL pass or
  carry an owner-ruled gap.
- WHEN Python runs the probe THEN it SHALL cover raw PyMySQL and SQLAlchemy over
  PyMySQL with `pool_pre_ping=True`.
- WHEN any language runs the probe THEN its syntax-error statement (1064) SHALL be
  parameterized.
- WHEN Go runs the probe THEN it SHALL run these statements without
  `interpolateParams` (the `ErrSkip` path, the failed PREPARE included).

### SV10 — Parity, demo, soak inputs and migration notes

- WHEN 0.3.0 final is tagged THEN every parity case asserting a v1.45 key SHALL
  pass in all four languages or be an owner-ruled gap (ADR-018); `xfail:<task>`
  is allowed only before final. The release gates are stricter than that: they
  reject an `xfail` at every release tag, release candidates included (as .NET
  DN11; SM1, 2026-12-07).
- WHEN the demo apps write messaging spans THEN they SHALL write
  `messaging.system.name` (and, by the SV-D4 default, `messaging.system`), and
  `testing/k8s/verify.py` and the demo unit tests SHALL check the new key.
- WHEN a soak judgment keys on a renamed key or label (`testing/k8s/soak/sr10-gaps.json`) THEN it SHALL be updated before A66 runs.
- WHEN 0.3.0 is released THEN `CHANGELOG.md` SHALL list every dashboard-visible
  change (design B1–B77) under "Breaking — telemetry output changes" and the
  Collector span-metrics dimension change under "Collector / platform
  prerequisites"; the `url.query` exposure for applications that call otelhttp
  directly (B27) SHALL be the first Go line, marked as a security note. The upgrade order of B31 SHALL be a prominent note
  above the breaking list.

### SV11 — Instrumentation scope name per opt-in package (owner ruling 2026-12-04, R9)

- WHEN the SQL, Redis or AWS opt-in of any language creates a span or a metric
  instrument, or upstream does so through a provider the helper passes, THEN the
  scope name SHALL be `StaffOps.OtelHelper.Sql`, `StaffOps.OtelHelper.Redis` or
  `StaffOps.OtelHelper.AWS`, identical in four languages, with the helper
  package version as the scope version.
- WHEN a scope is re-scoped from an upstream request THEN spans and untouched
  instruments SHALL keep the schema URL upstream requested; every instrument the
  helper owns or rewrites SHALL declare `1.45.0`, so one metric name never has
  two schema URLs under one scope (design SV-D11).
- WHEN upstream creates the span or instrument on a source the helper cannot
  rename (.NET driver and contrib `ActivitySource` / `Meter` names, Python
  dbapi meters where no provider is passed) THEN the name SHALL be listed in the
  documented scope-name table (Q9).
- WHEN a rule keys on a scope name (views, span-name processors, A65
  `disabled_tracers` patterns) THEN it SHALL see the emitted (re-scoped) name;
  patterns on upstream names stop matching re-scoped paths, as
  [`../scope-filter/`](../scope-filter/design.md) SF-D10/SF-D11 r2 record.

### SV12 — One database span per API call (owner ruling 2026-12-04)

- WHEN an application makes one database client API call, including retries
  the client library performs inside that call, THEN the helper SHALL emit one
  DB CLIENT span for it. Semconv only says a client span SHOULD cover the call's
  duration including retries (`docs/db/database-spans.md` v1.45.0 lines
  450-458) and does not forbid other spans; suppressing them is the owner's
  ruling. Where `network.peer.*` is emitted, it SHALL be the last contacted
  node's (line 325).
- WHEN an upstream emits further DB CLIENT spans for the same call (per-attempt,
  row iteration, prepare, session reset, connect, pool pre-ping) THEN the helper
  SHALL suppress them, or the owner SHALL rule the gap; findings recorded in
  design SV-D12 with evidence. The Go gaps of Q10 are accepted (owner, 2026-12-07). A suppressed span SHALL NOT hide a failure: the
  error still gives a span and a record.
- WHEN the helper records `db.client.operation.duration` THEN it SHALL record
  one point per API call.

### SV13 — Other core-emitted semantic-convention keys (R10, M13)

- WHEN the Python helper enables `SystemMetricsInstrumentor` THEN metric names
  that v1.45 renamed, and the exact equivalents design SV-D13 lists, SHALL be
  exported under the v1.45 name and with the v1.45 unit, and their attribute keys
  and values SHALL follow the SV-D13 table (owner rulings 2026-12-09); deprecated
  attribute values (`system.memory.state` `free`, `buffers`, `cached`) SHALL be
  kept as upstream emits them, with the missing `available` a recorded gap (design
  SV-D13; owner, Q12, 2026-12-07).
- WHEN `OTEL_HELPER_DISABLED_METRICS` (or `disabled_metrics`) matches the old or
  the new name of a renamed system metric THEN that metric SHALL NOT be exported
  (*r12*).
- WHEN the Python helper enables `SystemMetricsInstrumentor` THEN it SHALL NOT
  create the `process.runtime.<implementation>.*` metrics (owner ruling
  2026-12-09; replacements in SV-D13).
- WHEN contrib httpx or requests, instrumented by the Python helper, starts a
  client span for a URL whose host is not an IP literal THEN the span SHALL carry
  neither `network.peer.address` nor `network.peer.port`; `server.address` keeps
  the host name (owner ruling 2026-12-09).
- WHEN any helper's core emits another semconv key THEN SM16's inventory SHALL
  list it with its v1.45 status; a key that v1.45 renamed SHALL be migrated or
  recorded as an owner-ruled gap.

### SV14 — Go HTTP telemetry on otelhttp v0.73.0 (owner ruling 2026-12-07)

- WHEN a server span from `NewHTTPHandler` records `url.query` THEN no parameter
  value SHALL reach the span, a sampler or a processor: every value is `REDACTED`,
  and a part whose name may hide one is `REDACTED` as a whole (design SV-D14 item 3;
  Q14, owner, 2026-12-07). The attribute SHALL have at most 2048 bytes, cut between two
  parameters (*r5.1*). Spans of an application's own otelhttp handler, and of an older
  helper built with otelhttp v0.73.0 or newer, are out of reach and documented (B27).
  Documented limits: a secret as a well-formed parameter name, a secret in the path, and
  the text of a panic that quotes the URL (`exception.message`; *r5.1*, unchanged
  behavior, a separate task). Client spans from `NewHTTPTransport`: `url.full` SHALL keep the ten-name redaction (A28, A30).
- WHEN a request carries a `traceparent` THEN the Go server span SHALL be
  recorded as a child of it (the redaction SHALL NOT change the provider chosen).
- WHEN a Go HTTP client request runs THEN the span SHALL be named `{method}`
  (A58) and, on a status of 400 or more or below 100, the span and
  `http.client.request.duration` SHALL carry `error.type` = the status code (A56).
- WHEN a Go HTTP server response is a 5xx THEN A40's `error.type` rules SHALL hold,
  and `error.type` SHALL agree with `http.response.status_code`, also when the
  body is sent with `io.Copy`.
- WHEN Go decides whether an opt-in HTTP metric is recorded THEN the order SHALL be:
  code option > the user's `OTEL_GO_X_HTTP_METRICS_OPTIN` for the names it lists >
  `OTEL_HELPER_HTTP_OPT_IN_METRICS` > off; on means the body sizes as before the
  bump and `http.client.active_requests`.
- WHEN a handler or transport was built too early for a code option THEN the
  helper SHALL warn once.

### SV15 — Removed Go migration switches are reported

- WHEN `OTEL_SEMCONV_STABILITY_OPT_IN` holds `rpc/old` or `rpc/dup`, or
  `OTEL_GO_X_DEPRECATED_RUNTIME_METRICS` is true, THEN the Go helper SHALL write one
  diagnostics line per process saying what no longer has an effect (design SV-D15).
- WHEN runtime metrics are exported THEN the default `go.*` names and attributes
  SHALL be those of v0.72.0.

## Acceptance checklist

- [ ] SV1 schema literal 1.45.0 in four languages; .NET on core 1.21.x; the
      `AddService` C6 test flipped, the foreign-schema test kept; Go v1.48 effects
      handled (tests) or recorded.
- [ ] SV2 parity cases `grpc.*rpc_status_code*`, `grpc.rpc_mode_*` pass in four
      languages; Python/Node.js OK and ERROR, CLIENT and SERVER covered.
- [ ] SV3 AWS tests per language: default, `messaging`, `messaging/dup`,
      detection by either key, legacy botocore / .NET keys mapped.
- [ ] SV4 metric-name tests (Node.js pg, .NET Npgsql, Python both contrib legs);
      `OTEL_HELPER_DISABLED_METRICS` with old and new names.
- [ ] SV6 Go tests: capturing meter sees the DB span id (sampled and unsampled);
      SDK `trace_based` test (sampled exemplar = DB span; unsampled none); fake
      driver returning `ErrSkip`; real MySQL parameterized statement (one span,
      one point); `SELEC ?` and a missing table with an argument, sampled and unsampled;
      fetch and connect errors; unsampled remote parent (one point per statement); XSAM-order guard; demo `go/b.db_client` pass; A43 closed.
- [ ] SV7 Python tests against real PyMySQL, mysqlclient, psycopg, psycopg2;
      driver code on the point for sampled and unsampled failures; label set equal
      to SQLAlchemy's;
      `cursor_factory`, `AsyncConnection`; double-span with `pool_pre_ping` (sync
      and asyncio); instrumented by the application before and after the helper.
- [ ] SV8 Node.js mysql2 and pg histogram tests against real MySQL and PostgreSQL; row values against malformed rows, later failures and lost connections; pg versions checked.
- [ ] SV9 probe report per language with the observability reviewer's score.
- [ ] SV10 demo, demo unit tests, `verify.py`, fixtures, soak files, CHANGELOG.
- [ ] SV11 scope-name tests per package and language (spans and metrics);
      scope-name table; scope-filter cross-spec case.
- [ ] SV12 per-language span-per-call measurement in design SV-D12; fixes or
      owner-ruled gaps.
- [ ] SV13 Python system-metrics inventory and views; core key inventory.
- [ ] SV14 Go tests: secrets sweep over a server span and a recording sampler (ten
      names, `token`, a bare part, `c2VjcmV0LXRva2Vu=`, `a;secretvalue=1`); server span under a remote parent; A40,
      A56, A58 and A30 suites on v0.73.0; `io.Copy` then a late `WriteHeader(500)`;
      parity `http.server_url_query_redacted` in four languages; the opt-in order, a
      listed subset and a second `Setup` included; `Content-Length: 3` with a longer
      `io.Copy` source.
- [ ] SV15 Go tests: one line per switch; `go.memory.used` attributes unchanged.
- [ ] Independent `code-review` and a refuter per code task
      (`steering/harness-engineering.md`).

## Out of scope

| Item | Reason |
|---|---|
| Kafka, RabbitMQ, MongoDB keys | own specs (A61–A63) target v1.45 directly |
| Go server metrics with `server.address` / `server.port` (`WithServerName`), client metrics with `url.scheme` | opt-in in semconv; design SV-D14 item 5 |
| Go `go.memory.gc.cycles`, `go.cpu.time`, GC pause metrics | upstream opt-ins; the user's `OTEL_GO_X_RUNTIME_METRICS_OPTIN` works, the helper adds nothing (SV-D15) |
| Re-recording pool gauges under stable names with the v1.45 attributes | design SV-D5 (Q3) |
| AWS RPC key default (contract design D1 row "AWS RPC keys") | v1.45 `aws-sdk.md` still lists `rpc.system=aws-api` as Required; the row's rule (legacy default, `rpc` / `rpc/dup`) already matches SV-D3 |
| Pinning RPC histogram buckets | design SV-D6 (Q4) |
| HTTP opt-in body attributes (`http.request.body.content`) | not emitted; opt-in in v1.45 |
| Go `go.*`, .NET `dotnet.*` default runtime metrics | no change between v1.43.0 and v1.45.0 (registry diff 2026-12-05); Go's removed deprecated set is SV15 |
| Node.js runtime metrics | the helper emits none (known gap) |
