# Semantic conventions v1.45 migration — design

**Status**: r2 — not yet re-reviewed (2026-12-05). Requirements:
[requirements.md](requirements.md). Tasks: [tasks.md](tasks.md). Origin: A64,
[ADR-018](../decisions/ADR-018-0.3.0-scope-expansion.md) R9, R10, R12, R13.

Upstream facts were read on 2026-12-04 and 2026-12-05 from package registries
and sources (Go module proxy and cache, PyPI wheels, npm tarballs, NuGet, the
contrib repositories on GitHub). Every version and line is re-checked by the
implementing task; a mismatch is a dated correction note here.

> *Corrected 2026-12-05 (r2, review r1; finding ids in tasks.md):*
> 1. SV-D7 ignored go-sql-driver/mysql's `driver.ErrSkip` path (X1, S-H1):
>    with `DisableErrSkip: true` the skipped attempt leaves an empty CLIENT
>    span and, under the r1 layer, a second point. SV-D7 now designs it.
> 2. SV-D3 assumed a rename "through the core gRPC options"; otelgrpc v0.72.0
>    discards the span `Start` returns and re-reads it from the context
>    (`stats_handler.go:145,268,332,381-390`), so only a context-held wrapper
>    can rename (S-B1). Designed in SV-D3.
> 3. SV-D4 claimed the messaging transition plan has no spec basis; it exists
>    (`docs/messaging/messaging-spans.md:48-73`, H1). SV-D3 and SV-D4 now share
>    one deprecated-key rule.
> 4. SV-D8 dropped dbapi's point and recorded at span end; dbapi sets span
>    attributes only on recording spans (`dbapi/__init__.py:888-901`), while
>    its own point already sits in the driver span's context with attributes
>    regardless of sampling (`:830-848,887-910`) (H3). SV-D8 now rewrites
>    dbapi's point through a meter wrapper.
> 5. SV-D11 said Node.js `-redis` / `-aws` lacked wrappers (they wrap via
>    `dbTracerProvider`, `redis-instrumentation.ts:120,124`,
>    `aws-instrumentation.ts:101`), missed metric paths (Go redisotel
>    `InstrumentMetrics`, XSAM `RegisterDBStatsMetrics`, the Python
>    SQLAlchemy pool meter; H5, S-M4), and declared schema 1.45.0 on re-scoped
>    upstream scopes (M12, S-M6).
> 6. The Tempo citation pointed at `servicegraphs.go` lines for the database
>    attribute list; it is `DatabaseNameAttributes` in the processor config
>    (`config.go` ~91), and Tempo `main` is not the deployed version (LOW).
>    "microseconds" of XSAM work was a guess: unmeasured (LOW).
> 7. Added: SV-D13 (other core-emitted keys, M13), the Go v1.48 effects in
>    SV-D1 (H6), the Collector span-metrics dimensions (found in r2), the
>    version-dependent Python pool name (M2, S-H2), the `rpc` parity env
>    (M3), the soak files (M6).

## Semantic-convention changes v1.43.0 → v1.45.0 (reference)

Sources: schema files `https://opentelemetry.io/schemas/1.44.0` and `/1.45.0`
(`rename_attributes`, `rename_metrics`); release notes; registry diff of
`model/` at the two tags.

| Area | v1.43.0 | v1.45.0 | Touches |
|---|---|---|---|
| RPC status | `rpc.response.status_code` (RC) | `rpc.status_code` (stable); `rpc.grpc.status_code` (long deprecated) points to it | gRPC spans and metrics; D16; ADR-014 keys |
| RPC stability | RC | stable (`rpc.method`, `rpc.system.name`, call-duration metrics); gRPC `rpc.system.name` Required (`docs/rpc/grpc.md`) | Python and Node.js gRPC (legacy keys) |
| RPC transition | — | `rpc` = emit stable, stop experimental; `rpc/dup` = both (`docs/rpc/rpc-spans.md:20-43`) | SV-D3 |
| RPC metadata | `rpc.*.metadata.<k>` | `rpc.request.header.<k>`, `rpc.response.header.<k>`, `rpc.response.trailer.<k>` (opt-in) | not emitted |
| gRPC server `server.address` | Conditionally Required | Recommended; opt-in on `rpc.server.call.duration` | upstream only |
| RPC buckets | `[0.005 … 10]` (14) | generic `[0.0001 … 60]` (18); gRPC refinement 41 boundaries `0 … 100` | SV-D6 |
| Messaging system | `messaging.system`: `aws_sqs`, `aws.sns`, … | `messaging.system.name`: `aws.sqs`, `aws.sns`, `azure.*`, `gcp.pubsub`, … | AWS opt-ins; demo (`redis`) |
| Messaging transition | — | `messaging`, `messaging/dup`; existing instrumentations SHOULD NOT change the default before stable (`messaging-spans.md:48-73`) | SV-D4 |
| Pool metric | `db.client.connection.max` (and older `db.client.connections.max`) | `db.client.connection.limit` | Node.js pg, .NET Npgsql; Go redisotel and MySqlConnector (`connections.max`) |
| Pool attributes | `pool.name`, `state` | plus `db.system.name`, `db.namespace`, `server.address`, `server.port` | gap where upstream omits them |
| `system.memory.state` | `used`, `free`, `buffers`, `cached` | `used`, `available`; others deprecated | Python system metrics (SV-D13) |
| DB `server.address` | host name | "the database address specified in the client configuration" | matches the helpers |
| Peer service | `service.peer.name` | deprecated → `server.service.name` / `client.service.name` | not emitted |
| URL redaction defaults | — | `AWSAccessKeyId`, `Signature` restored | helpers redact a superset (`go/urlredact.go:29`) |

Unchanged (requirement tables and metric definitions diffed):
`db.client.operation.duration`; database spans of PostgreSQL, MySQL, SQL
Server, Redis, DynamoDB; HTTP (new opt-in body attributes only); `error.type`;
`aws.*`; `url.*`; `go.*` and `dotnet.*` runtime metrics. v1.44.0 renamed only
k8s/container paging-fault metrics.

## What each language emits today (reference)

Node.js versions are the repo's pinned ones (`~0.300.0` grpc/http, `~0.79.0`
aws-sdk, `~0.77.0` pg, `~0.70.0` mysql2; M11); the r1 research found the
cited behavior identical at the latest releases (0.302.0, 0.81.1, 0.79.1,
0.72.1). A64 bumps no Node.js contrib, so the `@opentelemetry/api` peer range
(`>=1.10.0 <1.11.0`) is untouched (S-H4).

| Item | Go | Python | Node.js | .NET |
|---|---|---|---|---|
| Schema literal | `go/resource.go:26` (must equal the imported package's `SchemaURL`, test at `resource.go:21-25`) | `setup.py:200` | `setup.ts:249` | `ResourceSetup.cs:31`; core 1.20.1 declares 1.44.0, 1.21.0 declares 1.45.0 (`src/OpenTelemetry/SemanticConventionsVersion.cs:8`) |
| semconv package | otel v1.47.0 up to `v1.43.0`; v1.48.0 (2026-12-03) first with `v1.45.0` | 0.66b3 up to `V1_44_0`; 0.67b1 has `V1_45_0` | 1.45.0 exports `ATTR_RPC_STATUS_CODE` (lock 1.44.0); packages use literals | — |
| gRPC status | otelgrpc v0.72.0 `rpc.response.status_code`; contrib main `rpc.status_code` (v0.73 unreleased) | grpc 0.67b1 int `rpc.grpc.status_code`, `rpc.system`, `rpc.service`, `rpc.method` (`_server.py:203-213`) | grpc `~0.300.0` the same (`semconv.cjs:27`) | GrpcNetClient 1.21.0-beta.1, AspNetCore 1.21.0 `rpc.response.status_code`; contrib #6071 (`rpc.status_code`) merged 2026-11-24, unreleased |
| Helper code reading it | comments (`errortype.go:264,301`) | `_grpc_status.py:52,67,76-126`, `_exception_detail.py:75-79,198` | `tracing.ts:498-523` (`GrpcServerStatusProcessor.onEnding`, ERROR only), `exception-detail.ts:59-64,72` | `Tracing/ServerFailures.cs:54,59` |
| AWS messaging | `ext/otelaws/aws.go:72,105,369,374` maps `aws_sns` → `aws.sns` | `_aws_status.py:68-71,92-93,206,256` maps `aws.sqs` → `aws_sqs`; botocore 0.67b1 `aws.sqs`, lower leg may write `aws_sqs`; legacy `messaging.url`, `messaging.destination`, `messaging.destination_kind` (`sqs.py:27-29`, `sns.py:72-74`) | `attributes.ts:144-145,161`; contrib `aws_sqs` | no `messaging.system` (default `V1_28_0`); `http.status_code`, `aws.queue_url` (`docs/site/library/overview.md:102`); AWS 1.21.0 adds `V1_45_0` (no dup mode) |
| Pool metrics | redisotel pre-stable `db.client.connections.*` incl. `.max` (`ext/otelredis/redis.go:31-43`); `InstrumentMetrics` called without a meter provider (`redis.go:145`); XSAM `db.sql.*` via `RegisterDBStatsMetrics` (`sql.go:175`) | `ext/sql.py:60-68` uses contrib's `EngineTracer` with `connections_usage` (contrib < 0.67) or `connection_count` (≥ 0.67b0, contrib BREAKING #5063) | pg `db.client.connection.max` | Npgsql `db.client.connection.max` (`MetricsReporter.cs:74`); MySqlConnector pre-stable family |
| DB duration | XSAM v0.44.0 (semconv v1.40) via `opname.go` | `_sql_metrics.py` (SQLAlchemy listeners) | pg upstream; mysql2 none | helper `DbOperationDuration.cs` (Npgsql, MySqlConnector); SqlClient upstream |
| Collector span-metrics dimensions (k8s01 gateway, snapshot `testing/k8s/soak/runs/k1-20261127b/crs/otel-gateway.json`) | `rpc.service`, `rpc.method`, `rpc.grpc.status_code`, `rpc.response.status_code`, `messaging.system`, `messaging.operation.type`, `messaging.destination.name`, `db.system.name`, `db.operation.name`, `db.response.status_code`, `error.type`, HTTP keys | | | |

## SV-D1 — One schema bump; .NET with core 1.21; Go on otel v1.48.0

**Choice.**

1. The literal moves to `1.45.0` in four languages in one change set (SM2).
2. .NET lands it in the same commit as, or after, the core bump 1.20.1 → 1.21.0
   (R6, owned by A62; whichever lands first carries it). The contrib packages
   move with it (AWS 1.20.3 → 1.21.0, SqlClient 1.20.2 → 1.21.0,
   StackExchangeRedis 1.20.1-beta.1 → 1.21.0-beta.1; they drop net8/net9, the
   helper targets net10.0 only). The C6 test that fires today
   (`IdentityResourceTests.cs:603-618`: helper 1.43.0 vs an app `AddService`
   1.44.0) flips to "no merge-conflict line"; the foreign-schema test stays;
   `ResourceSetup.cs:28-31,61` and `SdkDiagnosticsForwarder.cs:223-226`
   comments updated (S-M1).
3. Go moves `go.opentelemetry.io/otel` and the SDK modules to v1.48.0 for
   `semconv/v1.45.0`; contrib stays v0.72.0. The bump's other effects (H6):
   - `go.opentelemetry.io/otel/log/global` moves to a deprecated compatibility
     module; the helper (`otelhelper.go:14`) switches to
     `otel.SetLoggerProvider` / `otel.GetLoggerProvider`;
   - stdout exporter output representation changes (`console.go:18-22`, the
     stdout log fallback): SM2 diffs the output of the three stdout exporters
     before and after and records a breaking row (B15) for anything a consumer
     parses;
   - `TracerProvider.Shutdown` semantics change: SM2 re-runs the lifecycle and
     shutdown tests and records any behavior difference;
   - minimum version selection forces consumers of the Go helper to otel
     v1.48.0 (CHANGELOG line).

**Justification.** The literal is a tested contract value. ADR-018 lands A61–A65
in one release, so ADR-004 phasing does not apply. On core 1.20.1 a 1.45.0
helper would trigger C6 on every `AddService`; 1.21.0 declares 1.45.0. Go needs
v1.48.0 for the package the helper's tests compare the literal to.

**Trade-offs.** Go takes an SDK bump with behavior changes beyond an import.
.NET apps pinning OpenTelemetry 1.20.x get NU1605 downgrade errors: CHANGELOG
"requires OpenTelemetry ≥ 1.21" and the release skill's .NET SDK-bump
checklist apply (S-M1).

**When it would be wrong.** otel v1.48.0 breaks contrib v0.72.0 or a consumer's
pinned otel; the .NET core 1.21 bump slips behind 0.3.0.

**Reversal action.** Go: stay on v1.47.0, write the 1.45 keys as constants in
`go/semconv145.go` and change the `resource.go:21-25` test to compare against
that literal instead of the package's `SchemaURL`. .NET: if core 1.21 slips,
hold the .NET literal at `1.44.0` (the SDK's) as a recorded difference, never
`1.45.0` on core 1.20.

**Alternatives.** Keep 1.43.0 and migrate keys only: rejected (a resource
claiming 1.43 while carrying 1.45 keys misleads schema-aware backends).

## SV-D2 — Normalize in the helper; do not wait for upstream releases

**Choice.** Where an upstream still emits an older key, the helper writes the
v1.45 key itself, before export, with the mechanism each language already has
(Go wrappers, Python tracer-provider wrappers, Node.js tracer wrappers and
`onEnding` processors, .NET processors). Normalization is idempotent.

**Justification.** On 2026-12-05 no gRPC instrumentation of the four languages
has a released v1.45 version; the helpers already normalize for D16, A25, A30.

**Trade-offs.** Code that becomes dead when upstream catches up (promotion
triggers in tasks.md).

**When it would be wrong.** An upstream releases v1.45 before its SM task starts.

**Reversal action.** Delete that language's normalizer and bump the upstream;
the parity cases stay.

**Alternatives.** Unreleased upstream commits: rejected (libraries cannot pin
`main`). Leave upstream keys: rejected by R10.

## SV-D3 — Deprecated-key rule and `rpc.status_code`

**Choice.** One rule for RPC (here) and messaging (SV-D4):

> A key that **released 0.2.x output** carried stays by default next to its
> v1.45 replacement and is removed by the category token without `/dup`
> (`rpc`, `messaging`); `/dup` keeps both. A key that only 0.3 release
> candidates carried is replaced, in every mode. The v1.45 key is always
> written. Tokens are trimmed with the contract set and ASCII-folded, read once
> per process (contract design D1 rows "Database semconv opt-in", "AWS RPC
> keys").

Applied to gRPC:

| Language | Default | `rpc` | `rpc/dup` |
|---|---|---|---|
| Go, .NET | `rpc.status_code`; no `rpc.response.status_code` (rc-only key) | same | same (plus otelgrpc's own old-generation keys and metrics that `rpc/dup` turns on, untouched) |
| Python, Node.js | `rpc.status_code`, `rpc.system.name=grpc`, plus the 0.2.x keys `rpc.grpc.status_code` (int), `rpc.system`, `rpc.service`, `rpc.method` = method name | `rpc.status_code`, `rpc.system.name`, `rpc.method` = fully-qualified (`pkg.Svc/Method`); 0.2.x keys removed | all keys; `rpc.method` fully qualified (one key cannot hold both values; the current value wins, as the AWS RPC keys row) |

Mechanisms:

- **Go spans (S-B1).** otelgrpc v0.72.0 discards the span `Start` returns
  (`stats_handler.go:145,268`) and at `End` re-reads it with
  `trace.SpanFromContext(ctx)` (`:332`), then calls
  `SetAttributes(semconv.RPCResponseStatusCode(…))` (`:381-390`). The helper's
  stats-handler wrapper (`errortype.go`, which already wraps otelgrpc's
  handler) replaces, in the context `TagRPC` returns, a recording SDK span by
  `statusKeySpan{sdktrace.ReadWriteSpan}`: a struct embedding the SDK span's
  `ReadWriteSpan` interface and overriding only `SetAttributes`, which rewrites
  `rpc.response.status_code` to `rpc.status_code` before delegating. Embedding
  the interface promotes every method, the unexported one included, so
  `span.(sdktrace.ReadOnlySpan)` assertions — `spanErrorType`
  (`errortype.go:32`) and applications' — still succeed; `SpanContext()`,
  `TracerProvider()` and `End()` delegate, so children, `SpanFromContext(ctx).TracerProvider()`
  and processors (which receive the SDK span itself at `End`) are unchanged.
  Non-recording spans are left in place. The `errortype.go:259-268` rationale
  ("no span wrapper enters the RPC context") is rewritten to name this one
  wrapper and why it is safe.
- **Go metrics.** A meter wrapper passed to otelgrpc (`WithMeterProvider`, the
  `ext/otelsql/opname.go` pattern) rewrites the key in the attribute sets of
  `rpc.server.call.duration` / `rpc.client.call.duration` points; the
  old-generation instruments (`rpc.server.duration` with
  `rpc.grpc.status_code`, `stats_handler.go:69-80,214-225`, recorded only under
  `rpc/old` / `rpc/dup`) are passed through (S-M8).
- **.NET.** The existing span processor renames the tag on GrpcNetClient and
  AspNetCore activities (`OnEnd`, before the export processor) and adds
  `rpc.status_code` where only `grpc.status_code` exists; SM6 measures which
  component records .NET RPC duration metrics and with which key, then renames
  where the helper owns the instrument or records the gap (B4).
- **Python (S-M7).** The gRPC span wrapper (`_grpc_status.py:76-126`, today
  wraps `end` only) also filters start attributes and `set_attribute(s)`
  calls: it writes `rpc.status_code` (name from the int via the
  `_grpc_status.py:38-48` table) and `rpc.system.name`, and in `rpc` mode drops
  the 0.2.x keys and rewrites `rpc.method` (precedent:
  `_drop_sql_operation_name`, `_db_status.py:484-504`).
- **Node.js (S-M7).** `GrpcServerStatusProcessor.onEnding` (`tracing.ts:498-523`)
  stops returning early for non-ERROR spans; for every gRPC span it writes
  `rpc.status_code` (`grpcErrorType` names, `tracing.ts:470`) and
  `rpc.system.name`, and in `rpc` mode deletes the 0.2.x keys from the span's
  attribute map (`setAttribute(k, undefined)` does not delete) and rewrites
  `rpc.method`. CLIENT spans too.
- D16 and ADR-014 read `rpc.status_code` first (`ServerFailures.cs:54,59`,
  `_exception_detail.py:75-79`, `exception-detail.ts:59-64`).

**Justification.** `rpc.status_code` and `rpc.system.name` are stable and
Required for gRPC in v1.45; one key and value form serves four languages. The
semconv transition plan (`rpc-spans.md:20-43`) keeps the experimental keys by
default for existing instrumentations; 0.2.x consumers query them. The Go
wrapper is the only point that sees otelgrpc's write: the SDK cannot delete an
attribute in a processor, and an exporter-side rename would hide the key from
D16, ADR-014 and tail sampling.

**Trade-offs.** Python and Node.js gRPC spans carry both generations by
default. A span wrapper now sits in the Go RPC context (guarded by tests).
Queries on Go/.NET `rpc.response.status_code` break.

**When it would be wrong.** A library downstream asserts the concrete SDK span
type (not the `ReadOnlySpan` interface) from the RPC context, or the owner
wants one generation by default.

**Reversal action.** Go: remove the context wrapper and record "Go gRPC spans
carry `rpc.response.status_code` until contrib v0.73" as an owner-ruled gap
(the metric rename stays). Default flip: one line per language to `rpc`.

**Alternatives.** Exporter-wrapper rename: rejected (see above). Wait for
contrib v0.73: rejected by R10 (date unknown).

## SV-D4 — `messaging.system.name` on AWS spans, `messaging.system` by the SV-D3 rule

**Choice.** Go, Python and Node.js always write `messaging.system.name`
(`aws.sqs`, `aws.sns`); `messaging.system` with the v1.43 registry value
(`aws_sqs`, `aws.sns`) stays by default and with `messaging/dup`, and is
removed with `messaging` alone (released 0.2.x output carried it). Inputs accept
either key and either SQS value (botocore's lower leg may write `aws_sqs`). The
A30 maps are rewritten: Go maps otelaws `aws_sns` → `aws.sns` for both keys;
Python writes `aws.sqs` to the new key and `aws_sqs` to the old; Node.js the
same from contrib's `aws_sqs`. Python also maps botocore's legacy
`messaging.url` → `aws.sqs.queue.url`, `messaging.destination` →
`messaging.destination.name` (unless set), and drops
`messaging.destination_kind` (no v1.45 key) (M13). .NET opts the AWS
instrumentation into `SemanticConventionVersion.V1_45_0`, then re-measures
names, kinds and keys against the A30 rulings and normalizes differences in
the processor; it maps `http.status_code` → `http.response.status_code` and
`aws.queue_url` → `aws.sqs.queue.url` where V1_45_0 still writes them; V1_45_0
has no dup mode, so the .NET processor writes `messaging.system` itself by the
same rule (M10).

**Justification.** Semconv says existing instrumentations SHOULD NOT change
the default messaging version before the conventions are stable
(`messaging-spans.md:48-73`). Writing `messaging.system.name` by default
departs from that SHOULD by owner ruling R10; keeping `messaging.system` by
default limits the departure to an addition, as for RPC (SV-D3).

**Trade-offs.** Two keys on every SQS/SNS span by default. .NET AWS spans
change shape.

**When it would be wrong.** The owner wants the old key gone in 0.3.0 (Q2).

**Reversal action.** Make `messaging` (new only) the default, one line per
language; .NET: set the AWS option back to its default.

**Alternatives.** New key only by default (r1): kept as Q2's other option.

## SV-D5 — Pool metrics: rename only the stable-family `.max`

**Choice.** Node.js renames `db.client.connection.max` →
`db.client.connection.limit` in `dbMeterProvider` (`otel-helper/src/db.ts`);
.NET adds `Name = "db.client.connection.limit"` to the Npgsql stream
(`Metrics/DbMetricViews.cs:42-52`) and `OTEL_HELPER_DISABLED_METRICS` matches
both names (`DbMetricViews.cs:60-75`, S-M2; the same in Node.js). Python's
`_attach_engine` feature-detects the `EngineTracer` parameter (`connections_usage`
on contrib < 0.67b0, `connection_count` on ≥ 0.67b0; S-H2, M2) so the engines
it attaches use the installed contrib's own name; both legs tested; B8 is
version-dependent. The pre-stable `db.client.connections.*` family of Go
redisotel and MySqlConnector stays whole, including `db.client.connections.max`,
which the v1.45 schema maps to `db.client.connection.limit` (M1): a conscious
departure. The v1.45 pool attributes are not added.

**Justification.** Renaming one member of a pre-stable family would mix
`db.client.connection.limit` with `db.client.connections.usage`-style names and
old attribute keys (`state`, `pool.name`), which looks stable and is not.
Adding attributes needs re-recording (a .NET view cannot add attributes).

**Trade-offs.** Non-uniform pool metrics, no `db.namespace`.

**When it would be wrong.** An incident where pool saturation of two databases
in one process could not be told apart.

**Reversal action.** Re-record the pool gauges per language (new task), or
rename only `connections.max` through the redisotel meter wrapper (SV-D11) and
a MySqlConnector view.

**Alternatives.** Rename the whole pre-stable family: rejected (attribute keys
stay old).

## SV-D6 — RPC histogram buckets follow upstream advice

**Choice.** No helper view for `rpc.*.call.duration`; Go otelgrpc v0.72.0 keeps
the v1.43 list until v0.73 (its main already uses the 41-boundary gRPC list,
`stats_handler.go:70` on main); .NET keeps its instrumentation's advice; Python
and Node.js record no RPC metrics.

**Justification.** Buckets are advice; a view would fight the refinement
upstream adopts.

**Trade-offs.** Go and .NET boundaries differ, and Go's change at the v0.73 bump.

**When it would be wrong.** A cross-language dashboard needs identical buckets.

**Reversal action.** One view per language with the v1.45 list.

**Alternatives.** Pin v1.43: rejected.

## SV-D7 — Go A43: record at DB span end, in its context; `ErrSkip` handled

**Choice.** All new code is local to `ext/otelsql` (no new core
`internal/exclog` API, so the ext module keeps building against the required
core tag, `ci.yml:89-108`; S-M3).

1. **Method side channel (S-M9).** The helper's `WithAttributesGetter`
   (XSAM calls it at span creation with the `Method`) adds an internal
   attribute `otelhelper.internal.method`; the otelsql span layer reads it from
   the start options and strips it before delegating. Statement spans are those
   with method `sql.conn.exec`, `sql.conn.query`, `sql.stmt.exec`,
   `sql.stmt.query` — no name matching.
2. **Span layer.** An otelsql-local tracer provider wraps
   `exclog.TracerProvider` as the **outermost** layer (XSAM → layer → exclog →
   SDK), so it sees `RecordError` before exclog writes the ADR-014 record. For a
   statement span it notes the start time and, in `End`, records
   `db.client.operation.duration` on a helper-owned histogram (scope
   `StaffOps.OtelHelper.Sql`, schema 1.45.0, buckets `0.001 … 10`) with the
   context `Start` returned (the DB CLIENT span active) and today's attribute
   set (`opname.go`: no `db.operation.name`; `error.type` = code or `_OTHER`;
   `db.response.status_code`). The code comes from `RecordError` (XSAM calls it
   for every span; its attribute getter runs only for recording spans,
   `utils.go:42`). The `opname.go` meter wrapper drops all XSAM statement points.
3. **`driver.ErrSkip` (X1, S-H1).** go-sql-driver/mysql v1.11.0 returns
   `driver.ErrSkip` from `ExecContext`/`QueryContext` when there are arguments
   and `interpolateParams` is false (`connection.go:448-450,507-509`); database/sql
   then retries through prepare + statement. Today `DisableErrSkip: true`
   (`sql.go:161`) hides the error from `RecordError` (`utils.go:53-55`), so the
   skipped attempt leaves an empty CLIENT span, and the r1 layer would have
   recorded a second point. r2:
   - a. **Predict and skip the span for MySQL.** The helper sets XSAM's
     `SpanFilter` (`config.go:51,160`): for driver name `mysql`, when the DSN's
     query string (parsed with `net/url.ParseQuery` after `?`, no driver
     dependency) has no `interpolateParams=true`, it returns false for
     `sql.conn.exec` / `sql.conn.query` with `len(args) > 0`. No span, no layer
     point; XSAM's own point for that call is dropped by the `errSkipMarker`
     rule (`sql.go:251`, `opname.go:79-81`). The fallback creates one
     `sql.stmt.exec` / `sql.stmt.query` span and one point.
   - b. **Generic safety net.** `DisableErrSkip` becomes **false**, so XSAM
     calls `RecordError(ErrSkip)` then `SetStatus(Error, "")` (`utils.go:57-58`)
     for any other driver that returns it. The layer swallows a `RecordError`
     whose error `errors.Is(err, driver.ErrSkip)`, marks the span skipped,
     swallows the next `SetStatus(Error, …)`, and records no point at `End`.
     Such a span is still exported (no status, no exception); for drivers other
     than MySQL this is a recorded residual (SV-D12 Go row, Q10).
   - c. `OmitConnPrepare: true`, so the fallback's internal prepare adds no
     CLIENT span (SV-D12). Explicit `db.Prepare` calls then have no span either
     (recorded).
4. **Guards.** Tests: capturing meter provider asserting the recording
   context's span id equals the DB span id for sampled and unsampled parents; an
   SDK test with `trace_based` (sampled → exemplar on the DB span; unsampled →
   none, M7); a fake driver returning `ErrSkip` (no point, no record, span
   unmarked); real MySQL (`testing/docker-compose.yml` `sql-mysql`, driver
   test-only) with a parameterized statement and no `interpolateParams` (one
   CLIENT span, one point); a guard that fails if XSAM changes the order
   (span `End` before its deferred `recordMetric`, `conn.go:105-114`) or stops
   calling `RecordError` for unrecorded spans.

**Justification.** XSAM v0.44.0 records with the caller's context captured
before the span exists (`conn.go:105`, `utils.go:75`) and ends the span first,
so the SDK takes the exemplar from the parent (`sdk/metric/exemplar/storage.go:32`).
XSAM PR 670 is open and unreviewed (last update 2026-11-18); R13 puts the fix in
the helper. The wrapper sees every statement span, sampled or not. The
`SpanFilter` decision uses only facts the helper has at `Open` (driver name,
DSN) and the call (method, argument count), matching the driver's own
condition.

**Trade-offs.** The point's value is the span's duration (the XSAM attribute
work inside it is unmeasured) rather than XSAM's own measurement (Q5). The
MySQL prediction duplicates a driver condition; a driver change could make it
wrong (guarded by the real-MySQL test). The residual skip span for other drivers.

**When it would be wrong.** XSAM adds its own `SpanFilter` needs, stops creating
statement spans, or releases PR 670.

**Reversal action.** Remove the layer, the filter and the drop rule, set
`DisableErrSkip` back to true, bump XSAM to the PR 670 release; tests stay.

**Alternatives.** A driver wrapper below XSAM (every optional `database/sql`
interface mirrored; large). A span processor `OnEnd` (sampled spans only).
Waiting for PR 670: rejected by R13.

## SV-D8 — Python `[sql]` adds the DB-API driver instrumentations

**Choice.**

1. **Packages.** `[sql]` adds `opentelemetry-instrumentation-dbapi`, `-pymysql`,
   `-mysqlclient`, `-psycopg`, `-psycopg2` with the lockstep bounds of
   `-sqlalchemy` (design D9.a). They do not install drivers.
2. **Wiring.** For each importable driver, the helper calls
   `opentelemetry.instrumentation.dbapi.wrap_connect(…)` itself with the driver
   instrumentor's connection-attribute map, version, `tracer_provider` = the
   helper's wrapper (`_db_status.py:742-750`) and `meter_provider` = a helper
   meter wrapper (PyMySQLInstrumentor does not forward `meter_provider`,
   `pymysql/__init__.py:198-213`; `wrap_connect` accepts it, `dbapi/__init__.py:319-332`)
   (H3). If the driver's `connect` is already instrumented
   (`is_instrumented_by_opentelemetry`), the helper skips it and warns once via
   `logging.getLogger("staffops_otel_helper.ext.sql")` with the `[OtelHelper]`
   prefix (S-H5, S-M11).
3. **Duration.** dbapi's own `db.client.operation.duration` is recorded in the
   driver span's context with attributes regardless of sampling
   (`dbapi/__init__.py:830-848,887-910`). The meter wrapper re-scopes it to
   `StaffOps.OtelHelper.Sql`, drops `db.operation.name`, and replaces
   `error.type` (exception `__qualname__`, `:874-890`) by the driver code read
   from the current helper span wrapper (stored at `record_exception`, which the
   wrapper already intercepts, `_db_status.py:616-624`), else `_OTHER`. The
   wrapper returns a no-op instrument for `db.client.response.returned_rows`
   (Q7). No view keyed on scope names is needed (S-H3). On the 0.63b0 leg dbapi
   records only under `_report_new` (`:493-507`), which the helper's
   `database/dup` default satisfies; both legs tested.
4. **Double spans (M9).** Suppress the driver span when SQLAlchemy owns the
   call: (a) a context variable set in SQLAlchemy `before_cursor_execute` and
   cleared in `after_cursor_execute` / `handle_error`, and around the pool's
   pre-ping (a `checkout` handler that wraps `do_ping`); (b) a connection mark —
   SQLAlchemy's pool `connect` event receives the dbapi connection proxy and the
   helper records it in a `WeakSet`; the helper's `db_api_integration_factory`
   checks the mark. SM8 spikes both and keeps (b) if contextvars do not cross
   the asyncio engine's greenlet boundary. A suppressed driver call gets the
   shared non-recording span keeping the parent context (one module with
   scope-filter SF-D6.b, X2) and records no point.
5. **`server.address`.** The configured host (PyMySQL `conn.host`, mysqlclient
   `host`, psycopg `info.host`); a PostgreSQL Unix socket uses the helper's
   `<dir>/.s.PGSQL.<port>` form (`_sql_metrics.py:130-134`).
6. **Pins and test infra (S-H6).** SDK and contrib caps rise to include 0.67b1
   (SDK 1.46.x), lower leg kept, `ci/latest.txt` and `ci/lower.txt` updated.
   `python-tests` gains `depends_on` `sql-mysql` / `sql-postgres`
   (`testing/docker-compose.yml:105-135`); the test image installs `gcc`,
   `pkg-config`, `default-libmysqlclient-dev` for mysqlclient; psycopg2 tests
   use `psycopg2-binary`, psycopg uses `psycopg[binary]`. Drivers are test-only:
   mysqlclient is GPL-2.0, psycopg/psycopg2 LGPL — owner approval (Q11,
   `steering/licensing-clean-room.md`).

**Justification.** R12 names the official contrib DB-API instrumentations. The
span rules are tracer-provider based, so only the metric and the double-span
rule are new. Rewriting dbapi's point keeps its correct context and its
attributes on unsampled spans; recording at span end (r1) would lose them.

**Trade-offs.** The helper calls `wrap_connect` instead of the driver
instrumentors' `instrument()` (their `instrumentation_dependencies` and
connection maps are reused); five more contrib packages; private seams
(`_report_new`, the integration factory) under test. MariaDB servers report
`db.system.name=mysql`.

**When it would be wrong.** contrib changes `wrap_connect`'s signature, or an app
wants the driver span under SQLAlchemy too.

**Reversal action.** Drop the driver wiring (release note); the SQLAlchemy path
is unchanged.

**Alternatives.** Driver instrumentors' `instrument()` with a scope view: loses
`meter_provider` and needs a scope-keyed drop (S-H3). Helper-written driver
wrappers: rejected by R12.

## SV-D9 — MySQL validation: a probe Job per language, not a demo leg

**Choice.** `testing/k8s/mysql/` gets a MySQL Deployment (`mysql:8.4.11`, as
`testing/docker-compose.yml:206`, pinned by digest, `emptyDir`, file-mounted
Secrets) in `dev-otel-libs` and one probe image per language as Jobs (the
`smoke-jobs.sh` pattern). Each probe: `CREATE TABLE`, parameterized `INSERT` and
`SELECT` (success; Go without `interpolateParams`, the `ErrSkip` path), a
duplicate-key `INSERT` (1062), a syntax error (1064). Drivers: Go
`go-sql-driver/mysql` via `ext/otelsql`; Python raw PyMySQL, mysqlclient, and
SQLAlchemy over PyMySQL with `pool_pre_ping=True`; Node.js `mysql2`; .NET
MySqlConnector 2.6.x and 3.0.x. `verify.py mysql --run <id>` with
`testing/k8s/mysql/expected.json` (DE-D11 format):

| Check | Assertion |
|---|---|
| span | CLIENT span, `db.system.name=mysql`, `db.namespace`, configured `server.address`/`server.port`, query-summary name, scope `StaffOps.OtelHelper.Sql` (.NET: per Q9) |
| per_call | one DB CLIENT span per statement (Go: no skipped-attempt span; Python: no driver span under SQLAlchemy, none for pre-ping) |
| failure | ERROR, empty description, `error.type` and `db.response.status_code` `1062` / `1064`, type-only exception event |
| record | one correlated Loki ERROR record per failure (ADR-014) |
| histogram | `db_client_operation_duration_seconds{db_system_name="mysql"}`, no `db_operation_name`, one point per statement |
| exemplar | resolved exemplar spans are DB CLIENT spans (Node.js `n/a:upstream-no-sdk-exemplars`) |
| edge | Tempo service-graph database edge for the probe service |

An observability reviewer scores each language and check.

**Justification.** The demo's single PostgreSQL is the soak baseline A66 judges;
a probe gives R12 evidence without changing it (as MongoDB MT7).

**Trade-offs.** No sustained-load evidence for MySQL.

**When it would be wrong.** The lab needs MySQL soak evidence before 0.3.0.

**Reversal action.** Add a MySQL backend variant to the demo and soak cells.

**Alternatives.** Compose only: rejected by R12 (k8s01).

## SV-D10 — Node.js records the mysql2 duration itself

**Choice.** `@staffops/otel-helper-sql` records `db.client.operation.duration`
when a mysql2 query span ends, in its context, in the wrapper naming mysql2
spans (`providers.ts:45`), with the pg rules (SV8). mysql2 pool metrics stay a
documented gap.

**Justification.** instrumentation-mysql2 records no metrics
(`nodejs/packages/otel-helper-sql/README.md:41-42`).

**Trade-offs.** A helper-owned instrument until upstream adds one.

**When it would be wrong.** instrumentation-mysql2 adds the histogram.

**Reversal action.** Remove the instrument at that bump; keep the test.

**Alternatives.** Span metrics only: rejected (sampling bias).

## Scope names of the opt-ins today (reference)

| Package | Go | Python | Node.js | .NET |
|---|---|---|---|---|
| SQL spans | XSAM's name via `exclog.TracerProvider` (`ext/otelsql/sql.go:154`) | `opentelemetry.instrumentation.sqlalchemy` (contrib; also for engines the helper attaches, `ext/sql.py:60-62`) | `@opentelemetry/instrumentation-pg`, `-mysql2` via `dbTracerProvider` | `Npgsql`, `MySqlConnector` (`OtelSqlExtensions.cs:16,19`); SqlClient contrib |
| SQL metrics | XSAM's meter via `noOperationNameMeterProvider` (`opname.go:51`); `db.sql.*` via `RegisterDBStatsMetrics` (global, `sql.go:175`) | helper `staffops_otel_helper.ext.sql` (`_sql_metrics.py:60`); pool meter under the contrib name (`ext/sql.py:62`) | pg meter via `dbMeterProvider` (`db.ts:484`) | helper `StaffOps.OtelHelper.Sql` (`DbOperationDuration.cs:67`); driver meters `Npgsql`, `MySqlConnector`; SqlClient contrib |
| Redis | redisotel tracer via `sanitizingProvider` (`redis.go:162`); metrics via `InstrumentMetrics` without a provider (`redis.go:145`, global) | contrib redis via the wrapper (`_db_status.py:770`) | contrib via `dbTracerProvider` (`redis-instrumentation.ts:120,124`) | StackExchange.Redis contrib |
| AWS | otelaws via `errorSanitizingProvider` (`aws.go:278`) | botocore via `_AwsTracerProvider` (`_aws_status.py:299`) | contrib via `dbTracerProvider` (`aws-instrumentation.ts:101`) | AWS contrib |

## SV-D11 — Re-scope through the providers the helper passes

**Choice.**

- Every tracer and meter provider the opt-ins pass upstream replaces the
  requested scope name by `StaffOps.OtelHelper.<Package>` and the version by the
  helper package version, and **keeps the requested schema URL** (XSAM declares
  v1.40, otelgrpc v1.43, contrib per opt-in mode; M12, S-M6). Helper-owned
  instruments (SV-D7 histogram, Python `_sql_metrics`, SV-D10, .NET
  `DbOperationDuration`) declare 1.45.0.
- Metric paths (H5, S-M4), one rule — every helper-controlled path is
  re-scoped: Go redisotel `InstrumentMetrics(…, redisotel.WithMeterProvider(wrapper))`;
  XSAM `RegisterDBStatsMetrics(…, otelsql.WithMeterProvider(wrapper))`; Python
  SQLAlchemy pool meter through `meter_provider=` (`sqlalchemy/__init__.py:229-237`)
  and the helper's own `get_meter`; Node.js `db.ts` (`-sql`, `-redis`, `-aws`
  already route through it).
- Go wrappers live in each ext module (`sql.go`, `redis.go`, `aws.go`), not in
  core (S-M3).
- Version source (S-M5): Go a `version` const per ext module checked by the
  release skill; Python `importlib.metadata.version("staffops-otel-helper")`;
  Node.js each package's `VERSION`; .NET the assembly version; one test each.
- Not renameable, documented (Q9): .NET driver and contrib `ActivitySource` /
  `Meter` names; Python dbapi meters of drivers an application instrumented
  itself.
- Rules keyed on scope names see the emitted name: Python `metrics.py:509`
  views, span-name processors; A65 `disabled_tracers` patterns (scope-filter
  r2: protection of `StaffOps.OtelHelper.*` waits on SM14, SF-D10/SF-D11; a
  pattern on an upstream name no longer matches a re-scoped path; H4). Python
  order: re-scope outside, then the filter (scope-filter SF-D6.b, X3).

**Justification.** Owner ruling (2026-12-04, R9); the wrappers exist, so each
package changes at one point. No repo consumer keys on upstream scope names
(grep of `testing/k8s/*.py`, `testing/k8s/demo/*.py`, `dashboards/demo/*.json`,
2026-12-04). Keeping the upstream schema URL avoids declaring v1.45 on a scope
whose keys XSAM writes from v1.40.

**Trade-offs.** The upstream scope name and version vanish from the data
(CHANGELOG maps helper versions to upstream versions). .NET differs.

**When it would be wrong.** A consumer's Collector or backend rule filters on
upstream scope names.

**Reversal action.** Pass the requested name through again (one line per
wrapper).

**Alternatives.** Keep upstream names (R9 allows it where upstream creates the
span): rejected by the owner ruling for helper-controlled paths.

## SV-D12 — One DB span per API call: measure, then fix or rule

**Choice.** SM15 measures, per language and package, DB CLIENT spans per API
call (success, failure, forced retry where the client retries), applies the
planned action, records evidence here, and the owner rules what remains.

| Package | Finding | Evidence | Planned action |
|---|---|---|---|
| Go `ext/otelsql` | **Gap.** Spans at the driver-connection level, below `database/sql`'s `ErrBadConn` retry (a retry gives a second span); XSAM defaults emit `sql.rows`, `sql.conn.reset_session`, `sql.conn.prepare`, `sql.connector.connect`; the MySQL `ErrSkip` attempt span (SV-D7) | `sql.go:161`; A43 row (run `20261116t1812`: `sql.conn.query`, `sql.rows`, `reset_session`); `go-sql-driver/mysql` `connection.go:448-450,507-509` | `SpanOptions{OmitRows, OmitConnResetSession, OmitConnPrepare, OmitConnectorConnect: true}`; the SV-D7 `SpanFilter`; per-attempt spans and other drivers' skip spans stay gaps unless a `*sql.DB` wrapper is added (Q10) |
| Python SQLAlchemy | one span per cursor execute expected; contrib may create connect spans | unmeasured | measure; suppress connect spans carrying `db.system.name` |
| Python DB-API | one span per `execute`; under SQLAlchemy and for pre-ping suppressed (SV-D8 item 4) | unmeasured | measure in SM8 |
| Python redis | contrib wraps `execute_command`, redis-py retries inside it | unmeasured | measure with a forced connection error |
| Node.js pg | one span per query; `pg.connect` / `pg-pool.connect` spans | unmeasured | measure; suppress or document |
| Node.js mysql2, redis, ioredis | one span per query/command | unmeasured | measure (ioredis per-command retries) |
| .NET Npgsql, SqlClient, MySqlConnector | one activity per command; possible connection-open activities; SqlClient configurable retry may give per-attempt activities. The helper's own propagation-only activities in `DbOperationDuration.cs:139-143` are not exported and do not count | unmeasured | measure; drop extra activities in the sanitizing processor where the helper sees them |
| Go redisotel | one span per command if its hook wraps go-redis's retry loop; dial spans | unmeasured | measure with `MaxRetries` > 0 |
| .NET StackExchange.Redis | one activity per command | unmeasured | measure |

**Justification.** Owner ruling; extra CLIENT spans with `db.system.name`
inflate service-graph database edges and span metrics.

**Trade-offs.** Hidden row-fetch and connect time.

**When it would be wrong.** A consumer diagnoses pool problems from connect spans.

**Reversal action.** Re-enable the upstream option per language.

**Alternatives.** Accept upstream granularity: rejected by the owner ruling.

## SV-D13 — Other core-emitted keys (R10)

**Choice.** SM16 inventories, per language, every semconv key and metric the
core (not the opt-ins) emits, with its v1.45 status. Known items:

- Python `SystemMetricsInstrumentor` (enabled by `instrumentation.py:64`; its
  default config, 0.66b3 `_DEFAULT_CONFIG` `:116-148`): `system.network.connections`
  (renamed `system.network.connection.count`, v1.35), `process.open_file_descriptor.count`
  (renamed `process.unix.file_descriptor.count`, v1.39), and
  `system.memory.state` values `free`/`buffers`/`cached` (deprecated in v1.45;
  `available` new). Name renames: views in the helper (name-only, safe).
  Deprecated state values: a view cannot compute `available`; the helper keeps
  upstream's values and records the gap unless the owner prefers dropping the
  memory metrics' deprecated states (Q12). `process.runtime.cpython.*` names
  are inventoried against v1.45 `cpython.*` the same way.
- Go and .NET runtime metrics: unchanged between v1.43 and v1.45 (registry
  diff); inventoried for completeness.
- gRPC and HTTP: SV-D3; HTTP unchanged.

**Justification.** R10 says "any core-emitted semconv keys"; the owner wants the
migration complete (coordinator, 2026-12-05).

**Trade-offs.** Renames change Python dashboards on system metrics (B17).

**When it would be wrong.** A consumer's dashboards depend on the old Python
system-metric names and 0.3.0 cannot change them.

**Reversal action.** Remove the views (one line each).

**Alternatives.** Out-of-scope rows: rejected (owner intent).

## Collector span-metrics dimensions (reference)

The k8s01 gateway's span-metrics dimensions (snapshot above) include
`rpc.grpc.status_code`, `rpc.response.status_code`, `rpc.service`,
`messaging.system`. After A64, Go/.NET status lives in `rpc.status_code`, so
`traces_span_metrics_*` lose the status dimension for them unless the Collector
adds `rpc.status_code` and `messaging.system.name`. This is a platform
prerequisite (CHANGELOG "Collector / platform prerequisites", new item) and an
input to A66: the soak Collector copy needs the same dimensions. No demo
dashboard keys on those labels today (grep 2026-12-04).

## Breaking changes and migration inputs (reference)

| # | Change | Languages | Old query | New query |
|---|---|---|---|---|
| B1 | Resource schema URL `1.43.0` → `1.45.0` | all | `schema_url` filters | `…/schemas/1.45.0` |
| B2 | `rpc.response.status_code` → `rpc.status_code` | Go, .NET | `{span.rpc.response.status_code="NOT_FOUND"}` | `{span.rpc.status_code="NOT_FOUND"}` |
| B3 | gRPC spans gain `rpc.status_code`, `rpc.system.name`; `rpc` mode removes the legacy keys and makes `rpc.method` fully qualified | Python, Node.js | `{span.rpc.grpc.status_code=5}` | `{span.rpc.status_code="NOT_FOUND"}` (all four) |
| B4 | RPC metric label `rpc_response_status_code` → `rpc_status_code` (old-generation metrics under `rpc/old`/`rpc/dup` unchanged) | Go, .NET (per SM6) | `…{rpc_response_status_code=…}` | `…{rpc_status_code=…}` |
| B5 | AWS spans gain `messaging.system.name` (`aws.sqs`, `aws.sns`); `messaging.system` by the SV-D3 rule | Go, Python, Node.js, .NET | `{span.messaging.system="aws_sqs"}` | `{span.messaging.system.name="aws.sqs"}` |
| B6 | .NET AWS on `V1_45_0` (kinds, keys per SM6); `http.status_code`, `aws.queue_url` mapped | .NET | per SM6 | per SM6 |
| B7 | Pool `db.client.connection.max` → `.limit` | Node.js, .NET | `db_client_connection_max` | `db_client_connection_limit` |
| B8 | Python helper-attached pool metric follows the installed contrib (`connections.usage` < 0.67b0, `connection.count` ≥ 0.67b0) | Python | version-dependent | version-dependent |
| B9 | Go SQL exemplars name the DB CLIENT span; value = span duration | Go | — | exemplar opens the query |
| B10 | Python raw driver statements produce CLIENT spans and points; drivers the app instrumented itself are left alone (warned) | Python | — | `db_system_name="mysql"` series |
| B11 | Node.js mysql2 duration histogram | Node.js | — | new series |
| B12 | Demo apps write `messaging.system.name` | demo | `span.messaging.system` | `span.messaging.system.name` |
| B13 | Opt-in scope names `StaffOps.OtelHelper.Sql` / `.Redis` / `.AWS`; Python helper meter renamed | Go, Python, Node.js; .NET per Q9 | `otel_scope_name="github.com/XSAM/otelsql"` etc. | `otel_scope_name="StaffOps.OtelHelper.Sql"` |
| B14 | Fewer DB CLIENT spans per call (row, connect, prepare, reset, skip, pre-ping) | per SM15 | span counts per `db.system.name` drop | one per call |
| B15 | Go stdout exporter output representation (otel v1.48.0) | Go | per SM2 diff | per SM2 diff |
| B16 | Go MySQL: no span for the skipped `ErrSkip` attempt; no prepare span | Go | `sql.conn.exec` + `sql.conn.prepare` + `sql.stmt.exec` | `sql.stmt.exec` only |
| B17 | Python system metrics renamed (`system.network.connection.count`, `process.unix.file_descriptor.count`, …) | Python | old names | v1.45 names |
| B18 | .NET requires OpenTelemetry ≥ 1.21 (NU1605 for apps pinning 1.20.x); Go consumers move to otel v1.48.0 | .NET, Go | — | — |

Not breaking, migration line: Go otelgrpc still honors `rpc/old` / `rpc/dup` on
v0.72.0; contrib v0.73 removes them and changes the buckets.

## Parity cases (reference)

Database, Redis and AWS have no fixture kind (`parity/README.md` "Rules the
fixture cannot express", updated to name `messaging.system.name`); SV3–SV8 stay
unit and opt-in tests.

| Case | Kind | Change |
|---|---|---|
| `resource.schema_url_1_45` | `http_server` | new expect key `resource_schema_url`; `https://opentelemetry.io/schemas/1.45.0`; SV1 |
| `grpc.server_rpc_status_code_name` | `grpc_server` | `/parity.v1.Echo/NotFound`; new expect keys `server_span_attrs` / `client_span_attrs` (key → value or `{absent: true}`); `rpc.status_code=NOT_FOUND`, `rpc.system.name=grpc`, `rpc.response.status_code` absent; SV2 |
| `grpc.ok_rpc_status_code_name` | `grpc_server` | `/parity.v1.Echo/Ping`; `rpc.status_code=OK`, both spans; SV2 |
| `grpc.rpc_mode_drops_legacy_keys` | `grpc_server` | env `OTEL_SEMCONV_STABILITY_OPT_IN=http,rpc` (with `http`, so Python keeps stable HTTP and writes no old-HTTP warning, `_semconv.py:56-66,96-108`; M3); `rpc.grpc.status_code`, `rpc.system`, `rpc.service` absent; `rpc.method=parity.v1.Echo/Ping` |
| `grpc.rpc_dup_keeps_status_code` | `grpc_server` | env `http,rpc/dup`; `rpc.status_code` present, `rpc.response.status_code` absent, `rpc.method` fully qualified (legacy-key presence differs by language and is unit-tested) |
| `grpc.server_span_name_semconv`, D16 HTTP `error.type` cases | — | notes cite v1.45.0 |
| scope-filter cross-spec case | owned by scope-filter (SFT, after SM14) | a pattern on an upstream SQL scope name no longer disables the re-scoped SQL spans (H4) |

New expect keys land in the README schema and the four validators and runners
(Go, Python, Node.js `harness.cjs`, .NET `ParityHarness.cs`) in SM1.

## Demo, verify, soak and dashboards (reference)

- Apps write `messaging.system.name` (and `messaging.system` by default):
  `go/demo/worker/worker.go:249`, `go/demo/api/handler.go:207`,
  `python/demo/worker/worker.py:87`, `python/demo/api/api.py:122`,
  `nodejs/demo/lib/messaging.js`, `dotnet/demo/Worker/Consumer.cs:42`,
  `dotnet/demo/Api/OrderEndpoint.cs:144`. Demo unit tests:
  `nodejs/demo/test/messaging.test.js:47,78`, `python/demo/tests/test_api.py:150`,
  `python/demo/tests/test_worker.py:121`, `go/demo/api/handler_test.go:142`.
- `testing/k8s/verify.py:1521`: the producer pick requires
  `messaging.system.name == "redis"`. The messaging edge (`verify.py:1595`,
  `connection_type` `messaging_system`) comes from the PRODUCER/CONSUMER span
  kind in Tempo's service-graph processor, and the database edge from its
  `DatabaseNameAttributes` config (`config.go` ~91, `db.system` and
  `db.system.name`) — read on Tempo `main` 2026-12-04; the deployed version is
  unverified, so SM10's demo run (cells `e.edges`, `e.edge.db`) is the check.
- Fixtures `testing/k8s/demo/fixtures/tempo-*.json` regenerated with
  `record_parity_fixture.py`.
- `testing/k8s/demo/expected.json`: `go.b.db_client` `xfail:A43` → `pass` after
  SM7 (A43 closed in the same change); comment rewritten.
- Soak (M6): `testing/k8s/soak/sr10-gaps.json` (keys on
  `rpc_response_status_code` / `rpc_grpc_status_code`, lines ~520-537,
  ~1240-1437) and `testing/k8s/soakextras.py` (~1191, ~1440) updated in SM10;
  the A66 handoff names them and the Collector dimensions above.
- Dashboards `dashboards/demo/*.json`: no query uses a renamed key or metric
  (grep 2026-12-04). MySQL probe services are outside the `demo-…` regex. A50
  re-checks text panels.
