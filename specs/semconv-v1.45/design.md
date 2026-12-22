# Semantic conventions v1.45 migration — design

**Status**: r7.1 — r4.2 was reviewed and the owner questions answered 2026-12-07; r5 corrects it with what the Go part (SM2, SM3, SM17) measured, r6 with the .NET part, r7 with the Python part, r7.1 with its review, r8 with the Node.js part, r8.1 with its review. Requirements:
[requirements.md](requirements.md). Tasks: [tasks.md](tasks.md). Origin: A64,
[ADR-018](../decisions/ADR-018-0.3.0-scope-expansion.md) R9, R10, R12, R13.

Upstream facts were read on 2026-12-04 and 2026-12-05 from package registries
and sources (Go module proxy and cache, PyPI wheels, npm tarballs, NuGet, the
contrib repositories on GitHub), and for r3 on 2026-12-07 from the sources of
`opentelemetry-go` v1.48.0 and `opentelemetry-go-contrib` v1.47.0 / v1.48.0 (the
repository tags of contrib v0.72.0 / v0.73.0), XSAM otelsql v0.44.0,
go-sql-driver/mysql v1.11.0 and Python contrib 0.63b0 / 0.67b1. Nothing was
built or run against v0.73.0: r3 is a source reading. Every version and line is
re-checked by the implementing task; a mismatch is a dated correction note here.

> *Amended 2026-12-10 (SM10 follow-ups; the observability review of the SM10 demo run and the
> owner's rulings of that day):* Go `ext/otelsql` records `server.address` / `server.port` on DB
> spans and `db.client.operation.duration` (B84); the Python helper splits a SERVER span's
> `host:port` `server.address` (B85); Node.js pg failure records carry `exception.stacktrace`
> (B86). "Demo, verify, soak" corrects where the service-graph edges come from (the gateway
> Collector's `service_graph` connector, not Tempo). New breaking rows B84–B86.

> *Amended 2026-12-09 (r14, SM15):* SV-D12 gains the measurement of every package (success,
> failure, forced retry where the client retries) and the actions applied: Python SQLAlchemy
> `connect`, Node.js `pg.connect` / `pg-pool.connect` and .NET Npgsql `CONNECT` / MySqlConnector
> `Open` are exported only when they fail; the Go `ext/otelsql` actions of SM7 are verified. The
> gaps the measurement found go to the owner (Q15–Q19, tasks). New breaking rows B78–B80.
> *(r14.1, same day: owner rulings Q15–Q19 and the independent review M1, M2, L1–L6.)* Go
> redisotel and Node.js ioredis connection spans are exported only with a failed command; a mysql2
> pool query that gets no connection has a helper span; SqlClient stays unmeasured; the pg
> duplicate rule is accepted. New breaking rows B81–B83.

> *Amended 2026-12-09 (r13, SM14):* SV-D11 gains the implementation it left open: where each
> language re-scopes, the version source (.NET: the informational version), the schema URL of each
> meter (the Python system-metrics meter now declares 1.45.0), the scope-keyed rules that follow the
> new names, the .NET table of Q9, the full scope-name table SM13 documents, and the scope-filter
> hand-off. New breaking rows B72–B77.

> *Amended 2026-12-09 (r12, SM16; owner rulings of 2026-12-09; contrib system-metrics, httpx and
> requests 0.63b0 and 0.67b1, psutil 7.2.2, semconv v1.45.0 model files):* SV-D13's Python paragraph
> is replaced. Its views could not change a unit and left the attribute keys at their pre-v1.45
> names; the helper now creates the system metrics through a meter-provider wrapper, with v1.45
> names, units, keys and values, stops `process.runtime.*`, and writes `network.peer.*` on httpx and
> requests client spans only for IP literals. The .NET thread-pool metrics changed type with
> DiagnosticSource 11 (measured). New breaking rows B66–B71; B17 points to them.
> *(r12.1, same day, independent review; the coordinator's decisions):* psutil's `NONE` writes no
> connection state, `cpython.gc.*` lose `generation`, `system.paging.usage` is an UpDownCounter, an
> unwrappable callback is warned, and the `gc_count` replacement is the closest, not the same measure.

> *Corrected 2026-12-08 (r8.1, independent review of the Node.js change; owner answer on B49):*
> 1. B51 was avoidable and is removed. It also hit the unsampled spans of the official SDK under a second
>    copy of `@opentelemetry/api`. Any non-recording span the helper did not create is now used through
>    an object of the call, so the record is written and the original is never changed (H1).
> 2. SV-D3 read any text in `rpc.status_code`: an application's `Internal` or `13` cleared its own ERROR.
>    Only a canonical name or a code above 16 counts, then the integer; without either the ERROR stays (M1).
> 3. The status was read from attributes the application can write too. For unary and client-streaming
>    handlers it is now the error the handler gave its callback; on a stream the last write of the
>    instrumentation decides (M2, L2). A call that answered OK writes no record (L1).
> 4. **Owner, 2026-12-08 (B49):** `messaging.destination` and `messaging.destination_kind` go in every mode
>    in Node.js too; `messaging.system` stays by the SV-D3 rule.

> *Corrected 2026-12-08 (r8, measured while implementing the Node.js part of SM2 and SM5; real
> `@grpc/grpc-js` 1.14.7 calls and the same suite on SDK 3.0.0 / 0.300.0 and 3.1.2 / 0.302.0):*
> 1. SV-D3 put the Node.js rule in `GrpcServerStatusProcessor.onEnding`, deleting keys from the span's
>    attribute map. That rule knows a gRPC span by `rpc.system=grpc`, so the `rpc` mode would have
>    stripped an application's own RPC spans. The keys are rewritten in the tracer wrapper of the
>    helper's instrumentation instead (`grpc-call.ts`), which also covers a foreign TracerProvider; the
>    processor keeps the status rule and reads `rpc.status_code` first.
> 2. SV-D3 derived the name from the integer. instrumentation-grpc writes none for a callback error
>    without a code and copies any value (`ENOENT`): on a server both are `UNKNOWN`, as grpc-js sends.
> 3. SV3 and SV-D4 named the older AWS keys of Python and .NET only. instrumentation-aws-sdk writes
>    `messaging.destination` and `messaging.destination_kind` on SNS, and the queue URL only as
>    `url.full` (B49).
> 4. "Identical at the latest releases" holds for grpc, aws-sdk and mysql2, not for pg 0.79.1
>    (`error.type` on the duration of a failed promise query) and express 0.74.1 (another span name).
>    The versions do not move here.
> 5. B31 does not apply to Node.js ("Node.js effects", SV-D1).
> 6. instrumentation-grpc drops the trailers of unary and client-streaming handlers (B50).

> *Corrected 2026-12-07 (r7.1, independent review of the Python change):*
> 1. SV-D3's Python rule took an explicit 0 as final: `OK` on a failed call (aio
>    `set_code(OK)` and a raise; sync `abort(OK)`). The status now comes from grpcio's servicer
>    context, and the failure record uses the same one (H1).
> 2. A closed response generator is not always a cancel; unknown gives no key (M1).
> 3. The details of `abort_with_status` reach the record (M2, B48).
> 4. "The code the peer receives" was too strong: deadlines, cancels and serialization
>    failures differ (L1, `python/HOW-TO.md` section 4).
> 5. Python also maps botocore's `aws.queue_url` and `http.status_code`, as .NET (coordinator,
>    2026-12-07; B42).

> *Corrected 2026-12-07 (r7, measured while implementing the Python part of SM2 and SM4; the
> same programs on SDK 1.42.0 / 0.63b0, 1.45.3 / 0.66b3 and 1.46.1 / 0.67b1):*
> 1. SV-D1 listed no effect of the Python bump. SDK 1.46 made the logs modules public and
>    removed its `LoggingHandler`: the helper did not import with the caps raised ("Python
>    effects", new; B43–B47).
> 2. B31 named .NET only. Every Python SDK from 1.42 on sets the random flag, so the released
>    Python helper 0.2.0 already sends `03` to Go.
> 3. SV-D3 derived `rpc.status_code` from contrib's integer. That integer is a start
>    placeholder: it stays 0 when a handler raises, calls `abort_with_status` or the stream is
>    abandoned, and `OK` would have been written on failed calls.
> 4. SV-D4 drops three botocore keys that released 0.2.x output carried; no breaking row said so
>    (B42). SV3 names `aws.queue_url` and `http.status_code` for .NET only; botocore writes both
>    too. *(r7.1: mapped in Python too.)*
> 5. B8 said the pool name of "helper-attached" engines follows contrib. It is every engine, the
>    attribute keys change too, and SV4's disabled-metrics rule applies to it in Python.

> *Corrected 2026-12-07 (r6.2, second review of the .NET change):* the UNIMPLEMENTED rule also
> needs `POST` and HTTP 200, because routing sets the route before authentication and CORS
> answer (R1, B38); an application's `thread.id` no longer suppresses the MySqlConnector
> record (R2); 2.6 with `database` gives only code names for a `MySqlException` (R3, B39).

> *Corrected 2026-12-07 (r6.1, independent review of the .NET change):*
> 1. B39 said MySqlConnector 3.0 failures have no correlated record. The status description
>    holds the driver's message; the helper removed it without a record. It writes one now
>    (H1). Server text and stack trace are still not available.
> 2. The "once per metric name" rule for the listener's warnings hid a second collision (H2):
>    `RepeatLimiter` writes a larger loss at once and repeats a lasting one every ten minutes.
> 3. Calls to an unknown gRPC method or service got no `rpc.*` key (M1, B38).
> 4. B33 missed that a whole metric is dropped when its name is a sample of another (M2).
> 5. B37: a failed connection (the driver's 1042) and 2000–2999 follow the contract value
>    table: `_OTHER`, no status code (L2).

> *Corrected 2026-12-07 (r6, measured while implementing the .NET part of SM2 and SM6; the
> same program on OpenTelemetry .NET 1.20.1 and 1.21.0):*
> 1. SV-D1 said `OTEL_METRIC_EXPORT_MAX_BATCH_SIZE` is inherited. It is not: the .NET helper
>    builds its metric readers itself, and a reader gets only what is passed to it (ten
>    points went out in one request with the variable at 4). The helper passes it on now.
> 2. SV-D1 told SM2 to keep "the foreign-schema test": there was none. It exists now.
> 3. Two of the four tests SV-D1 expected to change do not (`FailureHelperTests.cs:763`,
>    `SamplerPropagatorDebugTests.cs:589`): the first reads flags the helper writes, the
>    second continues a trace that came with `01`.
> 4. B4 does not apply to .NET: no component records an RPC metric (SV-D6).
> 5. SV-D4 did not say that `V1_45_0` adds `rpc.system.name` next to the legacy RPC keys,
>    against the A30 default, that `http.status_code` comes from AWSSDK.Core (so every
>    version writes it), or that batch sends and `ReceiveMessage` stay CLIENT.
> 6. B31 is proven on the wire; B6, B32 and B33 hold measured text; B33 missed the array
>    labels. B37–B41 are new.

> *Corrected 2026-12-07 (r5.1, independent review of the Go change):*
> 1. SV-D14 item 3 set no size limit: redaction makes a query longer, and one request with
>    1 MB of `&` gave a 9 MB attribute that cost the whole export batch (H1). At most
>    2048 bytes now.
> 2. B27 named only applications that call otelhttp directly. `NewHTTPHandler` of every
>    older helper leaks too when otelhttp is v0.73.0 or newer (H2): B27 is wider, and the
>    Go release order is a hard requirement (tasks, SM2).
> 3. SV-D14 item 4 told the helper's additions from the user's by comparing the whole
>    variable: a child process, or an appended name, broke it (M1). They are marked now.
> 4. The text of a panic was not named as a limit (M2).
> 5. SV-D1's `Shutdown` proposal is implemented.

> *Corrected 2026-12-07 (r5, measured while implementing the Go part of SM2, SM3 and
> SM17; the same program run on otel v1.47.0 / contrib v0.72.0 and on v1.48.0 / v0.73.0):*
> 1. Nothing covered the label order of `exporters/prometheus` v0.70.0: colliding
>    labels are joined in key order, as the OTel specification requires (SV-D1, B34;
>    contract row "Colliding label names" corrected by the coordinator's ruling).
> 2. SV-D14 item 3's name rule let a value through when the client encoded its query
>    twice (`token%3Dsecret=1`). It is stricter now.
> 3. B26 said every contrib scope gains schema URL 1.45.0; the `otelhttp` scope has none.
> 4. SV-D1 and B15 counted the helper's stdout log fallback among the changed outputs;
>    it does not change.
> 5. SV-D14 item 2 says that Labeler attributes added during a client request reach its
>    metric, but the breaking table did not (B35).
> 6. SV-D1 did not say that a second `Shutdown` does not repair the first, nor what an
>    application loses.
> 7. The inherited minimums missed `prometheus/client_golang` v1.25.0 (B36).

> *Corrected 2026-12-07 (r4.2, upstream re-check J2; owner answer):* SV-D1 listed the
> effects of the Go SDK bump and none for .NET. `OpenTelemetry.Api` 1.21.0 brings
> `System.Diagnostics.DiagnosticSource` 11.0.0, whose new trace ids carry the W3C random
> flag; Go otel up to v1.41.0 rejects the resulting header. ".NET effects" is new, with
> B31–B33; B18 gains the DiagnosticSource floor.

> *Amended 2026-12-07 (r4.1, owner answers; A67's final rule):* Q1–Q4, Q6, Q7 and
> Q10–Q12 are answered, all as the spec recommended; the decisions they touch say so,
> and the options not taken are listed as rejected. SV-D14 item 3 quoted A67 with its
> first rule, "unless the parent is an SDK span"; the rule is now "unless the parent
> has no real provider (a no-op one)".

> *Corrected 2026-12-07 (r4, review of r3; owner answer to Q14):*
> 1. SV-D7 and SV-D12 omitted XSAM's prepare, rows and connect spans. Errors are
>    recorded on those spans, so a parameterized MySQL statement the server
>    rejects at PREPARE would have had no span, point or record (S1). They are
>    now error-only spans (SV-D7 item 3c).
> 2. SV-D14 item 3 claimed that no query secret can reach a span. A secret in the
>    **name** part could (`c2VjcmV0LXRva2Vu=`, `a;secretvalue=1`): rule tightened,
>    claim narrowed to values (S2). Q14 is decided.
> 3. SV-D14 item 4 overrode a user's own `OTEL_GO_X_HTTP_METRICS_OPTIN` without a
>    word (S3).
> 4. SV-D14 item 2 marked the implicit 200 only after a successful copy; upstream
>    marks it at the first `Write`, also when that write fails (S4).
> 5. SV-D8 item 3 left `db.response.status_code` and the legacy keys off the dbapi
>    point (S5).
> 6. Breaks for applications that use otelhttp or the log API directly were
>    missing: B27–B30 (S6).

> *Corrected 2026-12-07 (r3, review round 2; owner ruling on Q13):*
> 1. **Q13 decided (owner, 2026-12-07): all of Go contrib moves to v0.73.0**,
>    `otelhttp` and `runtime` included. r2 said v0.73 was unreleased (it was
>    released on 2026-12-05) and kept v0.72.0 (H1). SV-D1 item 3, SV-D2, SV-D3,
>    SV-D4 and SV-D6 are rewritten; SV-D14 and SV-D15 are new. The r2 gRPC span
>    wrapper is now SV-D3's reversal, not the design.
> 2. SV-D1 said the .NET core bump is owned by A62. **SM2 owns it**, with the
>    full package list and the demo lock files (M4; ADR-018 amendment
>    2026-12-05).
> 3. SV-D7 item 1 carried the method through `WithAttributesGetter`, which XSAM
>    calls only for a recording span (`utils.go:134-143`), so unsampled
>    statements would have had no point (B1). It now travels in the span name.
> 4. SV-D7 item 3 claimed "no span" for every skipped MySQL attempt; the driver
>    also returns `ErrSkip` with interpolation on (M1).
> 5. SV-D8 item 3 read the driver code from `record_exception`, which runs
>    after dbapi has recorded its point (B2). It now reads the exception being
>    raised at record time. SV-D8 item 2 dropped the psycopg and psycopg2
>    factories and targets (H2) and detected an instrumented driver too weakly (M6).
> 6. SV-D11 kept the upstream schema URL on rewritten instruments; one metric
>    name could then exist under one scope with two schema URLs (M3). XSAM v0.44.0
>    declares no schema URL at all (`config.go` `newConfig`); r2 said v1.40.
> 7. SV-D3 did not say that it departs from the RPC transition SHOULD, and
>    missed `net.peer.*` / `rpc.user_agent` (M7). The `soakextras.py` citation
>    was wrong: the keys are only in `sr10-gaps.json` (LOW).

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
>    *(Corrected 2026-12-10, SM10 review F1: neither applies. The demo's edges come from the
>    gateway Collector's `service_graph` connector; see "Demo, verify, soak".)*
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
| System and process metric names | `system.network.connections`, `system.network.packets`, `system.network.dropped`, `process.open_file_descriptor.count` | `system.network.connection.count`, `.packet.count`, `.packet.dropped`, `process.unix.file_descriptor.count` (the old names are `deprecated: renamed` in the v1.45 model) | Python system metrics (SV-D13, r12) |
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
0.72.1; *r8: not pg's duration metric*). A64 bumps no Node.js contrib, so the `@opentelemetry/api` peer range
(`>=1.10.0 <1.11.0`) is untouched (S-H4).

| Item | Go | Python | Node.js | .NET |
|---|---|---|---|---|
| Schema literal | `go/resource.go:26` (must equal the imported package's `SchemaURL`, test at `resource.go:21-25`) | `setup.py:200` | `setup.ts:249` | `ResourceSetup.cs:31`; core 1.20.1 declares 1.44.0, 1.21.0 declares 1.45.0 (`src/OpenTelemetry/SemanticConventionsVersion.cs:8`) |
| semconv package | otel v1.47.0 up to `v1.43.0`; v1.48.0 (2026-12-03) adds `v1.44.0` and `v1.45.0` | 0.66b3 up to `V1_44_0`; 0.67b1 has `V1_45_0` | 1.45.0 exports `ATTR_RPC_STATUS_CODE` (lock 1.44.0); packages use literals | — |
| gRPC status | otelgrpc v0.72.0 (today) `rpc.response.status_code`; v0.73.0 (2026-12-05) `rpc.status_code` on spans and metrics (`stats_handler.go`, `semconv.RPCStatusCode`) | grpc 0.67b1 int `rpc.grpc.status_code`, `rpc.system`, `rpc.service`, `rpc.method` (`_server.py:203-213`); SERVER spans also `rpc.user_agent`, `net.peer.ip`, `net.peer.port` (a string), `net.peer.name=localhost` for a loopback peer (`_server.py:217-241`) | grpc `~0.300.0` the same four keys (`semconv.cjs:27`); no `net.peer.*` and no `rpc.user_agent`: CLIENT spans already write `server.address` / `server.port` (`instrumentation.ts:498-505` at v0.300.0) | GrpcNetClient 1.21.0-beta.1, AspNetCore 1.21.0 `rpc.response.status_code`; contrib #6071 (`rpc.status_code`) merged 2026-11-24, unreleased |
| Helper code reading it | comments (`errortype.go:264,301`) | `_grpc_status.py:52,67,76-126`, `_exception_detail.py:75-79,198` | `tracing.ts:498-523` (`GrpcServerStatusProcessor.onEnding`, ERROR only), `exception-detail.ts:59-64,72` | `Tracing/ServerFailures.cs:54,59` |
| AWS messaging | `ext/otelaws/aws.go:72,105,369,374` maps `aws_sns` → `aws.sns` (otelaws v0.72.0); otelaws v0.73.0 writes only `messaging.system.name` = `aws.sqs` / `aws.sns` (`sqsattributes.go:17`, `snsattributes.go:18`) | `_aws_status.py:68-71,92-93,206,256` maps `aws.sqs` → `aws_sqs`; botocore 0.67b1 `aws.sqs`, lower leg may write `aws_sqs`; legacy `messaging.url`, `messaging.destination`, `messaging.destination_kind` (`sqs.py:27-29`, `sns.py:72-74`) | `attributes.ts:144-145,161`; contrib `aws_sqs` | no `messaging.system` (default `V1_28_0`); `http.status_code`, `aws.queue_url` (`docs/site/library/overview.md:102`); AWS 1.21.0 adds `V1_45_0` (no dup mode) |
| Pool metrics | redisotel pre-stable `db.client.connections.*` incl. `.max` (`ext/otelredis/redis.go:31-43`); `InstrumentMetrics` called without a meter provider (`redis.go:145`); XSAM `db.sql.*` via `RegisterDBStatsMetrics` (`sql.go:175`) | `ext/sql.py:60-68` uses contrib's `EngineTracer` with `connections_usage` (contrib < 0.67) or `connection_count` (≥ 0.67b0, contrib BREAKING #5063) | pg `db.client.connection.max` | Npgsql `db.client.connection.max` (`MetricsReporter.cs:74`); MySqlConnector pre-stable family |
| DB duration | XSAM v0.44.0 (semconv v1.40) via `opname.go` | `_sql_metrics.py` (SQLAlchemy listeners) | pg upstream; mysql2 none | helper `DbOperationDuration.cs` (Npgsql, MySqlConnector); SqlClient upstream |
| Collector span-metrics dimensions (k8s01 gateway, snapshot `testing/k8s/soak/runs/k1-20261127b/crs/otel-gateway.json`) | `rpc.service`, `rpc.method`, `rpc.grpc.status_code`, `rpc.response.status_code`, `messaging.system`, `messaging.operation.type`, `messaging.destination.name`, `db.system.name`, `db.operation.name`, `db.response.status_code`, `error.type`, HTTP keys | | | |

## SV-D1 — One schema bump; .NET with core 1.21; Go on otel v1.48.0 and contrib v0.73.0

**Choice.**

1. The literal moves to `1.45.0` in four languages in one change set (SM2).
2. .NET lands it in the same commit as the core bump 1.20.1 → 1.21.0.
   **SM2 owns that bump** (ADR-018 amendment 2026-12-05; A62 and A63 only verify
   it). *Corrected 2026-12-07 (M4): r2 said "owned by A62" and listed four
   packages.* The full list (versions on NuGet, read 2026-12-07):

   | Project | Packages → target |
   |---|---|
   | `StaffOps.OtelHelper.csproj:22-31` | `OpenTelemetry`, `.Api`, `.Exporter.Console`, `.Exporter.OpenTelemetryProtocol`, `.Extensions.Hosting` → 1.21.0; `.Exporter.Prometheus.HttpListener` → 1.21.0-beta.1; `.Instrumentation.AspNetCore`, `.Http`, `.Runtime` → 1.21.0; `.Instrumentation.GrpcNetClient` → 1.21.0-beta.1 |
   | `.AWS` / `.Sql` / `.Redis` csproj, line 19 each | `.Instrumentation.AWS` 1.20.3 → 1.21.0; `.SqlClient` 1.20.2 → 1.21.0; `.StackExchangeRedis` 1.20.1-beta.1 → 1.21.0-beta.1 (they drop net8/net9; the helper targets net10.0 only) |
   | `StaffOps.OtelHelper.Tests.csproj:21` | `OpenTelemetry.Exporter.InMemory` → 1.21.0 |
   | Lock files | `dotnet/demo/{Api,Backend,Common,Tests,Worker}/packages.lock.json` regenerated |

   The C6 test that fires today (`IdentityResourceTests.cs:603-618`: helper
   1.43.0 vs an app `AddService` 1.44.0) flips to "no merge-conflict line", and
   its `Assert.Null(resource.SchemaUrl)` (`:609`) flips to the 1.45.0 URL,
   because equal URLs survive the merge; the foreign-schema test stays;
   `ResourceSetup.cs:28-31,61` and `SdkDiagnosticsForwarder.cs:223-226`
   comments updated (S-M1).

   **.NET effects** of the 1.21 bump *(added 2026-12-07, r4.2)*:
   - **`traceparent` flags (J2-H1, B31).** `OpenTelemetry.Api` 1.21.0 references
     `System.Diagnostics.DiagnosticSource` 11.0.0 on net10.0 too. Its `Activity` sets
     the W3C random flag on each new trace id and passes it to children (`Activity.cs`
     at `v11.0.0` :1301-1303, :1501-1514), and the propagator writes it
     (`TraceContextPropagator.cs` at `core-1.21.0` :200-206): a sampled span goes out as
     `03`, an unsampled one as `02`. Go otel up to v1.41.0 drops the whole header when
     the flags are above 2 (`propagation/trace_context.go:107` at v1.31.0 and v1.41.0),
     so it loses `03`, the sampled traces, and accepts `02`; v1.42.0 accepts both. The
     released Go helpers 0.2.0 and 0.2.1 pin otel v1.31.0. The receiving Go service would
     start a new trace without an error. *Proven on the wire 2026-12-07 (r6; the table is in
     tasks.md, SM2), with v1.41.0 rejecting and v1.42.0 accepting `03`.*
     A newer Go service does not stop the problem: since v1.42.0 Go keeps the flag on
     extraction and injection, and its SDK copies the parent's flags to the child
     (`sdk/trace/tracer.go:126` at v1.48.0), so .NET → Go 0.3 → Go 0.2 splits at the
     last hop. Go sets no random flag on its own new traces.
     Owner, 2026-12-07: documented with the **upgrade order, Go before .NET**, where Go
     means every Go service that a .NET trace can reach, directly or through another
     service or a message. The helper does not change the propagator.
   - **Package floor (J2-M1, B18).** An application that pins
     `System.Diagnostics.DiagnosticSource` 10.x gets NU1605, also on net10.0.
   - **Metric batches.** `OTEL_METRIC_EXPORT_MAX_BATCH_SIZE` is now read by the SDK:
     *corrected 2026-12-07 (r6):* into `MetricReaderOptions`, not into a reader built with
     its constructor, as the helper does. The helper passes `MaxExportBatchSize` to the OTLP
     and console readers and copies it to the named options of the histogram path
     (`MetricsSetup.cs`); the SDK parses the value and warns about an invalid one.
   - **Start (B32).** The hosted providers start in `StartingAsync`, so before the
     application's hosted services. SM2 re-runs the start-up order, diagnostics and
     `/metrics` listener tests. *Measured (r6):* a span of another service's `StartingAsync`
     was lost on 1.20.1 and is exported now, whatever the registration order.
   - **Flush and export timeouts (B32).** A shorter flush or export timeout now cancels
     the OTLP request in flight. SM2 re-runs the shutdown, timeout and redirect tests
     (ADR-013: the helper's own `HttpClient`). *Measured (r6)* with a receiver that answers
     after 3 s and a timeout of 500 ms: `MeterProvider.ForceFlush` went from 3 s and `true` to
     0.5 s and `false`, with a warning; the tracer flush and both `Shutdown` calls already
     returned at 0.5 s. The cancellation goes through the helper's client.
   - **Prometheus listener (B33).** It drops duplicate series and changes the `# UNIT`
     lines. SM2 diffs a scrape before and after and runs the parity scrape cases.
     *Measured (r6):* B33. The exporter warns on **every** scrape, naming only the first
     dropped metric and the total. *Corrected 2026-12-07 (r6.1, H2):* the helper writes the line at once
     when the total is above the highest one written, and else every ten minutes while the
     loss lasts, at most 12 lines in the first hour per key and 6 after it (`RepeatLimiter`);
     the same for dropped families, HELP and UNIT lines.
   - **Security.** `.Instrumentation.AspNetCore` passes 1.20.2, which fixes
     GHSA-6xq4-gr25-qg2x: a security line in the CHANGELOG. *Reproduced (r6)* with
     `MapFallbackToController("{**page}", …)`: 1.20.1 named the span
     `GET users/alice@example.com/reset/RESETTOKEN`, 1.21.0 names it `GET`.
   - **Tests likely to change**: `dotnet/demo/Tests/ApiFlowTests.cs:55`,
     `FailureHelperTests.cs:763`, `SamplerPropagatorDebugTests.cs:589,816`. They expect
     the flags `01`. They move to "sampled bit set", not to a fixed `03`: a trace id that
     came from a parent without the flag still goes out as `01`. *(r6: only the first and the
     last of them changed.)*
3. Go moves everything in one step (owner, Q13, 2026-12-07):
   `go.opentelemetry.io/otel` and the SDK modules v1.48.0 (needed for
   `semconv/v1.45.0`), `stdoutlog` v1.48.0 (now stable), the OTLP log exporters
   v0.24.0, `exporters/prometheus` v0.70.0; contrib `otelhttp`, `otelgrpc`,
   `runtime` and `otelaws` v0.73.0, `otelslog` v0.21.1. All seven Go modules
   move: `go/`, `ext/{otelaws,otelredis,otelsql}`, `demo`,
   `example/go-custom-signals`, `testing/e2e/go-smoke`. v0.73.0 changes keys the
   helper reads, so the suite is red between the bump and the code: **SM2's Go
   part, SM3 and SM17 land as one commit**. For example `ext/otelaws`
   recognizes a messaging span by `messaging.system` (`aws.go:369`), which
   otelaws v0.73.0 no longer writes, so `messaging.operation.name` would
   silently disappear.

   Effects of the SDK bump (H6; contrib effects: SV-D3, SV-D4, SV-D6, SV-D14, SV-D15):
   - `go.opentelemetry.io/otel/log/global` moves to a deprecated compatibility
     module with one planned release; the helper (`otelhelper.go:14` and four
     test files) switches to `otel.SetLoggerProvider` / `otel.GetLoggerProvider`;
   - stdout exporter output representation changes (`console.go:18-22`): SM2 diffs
     the output of the three stdout exporters before and after and records a breaking
     row (B15) for anything a consumer parses. *Corrected 2026-12-07 (r5, measured):
     only `OTEL_<SIGNAL>_EXPORTER=console` changes. The stdout log fallback is the
     helper's own slog handler, not `stdoutlog`, and its lines are the same;*
   - *added 2026-12-07 (r5):* `exporters/prometheus` v0.70.0 joins the values of labels
     that collide once sanitized in the order of the original keys; v0.69.0 sorted the
     values (B34). The specification (v1.63.0, `prometheus_and_openmetrics.md`, "Metric
     Attributes"): "the values MUST be concatenated together, separated by `;`, and
     ordered by the lexicographical order of the original keys";
   - `TracerProvider.Shutdown` waits for in-flight processor calls and returns
     `ctx.Err()` **without shutting down any processor** when its context ends
     first: SM2 re-runs the lifecycle and shutdown tests and records any
     difference. *Measured 2026-12-07 (r5):* see "`Shutdown` with a blocked
     processor" below;
   - the OTLP trace and metric exporters now let an explicit scheme win over
     `_INSECURE`, as contract D1.c already does: SM2 re-runs the D1.c, parity
     `insecure` and resource-merge tests on v1.48.0 (LOW);
   - SDK diagnostics redact invalid values, so the error-handler tests
     (`errorhandler.go`), which match SDK text, are re-run;
   - `semconv.ErrorType` unwraps a single-error `errors.Join` (v1.44.0 on):
     `error.type` of such an error becomes the inner type (`RecordFailure`,
     client spans) (B24);
   - `NewPeriodicReader` reads `OTEL_METRIC_EXPORT_MAX_BATCH_SIZE`: inherited
     from the SDK (principle 7), one README line.

   **Minimum versions a consumer inherits** through minimum version selection
   (B18; `go.mod` at the tags): Go **1.26.0**, unchanged; core module: otel
   v1.48.0, `google.golang.org/grpc` **v1.85.0** (from v1.83.2; the OTLP gRPC
   exporters v1.48.0 need it too), `golang.org/x/net` v0.63.0, *added 2026-12-07 (r5):*
   `prometheus/client_golang` **v1.25.0** (from v1.24.1, B36), with the new indirect
   modules `cenkalti/backoff/v7` and `pandatix/go-abnf` (both MIT);
   `ext/otelaws`: `aws-sdk-go-v2` **v1.49.0** (from v1.47.5), `service/dynamodb`
   v1.74.4, `service/s3` v1.117.1, `service/sns` v1.48.3, `service/sqs` v1.53.3,
   `service/route53` v1.73.3, `smithy-go` v1.28.13.

   **`Shutdown` with a blocked processor** *(added 2026-12-07, r5; measured with a batch
   processor holding ten ended spans and an application processor blocked in `OnStart`,
   a 200 ms context)*: v1.47.0 exported the ten spans; v1.48.0 exports **none**, returns
   `context deadline exceeded`, leaves the exporter open, and a second `Shutdown` returns
   nil without doing anything. The SDK waits for the calls in flight on **every**
   processor before it shuts down **any**, so one blocked processor costs the spans
   queued in the healthy ones when the process then exits.
   - *Who is hit:* only an application that registers its own processor on the helper's
     provider and whose `OnStart`, `OnEnd` or `ForceFlush` is still running when the
     context ends, or that has a `ForceFlush` in flight longer than that context. The
     helper's own processors do not block in `OnStart` / `OnEnd`.
   - *The context cannot avoid it:* the same context bounds the wait and the flush, so a
     shorter one loses the spans earlier and a longer one breaks the caller's deadline.
   - *Implemented 2026-12-07 (r5.1, coordinator's decision):* the traces group calls
     `Shutdown(ctx)` of the helper's own batch processors **first**, then
     `TracerProvider.Shutdown(ctx)` (`go/tracing.go` `tracesShutdown`). The ten spans are
     exported, and the application still gets the deadline error of its blocked
     processor, once. A batch processor shuts down once (the provider's later call does
     nothing) and ignores spans that end after it, which are dropped, as on v1.47.0.
     With an already-ended context the flush now starts in the background, where the SDK
     alone started nothing on either version.
   - *Logs and metrics* (read in the source): `LoggerProvider.Shutdown` waits in the same
     way, `MeterProvider.Shutdown` does not; both are the same code as in v1.47.0, and an
     application cannot add a processor or a reader to a built provider. Not changed.

   **Python effects** of SDK 1.46 / contrib 0.67 *(added 2026-12-07, r7, measured)*. The caps
   move to `<1.47` and `<0.68b0`; the floors stay 1.42 and 0.63b0, so no consumer is forced to
   upgrade, and a new install resolves 1.46.1 with 0.67b1.
   - **Logs modules.** `opentelemetry.logs`, `opentelemetry.sdk.logs` and the exporters'
     `log_exporter` are public; the underscored names are aliases that warn; `LoggingHandler` is
     gone from the SDK. `_otel_logs.py` takes the public name and falls back. The exporter
     loggers changed with the modules, so the header mask (A29) lists both names; without it a
     header value echoed by the server was printed from the HTTP log exporter.
   - **Endpoint path.** The gRPC exporter logs the path of an endpoint it reads from the variable
     (A29: never the path). The helper passes such an endpoint without it.
   - **Random flag (B31).** Root spans: `03` on the three versions. A continued trace keeps its
     parent's flags from 1.45.3 on; 1.42.0 turns a parent's `01` into `03`. Nothing changes with
     the bump, and the released Python helper 0.2.0 (`>=1.42`) sends it too.
   - **Shutdown.** Ten queued spans are exported when an application's processor blocks in
     `shutdown` longer than the timeout, as before: processors are shut down in the order they
     were added, the helper's first. No change needed.
   - Passed through: B43–B47.

   **Node.js effects** *(added 2026-12-08, r8, measured)*. Only the lock of
   `@opentelemetry/semantic-conventions` moves (1.44.0 → 1.45.0, in the workspace and the custom-signals
   example, nothing else in either lock; the demo lock already had it); the ranges stay, so consumers inherit no new minimum. The suite
   was green with the lock alone.
   - **Random flag (B31).** SDK 3.0.0 and 3.1.2 send `01` or `00`; a parent's `03` becomes `01`. With
     traces disabled the inbound header goes out unchanged, `03` included.
   - **The next generation** (SDK 3.1.2, experimental 0.302.0, express 0.74.1, pg 0.79.1; a copy with
     raised ranges): installs and builds. Ten tests need a decision: nine on the express handler span,
     named `request handler` without the route, one on pg's `error.type` (r8 note 4). A bump is its own
     task; the gRPC, AWS, `/metrics` and header-masking tests pass unchanged.

**Justification.** The literal is a tested contract value. ADR-018 lands A61–A65
in one release, so ADR-004 phasing does not apply. On core 1.20.1 a 1.45.0
helper would trigger C6 on every `AddService`; 1.21.0 declares 1.45.0. Go needs
v1.48.0 for the package the helper's tests compare the literal to, and contrib
v0.73.0 is built on it. The owner chose one Go generation over a mixed one
(Q13; the reviewer had recommended `otelgrpc` and `otelaws` only).

**Trade-offs.** Go takes an SDK bump with behavior changes beyond an import, and
the HTTP and runtime output changes of v0.73.0 (SV-D14, SV-D15).
.NET apps pinning OpenTelemetry 1.20.x get NU1605 downgrade errors: CHANGELOG
"requires OpenTelemetry ≥ 1.21" and the release skill's .NET SDK-bump
checklist apply (S-M1). While .NET services are on 1.21 and a Go service they reach
is on otel ≤ v1.41.0, sampled traces split there (B31).

**When it would be wrong.** otel v1.48.0 or contrib v0.73.0 breaks XSAM v0.44.0,
redisotel v9.23.0 or a consumer's pinned version; a defect in `otelhttp`
v0.73.0 (two days old on 2026-12-07); the .NET core 1.21 bump slips behind 0.3.0.

**Reversal action.** .NET flags only: clear the random flag in a helper propagator for one
release (rejected by the owner for now). Go contrib only: pin the failing module back to v0.72.0
(the modules are versioned separately; that a mix with otel v1.48.0 builds is
**unverified**, SM2 checks it first) and undo its part: `otelgrpc` → SV-D3's
reversal, `otelaws` → SV-D4's, `otelhttp` → SV-D14's, `runtime` → SV-D15's.
Go SDK too: stay on v1.47.0, write the 1.45 keys as constants in
`go/semconv145.go` and change the `resource.go:21-25` test to compare against
that literal instead of the package's `SchemaURL`. .NET: if core 1.21 slips,
hold the .NET literal at `1.44.0` (the SDK's) as a recorded difference, never
`1.45.0` on core 1.20.

**Alternatives.** A .NET propagator that masks the random flag: rejected by the owner
(2026-12-07; it would depart from W3C Trace Context Level 2 and hide valid data).
Keep 1.43.0 and migrate keys only: rejected (a resource
claiming 1.43 while carrying 1.45 keys misleads schema-aware backends). Bump
only `otelgrpc` and `otelaws`: rejected by the owner (Q13). Stay on v0.72.0 and
normalize: the r2 design, rejected by the same ruling.

## SV-D2 — Normalize in the helper; do not wait for upstream releases

**Choice.** Where an upstream still emits an older key, the helper writes the
v1.45 key itself, before export, with the mechanism each language already has
(Go wrappers, Python tracer-provider wrappers, Node.js tracer wrappers and
`onEnding` processors, .NET processors). Normalization is idempotent.

*Corrected 2026-12-07 (H1):* Go no longer needs this for gRPC, and for AWS only
for the keys the helper keeps (SV-D4): contrib v0.73.0 writes v1.45. The rule
stays for Python, Node.js and .NET.

**Justification.** On 2026-12-05 no gRPC instrumentation of Python, Node.js or
.NET has a released v1.45 version; the helpers already normalize for D16, A25,
A30.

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

The owner confirmed the rule for the Python and Node.js gRPC keys (Q1) and for AWS
`messaging.system` (Q2) on 2026-12-07.

Applied to gRPC:

| Language | Default | `rpc` | `rpc/dup` |
|---|---|---|---|
| Go | `rpc.status_code`, `rpc.system.name`, `rpc.method` fully qualified (otelgrpc v0.73.0) | same | same: v0.73.0 removed the `rpc/old` and `rpc/dup` modes, so neither token changes Go gRPC output (B4, SV-D15) |
| .NET | `rpc.status_code`; no `rpc.response.status_code` (rc-only key) | same | same |
| Python, Node.js | `rpc.status_code`, `rpc.system.name=grpc`, plus the 0.2.x keys `rpc.grpc.status_code` (int), `rpc.system`, `rpc.service`, `rpc.method` = method name | `rpc.status_code`, `rpc.system.name`, `rpc.method` = fully-qualified (`pkg.Svc/Method`); 0.2.x keys removed | all keys; `rpc.method` fully qualified (one key cannot hold both values; the current value wins, as the AWS RPC keys row) |
| Python SERVER spans, also (M7) | `network.peer.address` (no brackets around IPv6), `network.peer.port` (int), `user_agent.original`, plus the 0.2.x `net.peer.ip`, `net.peer.port`, `net.peer.name`, `rpc.user_agent` | the v1.45 keys only; `net.peer.name` has no replacement (contrib invents `localhost`) | all |

Mechanisms:

- **Go.** None: otelgrpc v0.73.0 writes the key on spans and on
  `rpc.server.call.duration` / `rpc.client.call.duration`. The helper's
  stats-handler wrapper (D16 `error.type`, A37 empty description) stays: v0.73.0
  still sets no `error.type` on spans and still writes the status message as the
  description. Comments naming the old key (`errortype.go:264,301`) and the
  expectations of `exception_detail_test.go:55-56` move to the new one. *(r2
  designed a context-held span wrapper and a meter wrapper; now the reversal.)*
- **.NET.** The existing span processor renames the tag on GrpcNetClient and
  AspNetCore activities (`OnEnd`, before the export processor) and adds
  `rpc.status_code` where only `grpc.status_code` exists; SM6 measures which
  component records .NET RPC duration metrics and with which key, then renames
  where the helper owns the instrument or records the gap (B4). *Measured 2026-12-07 (r6):*
  none does: of the 72 instruments published in a process that serves and makes gRPC calls,
  no meter or instrument name holds `rpc`, with grpc-dotnet 2.62.0 and 2.85.0. HTTP-shaped
  server spans (no upstream gRPC key) also get `rpc.system.name=grpc`, which SV2 requires.
  *Added (r6.1, M1):* grpc-dotnet's endpoints for unknown methods and services write no gRPC
  tag; the route (`:grpcunimplemented}`), on a `POST` that ended with HTTP 200, gives `UNIMPLEMENTED`, with ERROR and `error.type` only
  when the upstream key is on, as for a handler's UNIMPLEMENTED.
- **Python (S-M7).** The gRPC span wrapper (`_grpc_status.py:76-126`, today
  wraps `end` only) also filters start attributes and `set_attribute(s)`
  calls: it writes `rpc.status_code` (name from the int via the
  `_grpc_status.py:38-48` table) and `rpc.system.name`, and in `rpc` mode drops
  the 0.2.x keys and rewrites `rpc.method` (precedent:
  `_drop_sql_operation_name`, `_db_status.py:484-504`).
  *Corrected 2026-12-07 (r7, r7.1):* the key is written at the span end (`_Call.status`). On a
  server the code comes from grpcio's servicer context, handed over where contrib wraps it
  (`patch_servicer_contexts`), so `abort_with_status` and an invalid `abort(OK)` count as grpcio
  treats them. Without a code, an exception leaving the handler is `UNKNOWN`; an `OK` set before a
  raise stays `OK` on a sync server only; a cancellation is `CANCELLED`, a response generator that
  grpcio closes only when the call was cancelled (else no key). A client failure without a gRPC
  status (a closed channel) has **no** `rpc.status_code` either: SV2's "every span" does not hold
  for these two. The
  span status is not changed: a raising handler still leaves the SERVER span Unset (D16, known
  gap). The ADR-014 record asks the same object, because `rpc` mode leaves the integer
  off the span, and an `rpc.status_code` written by the application cannot suppress the record of
  an exception that escaped.
- **Node.js (S-M7).** `GrpcServerStatusProcessor.onEnding` (`tracing.ts:498-523`)
  stops returning early for non-ERROR spans; for every gRPC span it writes
  `rpc.status_code` (`grpcErrorType` names, `tracing.ts:470`) and
  `rpc.system.name`, and in `rpc` mode deletes the 0.2.x keys from the span's
  attribute map (`setAttribute(k, undefined)` does not delete) and rewrites
  `rpc.method`. CLIENT spans too.
  *Corrected 2026-12-08 (r8):* in the tracer wrapper (`exception-detail.ts`, `GrpcCall` in
  `grpc-call.ts`), before the keys reach the span: nothing is deleted from it, the application's spans
  are not touched, and the failure record uses the same status. `rpc.status_code` is written at
  `end()` and replaces a value the application wrote. A client failure without a code has none, nor has a negative integer
  code. *(r8.1)* On a unary or client-streaming server call the status is the error given to the
  callback, not what the span's attributes say. The
  span status of a callback error without a code stays Unset (D16, known gap). Where the client sees
  another status: `nodejs/HOW-TO.md` section 3.
- D16 and ADR-014 read `rpc.status_code` first (`ServerFailures.cs:54,59`,
  `_exception_detail.py:75-79`, `exception-detail.ts:59-64`).

**Justification.** `rpc.status_code` and `rpc.system.name` are stable and
Required for gRPC in v1.45; one key and value form serves four languages. The
semconv transition plan (`rpc-spans.md:20-43`) says existing instrumentations
SHOULD NOT change the conventions they emit by default and keep the
experimental ones; 0.2.x consumers query them. Writing the v1.45 keys by
default **departs from that SHOULD** by owner ruling R10, as for messaging
(SV-D4); keeping the 0.2.x keys in Python and Node.js limits the departure to an
addition (LOW).

**Trade-offs.** Python and Node.js gRPC spans carry both generations by
default. Queries on Go/.NET `rpc.response.status_code` break. Go has no way back
to the pre-stable RPC metrics (SV-D15).

**When it would be wrong.** `otelgrpc` v0.73.0 has to be pinned back, or the double
keys cost more than the 0.2.x queries they keep working.

**Reversal action.** Go: pin `otelgrpc` to v0.72.0 and add the r2 wrappers. (a)
`TagRPC`'s context gets `statusKeySpan{sdktrace.ReadWriteSpan}` in place of a
recording SDK span, overriding only `SetAttributes` to rewrite
`rpc.response.status_code`; embedding the interface keeps `ReadOnlySpan`
assertions (`errortype.go:32`), children and processors unchanged; needed
because v0.72.0 re-reads the span from the context at `End`
(`stats_handler.go:145,268,332,381-390`). (b) A meter wrapper through
`WithMeterProvider` (the `ext/otelsql/opname.go` pattern) rewrites the key on
the two call-duration instruments and, under `rpc/old` / `rpc/dup`, on the
old-generation ones, which in v0.72.0 also carry `rpc.response.status_code`, not
`rpc.grpc.status_code` as r2 said (`stats_handler.go` at v0.72.0: one
`rpcStatusAttr` for both records; M2, moot with the bump). Default flip: one
line per language to `rpc`.

**Alternatives.** Exporter-side rename: rejected (it hides the key from D16,
ADR-014 and tail sampling). Stay on v0.72.0 with the wrappers: the r2 choice,
rejected by the owner (Q13). The v1.45 keys only, by default, in Python and Node.js:
rejected by the owner (Q1).

## SV-D4 — `messaging.system.name` on AWS spans, `messaging.system` by the SV-D3 rule

**Choice.** Go, Python and Node.js always write `messaging.system.name`
(`aws.sqs`, `aws.sns`); `messaging.system` with the v1.43 registry value
(`aws_sqs`, `aws.sns`) stays by default and with `messaging/dup`, and is
removed with `messaging` alone (released 0.2.x output carried it). Inputs accept
either key and either SQS value (botocore's lower leg may write `aws_sqs`). The
A30 maps are rewritten: Go reads otelaws v0.73.0's `messaging.system.name` (right
values already), writes the old key next to it by this rule, and detects a
messaging span (`mapAttributes`, `aws.go:365-389`) by either key; Python writes `aws.sqs` to the new key and `aws_sqs` to the old; Node.js the
same from contrib's `aws_sqs`. Python also maps botocore's legacy
`messaging.url` → `aws.sqs.queue.url`, `messaging.destination` →
`messaging.destination.name` (unless set), and drops
`messaging.destination_kind` (no v1.45 key) (M13); *added 2026-12-07 (r7.1, coordinator):*
`aws.queue_url` → `aws.sqs.queue.url` and, on every AWS span, `http.status_code` →
`http.response.status_code` (an integer, as before), never over a current key already on the span. .NET opts the AWS
instrumentation into `SemanticConventionVersion.V1_45_0`, then re-measures
names, kinds and keys against the A30 rulings and normalizes differences in
the processor; it maps `http.status_code` → `http.response.status_code` and
`aws.queue_url` → `aws.sqs.queue.url` where V1_45_0 still writes them; V1_45_0
has no dup mode, so the .NET processor writes `messaging.system` itself by the
same rule (M10). *Measured 2026-12-07 (r6), with the normalization:* `V1_45_0` adds
`rpc.system.name` to the legacy RPC keys, so the processor applies the A30 rule
(`rpc`, `rpc/dup`, default legacy only), which .NET did not have; DynamoDB still has only
`db.system=dynamodb`, so the processor adds `db.system.name=aws.dynamodb`; the queue URL is
already `aws.sqs.queue.url` (the mapping serves an application that registered the
instrumentation first); `http.status_code` is AWSSDK.Core's, on failed calls, with 0 when
there was no response (dropped); SQS spans get `server.port` from the queue URL. Names match
A30 except `S3.GetObjectMetadata`. **Kinds:** `SQS.SendMessage` and `SNS.Publish` are PRODUCER
when the span's context went into the message, else CLIENT; `SendMessageBatch`,
`PublishBatch` and `ReceiveMessage` are CLIENT where A30 says PRODUCER and CONSUMER. A
processor cannot change the kind of an `Activity`: recorded gap. *Added 2026-12-08 (r8):* Node.js adds
`aws.sqs.queue.url` from the contrib's `url.full`. *Owner, 2026-12-08 (r8.1):* its `messaging.destination`
and `messaging.destination_kind` (SNS) are removed in every mode, as in Python; where only the old key was
written it gives `messaging.destination.name`, never over a current key (B49).

**Justification.** Semconv says existing instrumentations SHOULD NOT change
the default messaging version before the conventions are stable
(`messaging-spans.md:48-73`). Writing `messaging.system.name` by default
departs from that SHOULD by owner ruling R10; keeping `messaging.system` by
default limits the departure to an addition, as for RPC (SV-D3).

otelaws v0.73.0 also brings two additions the helper passes through:
`aws.sns.topic.arn` on SNS publish spans (an ARN holds the AWS account id, no
credential) and `db.operation.name` on DynamoDB spans (B23).

**Trade-offs.** Two keys on every SQS/SNS span by default. .NET AWS spans
change shape.

**When it would be wrong.** A consumer counts AWS messaging spans by either key and
sees each one twice.

**Reversal action.** Make `messaging` (new only) the default, one line per
language; .NET: set the AWS option back to its default; Go with otelaws pinned
to v0.72.0: map `messaging.system` → the new key in `mapAttributes`.

**Alternatives.** New key only by default (r1): rejected by the owner (Q2,
2026-12-07).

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
departure. The v1.45 pool attributes are not added. The owner accepted these gaps
(Q3, 2026-12-07); the promotion trigger is in tasks.md.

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

**Choice** (owner, Q4, 2026-12-07). No helper view for `rpc.*.call.duration`. Go follows otelgrpc v0.73.0:
the 41 boundaries gRPC recommends (`0 … 100`) instead of v0.72.0's 14; .NET keeps
its instrumentation's advice (SM6 measures whether one exists: today the docs
record no .NET RPC metric, `overview.md` row ".NET gRPC metrics"); Python and
Node.js record no RPC metrics.

**Justification.** Buckets are advice; a view would fight the refinement
upstream adopted.

**Trade-offs (Go, B21).** Each RPC histogram series goes from 15 to 42 `le`
buckets, so about 2.6 times the stored series on a Prometheus-style backend
(17 → 44 with `_sum` and `_count`). The boundaries `0.075`, `0.75`, `2.5` and
`7.5` no longer exist, so an SLO query on one of those `le` values returns
nothing. While old and new pods run together, `sum by (le)` mixes two layouts
and quantiles are wrong. A66 judges the new series count.

**When it would be wrong.** A cross-language dashboard needs identical buckets.

**Reversal action.** One view per language with the chosen list; a Go
application can do the same with an SDK view.

**Alternatives.** Pin v1.43: rejected.

## SV-D7 — Go A43: record at DB span end, in its context; `ErrSkip` handled

**Choice.** All new code is local to `ext/otelsql` (no new core
`internal/exclog` API, so the ext module keeps building against the required
core tag, `ci.yml:89-108`; S-M3).

1. **Method side channel (S-M9, B1).** XSAM calls `SpanNameFormatter(ctx, method,
   query)` for every span before it knows whether the span records
   (`utils.go:133`), and passes only the name and the kind to `Start`;
   `AttributesGetter` runs for recording spans only (`:134-143`). So the
   helper's formatter (`names.spanName`) returns the method and the final name
   in one string (`"\x00" + method + "\x00" + name`), and the otelsql span layer
   cuts the prefix off before it delegates. The layer is always installed with
   the formatter (`Open` sets both), so the encoded name never reaches a
   sampler, a processor or an exporter (test). Statement spans are those with
   method `sql.conn.exec`, `sql.conn.query`, `sql.stmt.exec`, `sql.stmt.query`.
   *Corrected 2026-12-07: r2 used `WithAttributesGetter`, blind to unsampled
   spans.*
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
   `utils.go:42`). The `opname.go` meter wrapper drops XSAM's statement
   points (one exception: item 3 a2).
3. **`driver.ErrSkip` (X1, S-H1).** go-sql-driver/mysql v1.11.0 returns
   `driver.ErrSkip` from `ExecContext`/`QueryContext` when there are arguments
   and `interpolateParams` is false (`connection.go:448-450,507-509`); database/sql
   then retries through prepare + statement. Today `DisableErrSkip: true`
   (`sql.go:161`) hides the error from `RecordError` (`utils.go:53-55`), so the
   skipped attempt leaves an empty CLIENT span, and the r1 layer would have
   recorded a second point. So:

   > *Corrected 2026-12-08 (SM7, measured on MySQL 8.4):* items a and a2 are
   > replaced, and a3 no longer leaves a span. The driver checks the arguments
   > and the connection before it skips, so a filter hides those failures (no
   > span, no record). For driver `mysql` the `exec` / `query` span is pending, as
   > in item c, and starts with the call's start time when the driver has
   > answered, unless it returned `ErrSkip`. No DSN is parsed. The layer learns
   > of errors through XSAM's span error getter, because overriding `RecordError`
   > would put a helper frame first in the stack trace. `ErrSkip` is compared by
   > identity, as `database/sql` does.

   - a. **Predict and skip the span for MySQL, interpolation off (M1).** The
     helper sets XSAM's `SpanFilter` (`config.go:162`): for driver name `mysql`,
     when interpolation is off, it returns false for `sql.conn.exec` /
     `sql.conn.query` with `len(args) > 0`. The DSN is read as the driver reads
     it (`dsn.go:500-592`, `utils.go:92-102`), without a driver dependency:
     split at the **last** `/`, then at the first `?` after it, then on `&` and
     the first `=`; keys are not unescaped; the last `interpolateParams` wins; on
     for `1`, `true`, `TRUE`, `True`, off for `0`, `false`, `FALSE`, `False` or
     absent; any other value, or no `/`, means no filter (the driver rejects
     the DSN). *Corrected 2026-12-07: r2 used `net/url.ParseQuery` after the
     first `?` and only `=true`.* The fallback creates one `sql.stmt.exec` /
     `sql.stmt.query` span and one point.
   - a2. **A wrong prediction loses nothing.** The same predicate adds an internal
     marker through `WithInstrumentAttributesGetter`. The meter wrapper drops
     XSAM's statement points except one that has this marker and no
     `errSkipMarker` (`sql.go:251`, `opname.go:79-81`): the call ran without a
     span, so XSAM's own point is kept, rewritten as today.
   - a3. **With interpolation on the driver can still skip** (`connection.go`):
     more placeholders than arguments (`:359`), an argument type it cannot
     interpolate (`:420`), a statement over `maxAllowedPacket` (`:424`), fewer
     placeholders than arguments (`:439`). These attempts have a span;
     item b applies.
   - b. **Generic safety net.** `DisableErrSkip` becomes **false**, so XSAM
     calls `RecordError(ErrSkip)` then `SetStatus(Error, "")` (`utils.go:57-58`)
     for any other driver that returns it. The layer swallows a `RecordError`
     whose error `errors.Is(err, driver.ErrSkip)`, marks the span skipped,
     swallows the next `SetStatus(Error, …)`, and records no point at `End`.
     Such a span is still exported (no status, no exception): for drivers other
     than MySQL, and for MySQL in the cases of a3, this is a recorded residual
     (SV-D12 Go row; accepted by the owner, Q10, 2026-12-07).
   - c. **Error-only spans for prepare, rows and connect (S1).** With arguments
     and no interpolation the exec/query attempt is filtered (item a), and when
     the server then rejects the PREPARE (1064, 1146, 1054) `database/sql` returns
     that error at once (`sql.go` `execDC`, `queryDC`): `sql.conn.prepare` is the
     only place the failure is visible. So `OmitConnPrepare`, `OmitRows` and
     `OmitConnectorConnect` stay **false**, and the layer handles these three
     methods. Its `Start` starts no SDK span: it returns the caller's context
     unchanged and a pending span that keeps the start time and buffers the
     attributes XSAM sets (`IsRecording` is true, so XSAM sets them whatever the
     sampler would say).
     - *No error*: `End` discards it. No span, no point.
     - *First `RecordError`* (not `ErrSkip`): the layer starts the real CLIENT span
       through `exclog`, under the caller's context, with the saved start time and
       the buffered attributes, and forwards `RecordError` (type-only event and the
       correlated record, sampled or not), the status ERROR, the code attributes
       and `End`.

     | Method | Span name on error | Duration point on error |
     |---|---|---|
     | `sql.conn.prepare` | the statement's summary name (the formatter computes it for this method too) | one, in the span's context, as a failed statement |
     | `sql.rows` (a failed fetch) | `sql.rows`, as today | none: the statement already has its point (R5) |
     | `sql.connector.connect` | `sql.connector.connect`, as today | none (R5) |

     A successful explicit `db.Prepare` has no span (recorded). A failed fetch
     gives a second span for the call, next to the successful query span
     (recorded exception to SV12). `sql.conn.reset_session` stays omitted:
     `database/sql` acts only on `ErrBadConn` from it, by taking another
     connection, and never returns it to the caller as the statement's error.
4. **Guards.** Tests: capturing meter provider asserting the recording
   context's span id equals the DB span id for sampled and unsampled parents;
   **an unsampled remote parent gives exactly one point per statement** (B1); an
   SDK test with `trace_based` (sampled → exemplar on the DB span; unsampled →
   none, M7); a fake driver returning `ErrSkip` (no point, no record, span
   unmarked); a DSN table for the interpolation rule (`/` in the password, `=1`,
   repeated key); a forced wrong prediction (one point); real MySQL with a
   parameterized statement and no `interpolateParams` (one CLIENT span, one
   point), and with interpolation on and an a3 case; **real MySQL, one argument,
   no interpolation: `SELEC ?` (1064) and a `SELECT … WHERE id = ?` on a missing
   table (1146), each sampled and unsampled: one point and one record with the
   code, and one ERROR CLIENT span when sampled**; a successful prepare, fetch and
   connect export nothing extra; a fetch error (fake driver) and a refused port
   each give one ERROR span and one record, no point; a guard that fails if XSAM changes the order
   (span `End` before its deferred `recordMetric`, `conn.go:105-114`) or stops
   calling `RecordError` for unrecorded spans, or calls the formatter only for
   recording ones.
5. **Test infrastructure (M5).** The real-MySQL tests live in their own module,
   `go/ext/otelsql/mysqltest` (own `go.mod`, `replace` to the parent), because a
   test requirement in `ext/otelsql/go.mod` would raise the
   `github.com/go-sql-driver/mysql` version of every consumer that uses the driver
   at an older one (minimum version selection; r3 put it there). `go-tests` has no
   database today: it gains `depends_on: sql-mysql` and `SQL_TEST_MYSQL` /
   `SQL_TEST_REQUIRE`, and its command runs `ext/otelsql` and this module (today it
   runs the core and `ext/otelredis`); the CI Go job gains the same MySQL service
   and the module. The driver is MPL-2.0, approved by the owner for tests
   only, never shipped (Q11, 2026-12-07).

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
An error-only span is sampled at the error, after the driver call: the driver
cannot parent its own work to it.

**When it would be wrong.** XSAM adds its own `SpanFilter` needs, stops creating
statement spans, or releases PR 670.

**Reversal action.** Remove the layer, the filter and the drop rule (the prepare,
rows and connect spans come back on success too), set
`DisableErrSkip` back to true, bump XSAM to the PR 670 release; tests stay.

**Alternatives.** A driver wrapper below XSAM (every optional `database/sql`
interface mirrored; large). A span processor `OnEnd` (sampled spans only).
Waiting for PR 670: rejected by R13.

## SV-D8 — Python `[sql]` adds the DB-API driver instrumentations

> *Corrected 2026-12-08 (r10, measured in SM8 against PostgreSQL 17.11 and MySQL 8.4.11 with contrib
> 0.63b0 and 0.67b1; the text below is the reviewed one, these points replace it where they differ):*
> 1. **Item 4, the double-span spike.** Neither (a) nor (b) is kept. (a) The context variable does
>    cross SQLAlchemy's asyncio greenlets, but the queries of a new pool connection and the pre-ping fire
>    no cursor event (psycopg2: 4 and 1 driver calls; PyMySQL: 6 and 0), a `checkout` handler runs after
>    the ping, and a `before_cursor_execute` listener that raises leaves the variable set, which silences
>    every later driver call of that context. (b) The connection mark covers all of those and also hides
>    `engine.raw_connection()` statements, which nobody else reports. Built instead: SQLAlchemy's
>    `do_execute`, `do_executemany` and `do_execute_no_params` events mark **the cursor** when contrib
>    sqlalchemy started a span for that execution, and the pool events `connect`, `checkout` and
>    `reset` mark the connection **while it is inside the pool**. Public events, state on the objects, no context.
>    A suppressed call runs the driver's method directly, so no non-recording span is needed.
>    An engine SQLAlchemy's instrumentation does not trace has driver spans (B57).
> 2. **Item 3, the point.** dbapi's point is not forwarded. It catches `Exception` only, so a cancelled
>    `AsyncCursor.execute` is a **success** for it (measured: Unset span, a point without `error.type`),
>    and a histogram wrapper cannot tell that from a success inside an outer `except`. The helper
>    overrides the public `CursorTracer` methods, times the driver call itself and records on the same
>    histogram in the span's context; contrib gets a no-op meter. The `sys.exc_info()` read and the
>    0.63b0 gap ("no point with another database mode") are gone.
> 3. **Item 2, the factories.** contrib's psycopg and psycopg2 integrations change what the application
>    gets (measured on both versions): `connection_factory=RealDictConnection` returns tuples, a positional
>    `cursor_factory` raises `TypeError`, a `psycopg.Connection` subclass loses its own cursor class.
>    They also miss `conn.cursor(cursor_factory=RealDictCursor)` (psycopg2) and named cursors (psycopg).
>    The helper wraps the factories the connection ends up with. psycopg2 needs a subclass of the
>    connection class asked for (`isinstance` holds, `type(conn) is connection` does not).
> 4. **Item 2, private names.** The connection maps, `_DATABASE_SYSTEM` and the psycopg integration classes
>    are not used. Left: `_is_instrumented_by_opentelemetry` (written) and wrapt's `_self_wrapper`.
>    contrib's `uninstrument()` leaves `psycopg.Connection.connect` bound to that class, so a subclass then
>    connects as `psycopg.Connection`; the helper's own undo restores the original.
> 5. **Item 5.** `host`, `user` and `db` exist on a mysqlclient connection only in late 2.2 releases (not in
>    2.1.1 or 2.2.0): they are read from the arguments of `connect()`. A MySQL Unix socket is its path, no port.
> 6. **Text.** Not in the design: contrib writes `sql.Literal` values and the merged statement of
>    `execute_values` / `execute_batch` / `mogrify` into `db.query.text`. Literals are `?`; a `bytes`
>    statement has a summary and no text; `callproc` has `db.stored_procedure.name`, no text. *Corrected
>    2026-12-08 (r10.1):* only psycopg2's `mogrify` returns `bytes`. The `str` of the `mogrify` of PyMySQL,
>    mysqlclient 2.3 and `psycopg.ClientCursor`, and of `Composable.as_string()`, is written with its
>    values: nothing tells it from a statement the application wrote (documented).
> 7. **Row values** (owner ruling for Go, 2026-12-08, same meaning): PyMySQL and mysqlclient convert rows
>    inside `execute`. An exception that leaves their conversion functions is no database failure: Unset, a
>    successful point, no record (*r10.1:* when the server had answered the whole call, see the next note). Known by the function in the traceback, read in PyMySQL 1.0.2 / 1.2.4 and
>    mysqlclient 2.1.1 / 2.3.2; check it when either is raised. psycopg and psycopg2 convert at fetch.
> 8. A MySQL code is read from the driver's own `Error` classes only: `SystemExit(1)` gave `error.type=1`.
> 9. **Item 6.** The drivers are in `python/ci/test-drivers.txt`, not in `[dev]`: an extra is metadata of the
>    shipped wheel. `instrument_sql(engine=...)` instruments that engine and no driver.

> *Corrected 2026-12-08 (r10.1, independent review of SM8, every finding reproduced on both contrib ends):*
> 1. The row-value rule also holds through SQLAlchemy (H1), in one module for both paths
>    (`python/staffops_otel_helper/_row_values.py`). contrib sets the status in its own `handle_error`
>    listener, so the wrapped `set_status` applies the rule too. The fix found a third place:
>    SQLAlchemy's `psycopg_async` adapter fetches inside `execute`, and psycopg's `DataError` quotes the
>    value (`date too large (after year 10K): '10000-01-01'`). aiomysql, asyncmy and asyncpg: r10.2.
> 2. A rejected value is a **failure** when it stopped the call (M1, coordinator): `execute` still reading
>    the results of an earlier statement (PyMySQL; mysqlclient 2.1.1, not 2.3.2), and `executemany`. ERROR,
>    `_OTHER`, a failed point and one record with the type and the frames, without the exception's text.
> 3. Codes are read from the driver's own `Error` classes through SQLAlchemy too.
> 4. SQLAlchemy's MySQL dialects set the isolation level on a raw cursor (M2). The pool's `reset` event
>    covers the reset. Setting it after the checkout has an event before it and none after it
>    (`set_connection_execution_options`), so those two statements keep their driver spans (B57).
>    **Owner, 2026-12-08:** accepted and documented.
> 5. The public `uninstrument()` of contrib's instrumentors now runs the helper's restore (M4).
> 6. Warnings are keyed on driver, site and exception type, at most 64 types (M5). psycopg2 2.7 has no
>    `connection.info`: `get_dsn_parameters()` is read there (L1, unit test only).

> *Corrected 2026-12-08 (r10.2, re-review of SM8, reproduced on both contrib ends):*
> 1. r10.1 item 3 took the code from failed connects (N1): SQLAlchemy lets asyncpg's exception through
>    `connect()` (measured with 2.0.59, `28P01` became `_OTHER`), and a `handle_error` listener may replace
>    the driver's exception. A SQLSTATE is always read; MySQL's `args[0]` only from a driver error, the
>    exception or its `__cause__`.
> 2. The record of another failure printed a rejected value in its exception chain (N2). Such a link (cause,
>    context, member of a group) keeps its type and frames; its message, notes and a `SyntaxError`'s
>    source line go.
> 3. aiomysql, asyncmy and asyncpg follow the row-value rule through SQLAlchemy (N3). Cython writes
>    qualified function names, so the last segment is compared. `_do_get_result` of aiomysql and asyncmy
>    may send `SHOW WARNINGS`: driver, server and socket errors are never a conversion. Any other driver is not covered.
> 4. An `executemany` of the application's cursor class is a failure through SQLAlchemy too (N4).
> 5. StaticPool gives one connection to several users (N5): checkouts are counted, down on `reset`.
>    `checkin` fires once for two returns there, so it is not used. After a leaked StaticPool connection the
>    count can stay one too high, which gives the next pre-ping a span (accepted).
> 6. The lost record or point of a SQLAlchemy statement is a warning, once per process (N6).
> 7. A failed statement of an engine without a host in its URL had no address on its point (B60).

**Choice.**

1. **Packages.** `[sql]` adds `opentelemetry-instrumentation-dbapi`, `-pymysql`,
   `-mysqlclient`, `-psycopg`, `-psycopg2` with the lockstep bounds of
   `-sqlalchemy` (design D9.a). They do not install drivers.
2. **Wiring: one table row per driver (H2).** The helper calls
   `opentelemetry.instrumentation.dbapi.wrap_connect(…)` with the row's target,
   integration factory, system and connection-attribute map, the version,
   `tracer_provider` = the helper's wrapper (`_db_status.py:742-750`) and
   `meter_provider` = a helper meter wrapper (no driver instrumentor forwards
   `meter_provider`; `wrap_connect` accepts it) (H3):

   | Driver | Targets | Integration factory | System, map |
   |---|---|---|---|
   | PyMySQL | `pymysql.connect` | dbapi default | module `_DATABASE_SYSTEM`, `_CONNECTION_ATTRIBUTES` |
   | mysqlclient | `MySQLdb.connect` | dbapi default | the same, module level |
   | psycopg2 | `psycopg2.connect` | the module's `DatabaseApiIntegration` (wraps the caller's `cursor_factory`, returns the real connection) | `Psycopg2Instrumentor._DATABASE_SYSTEM`, `._CONNECTION_ATTRIBUTES` |
   | psycopg | `psycopg.connect`, `psycopg.Connection.connect` | the module's `DatabaseApiIntegration` | `PsycopgInstrumentor._…` |
   | psycopg async | `psycopg.AsyncConnection.connect` | `DatabaseApiAsyncIntegration` | the same |

   *Corrected 2026-12-07: r2 used the dbapi default for all drivers. That would
   have returned a proxy instead of the psycopg connection, lost `Composable`
   statements and left `AsyncConnection` uninstrumented.*

   **Private names used**, each looked up behind one guard (a missing name
   skips that driver and warns once) and pinned by a test on both contrib legs:
   `_CONNECTION_ATTRIBUTES` and `_DATABASE_SYSTEM` (module level or on the
   instrumentor class, as in the table; present in 0.63b0 and 0.67b1), the two
   psycopg integration classes, and `_is_instrumented_by_opentelemetry` and
   wrapt's `_self_wrapper` (next paragraph).

   **Already instrumented (M6).** The instrumentor flag alone misses a driver
   wrapped through `dbapi.wrap_connect` / `trace_integration`, and the helper's
   own wrapping does not set it. So:
   - *application first*: the helper walks the target's `__wrapped__` chain; a
     wrapt proxy whose `_self_wrapper.__module__` is
     `opentelemetry.instrumentation.dbapi`, or a set instrumentor flag, means
     "already instrumented": the helper skips the driver and warns once via
     `logging.getLogger("staffops_otel_helper.ext.sql")` with the `[OtelHelper]`
     prefix (S-H5, S-M11). A wrapt proxy of another tool does not count;
   - *helper first*: after wrapping, the helper sets the instrumentor
     singleton's `_is_instrumented_by_opentelemetry`, so a later `instrument()`
     warns and does nothing (`instrumentor.py`), and `uninstrument()` removes
     the helper's wrapper. A later direct `wrap_connect` by the application
     still doubles the spans (documented).
   Both orders are tested per driver.
3. **Duration (B2).** dbapi's own `db.client.operation.duration` is recorded in
   the driver span's context with attributes regardless of sampling
   (`dbapi/__init__.py:830-848,887-910`). The meter wrapper's histogram forwards
   each point to the helper's one histogram (`_sql_metrics._histogram`, scope
   `StaffOps.OtelHelper.Sql`, schema 1.45.0, buckets `0.001 … 10`), without
   `db.operation.name`, and with **the label set the SQLAlchemy path writes to the
   same histogram** (S5; `_sql_metrics.connection_attributes`, `_record`):
   `db.system.name`, `db.namespace`, `server.address`, `server.port` (integer); the
   legacy `db.system` and `db.name` by the database opt-in rule; on failure
   `error.type` = the driver code, else `_OTHER`, and `db.response.status_code` = the
   code when there is one. The wrapper builds them with that module's functions
   instead of copying dbapi's attributes. A test runs the same statement on the
   same server through raw PyMySQL / psycopg and through SQLAlchemy (explicit port
   in the URL), successful and failing, in each opt-in mode, and compares the two
   label sets. It returns a no-op instrument for `db.client.response.returned_rows`
   (owner, Q7, 2026-12-07).

   *The code at record time.* dbapi records in a `finally` block, before the
   exception leaves the span's `with` block, so `record_exception` has not run
   (review B2; r2 read the code from there). The review proposed deferring the
   point to span end. r3 instead reads `sys.exc_info()[1]` in the histogram's
   `record` when the attributes carry `error.type`: inside that `finally` it is
   the driver's exception. Measured 2026-12-07 with a copy of dbapi's
   `try`/`except`/`raise`/`finally` shape, sync and async, on CPython 3.10.22,
   3.12.8, 3.13.17 and 3.14.9: the same object each time. A success inside an
   outer `except` block sees the outer exception, so the `error.type` condition
   is required; the type name must also equal dbapi's value, else `_OTHER`.
   Deferral needs per-span state, and the API's `use_span` reports no exception
   for an unsampled span (`_db_status.py`, comment in `start_as_current_span`).
   Not run against the real contrib: SM8's first test, with sampled and
   unsampled failures on both legs; if it fails, defer to span end.
   No view keyed on scope names is needed (S-H3). On the 0.63b0 leg dbapi
   records only under `_report_new` (`:496`, `:840`), which the helper's
   `database/dup` default satisfies; with another database mode there is no
   point on that leg (documented); both legs tested.
4. **Double spans (M9).** Suppress the driver span when SQLAlchemy owns the
   call: (a) a context variable set in SQLAlchemy `before_cursor_execute` and
   cleared in `after_cursor_execute` / `handle_error`, and around the pool's
   pre-ping (a `checkout` handler that wraps `do_ping`); (b) a connection mark —
   SQLAlchemy's pool `connect` event receives the dbapi connection proxy and the
   helper records it in a `WeakSet`; the helper's `db_api_integration_factory`
   checks the mark (psycopg and psycopg2 have no connection proxy: the mark is on
   the real connection, read through `cursor.connection`). SM8 spikes both and keeps (b) if contextvars do not cross
   the asyncio engine's greenlet boundary. A suppressed driver call gets the
   shared non-recording span keeping the parent context (one module with
   scope-filter SF-D6.b, X2) and records no point.
5. **`server.address`.** The configured host (PyMySQL `conn.host`, mysqlclient
   `host`, psycopg `info.host`); a PostgreSQL Unix socket uses the helper's
   `<dir>/.s.PGSQL.<port>` form (`_sql_metrics.py:130-134`).
6. **Pins and test infra (S-H6).** SDK and contrib caps rise to include 0.67b1
   (SDK 1.46.x), lower leg kept, `ci/latest.txt` and `ci/lower.txt` updated.
   `python-tests` gains `depends_on` `sql-mysql` / `sql-postgres`
   (`testing/docker-compose.yml:105-135`); tests include a caller's
   `cursor_factory` (psycopg2, psycopg) and `AsyncConnection` (H2); the test image installs `gcc`,
   `pkg-config`, `default-libmysqlclient-dev` for mysqlclient; psycopg2 tests
   use `psycopg2-binary`, psycopg uses `psycopg[binary]`. Drivers are test-only:
   mysqlclient is GPL-2.0, psycopg/psycopg2 LGPL; the owner personally approved them
   for tests only, never shipped (Q11, 2026-12-07; `steering/licensing-clean-room.md`).

**Justification.** R12 names the official contrib DB-API instrumentations. The
span rules are tracer-provider based, so only the metric and the double-span
rule are new. Rewriting dbapi's point keeps its correct context and its
attributes on unsampled spans; recording at span end (r1) would lose them.

**Trade-offs.** The helper calls `wrap_connect` instead of the driver
instrumentors' `instrument()` (their factories and connection maps are
reused); five more contrib packages; the private names of item 2 under test. MariaDB servers report
`db.system.name=mysql` (accepted by the owner, Q7, 2026-12-07).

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
duplicate-key `INSERT` (1062), a **parameterized** statement with a syntax error
(1064; in Go the PREPARE fails, S1). Drivers: Go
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

> *Amended 2026-12-10 (SM11 phase 1, implementation choices; to be confirmed by the k8s01 run):*
> 1. **Variants, not languages.** Seven Jobs, service `mysql-probe-<variant>`: `go`, `python-pymysql`,
>    `python-mysqlclient`, `python-sqlalchemy`, `node`, `dotnet-mc26` (MySqlConnector 2.6.2) and `dotnet-mc30`
>    (3.0.0, the two versions the .NET suite runs). `expected.json` has one row per variant.
> 2. **Trace shape.** Each probe runs the five statements under a root span `mysql.probe`, one
>    `mysql.probe.step` span (attribute `probe.step`) per statement, connection opened inside the root, so a
>    connect or pre-ping span would be counted. The probes wait for TCP without the driver first.
> 3. **`server.port`.** The MySQL Service listens on 3307, not MySQL's default, so the port must be on every
>    span (semconv: conditionally required off the default port); the check wants `3307`.
> 4. **Name check.** The span name equals `db.query.summary` when that is set, and starts with the statement's
>    operation (`CREATE`, `INSERT`, `SELECT`; the 1064 statement is a `SELECT … GROUP BY BY`).
> 5. **Histogram.** `max_over_time` of the run instance's `_count`: three points without `error_type`, one
>    `1062`, one `1064`, each failure's `db_response_status_code` equal to it, no `db_operation_name`, scope
>    `StaffOps.OtelHelper.Sql` when Prometheus keeps `otel_scope_name`.
> 6. **Edge.** Service-graph series carry no run label: scoped by the client service name, as the demo's.
> 7. **Images.** Go: the probe is a command of the test-only module `go/ext/otelsql/mysqltest` (its `go.sum`
>    already pins go-sql-driver/mysql v1.11.0, MPL-2.0, tests only). Python: the demo's hashed lock plus
>    `testing/k8s/mysql/python/requirements-drivers.lock` (PyMySQL 1.2.4 with cryptography for
>    `caching_sha2_password`, mysqlclient 2.3.2 built against libmariadb; hashes from PyPI). Node.js: the
>    workspace image with its locked development dependency mysql2 3.24.6, no new lockfile. .NET: no
>    `packages.lock.json` (the driver version is a build argument), direct packages pinned exactly.
> 8. **Tempo budget.** `verify.py mysql` reads Tempo through `soakextras.TempoGuard` (sequential, at most 10
>    reads per minute, transport retries off): two reads per variant plus exemplar traces not yet cached.

> *Owner rulings 2026-12-10 (SM11 review: observability reviewer scores 9.0–10, every check passing on the live backends):*
> 1. **Exception event.** The `failure` row of the table above reads "type-only exception event"; the rule is **at most
>    one `exception` event, carrying `exception.type` only; none is allowed** (MySqlConnector 3.0 writes none, B39; Python
>    statement spans record none). `verify.py mysql` already checks it this way.
> 2. **.NET `server.port` type (fix).** MySqlConnector 2.x writes `net.peer.port` as text and `DbSpanRules` copied the text
>    to `server.port` (run sm11a: OTLP `stringValue` `"3307"`). It is now parsed to an int, a value outside 1–65535 dropped.
>    `verify.py mysql` reads the raw OTLP type of `server.port` and wants `intValue`; on the sm11a data mc26 now fails the
>    `span` cell, as it should, until an image with the fix runs.
> 3. **.NET DB failure record.** It now carries the span's `db.system.name`, `error.type` and `db.response.status_code`, as
>    Go, Python and Node.js do. Its severity text stays the .NET logger's `Error` (the others write `ERROR`, contract
>    design row "OTel log scope name"): a change of every .NET record, not done here; reported for a ruling.
> 4. **Legacy keys on the duration metric (gap, documented).** The legacy DB keys are guaranteed on spans only. On
>    `db.client.operation.duration`, Go and Python also write `db.system` and `db.name`, Node.js only `db.system`, .NET
>    neither (Prometheus series of the sm11a and sm11b runs). Per-language READMEs carry the note.
> 5. **Verify window.** The metric cells of a variant use a window that ends at least 150 s (one flush, one scrape and margin)
>    after its newest root span, and are BLOCKED ("verified too early") while `now` is not that far; the root search runs to
>    `now`. The sm11a rerun with this rule passes every edge cell in one pass.
> 6. **MySqlConnector 3.0 records with a code name only (B39).** An accepted, documented gap for 0.3.0; no change.

## SV-D10 — Node.js records the mysql2 duration itself

> *Corrected 2026-12-08 (r11, measured in SM9 against MySQL 8.4.11 and PostgreSQL 17.11 with mysql2 3.24.6,
> pg 8.23.1, instrumentation-mysql2 0.70.0 and instrumentation-pg 0.77.0; the text below is the reviewed one):*
> 1. **Place.** Not the naming wrapper of `providers.ts`: it sits under the core's and can see one no-op span
>    shared by every call. The point is recorded by the outermost wrapper (`duration.ts`), on an object of
>    the call; nothing is written to the span, and no label is read from it.
> 2. **"The pg rules" and SV8 differ on failures.** instrumentation-pg 0.77 records in the **caller's** context,
>    without `db.response.status_code`, with `error.type` in the callback form only (a failed promise query is
>    a successful point) and with the raw driver code (`ECONNREFUSED`). mysql2 follows SV8 and the contract set
>    (A55); on a success the two label sets are equal. pg is unchanged.
> 3. **Exemplars.** `@opentelemetry/sdk-metrics` 3.0 exports none; the span context of the point is tested with a
>    fake meter.
> 4. **Scope.** `StaffOps.OtelHelper.Sql`, schema URL 1.45.0, from the start (SV-D11), so SM14 does not restart the series.
> 5. **Upstream.** `~0.70.0` holds one release; 0.72.1 has the same code, without metrics. A duration histogram that a
>    later release creates is muted, and the test that upstream creates none fails at that bump.
> 6. **No span end, no point** (upstream, documented): the event form ends its span at the first row, and never when
>    there is no row or with values; nor does an `execute()` that throws before sending. A failure after the
>    first row of the event form is a success on the span and the point.
> 7. **Row values** (owner ruling for all languages, 2026-12-08). mysql2 hands a `typeCast` error to the query's
>    callback; it was an ERROR span and a record with the value. It is no failure in the callback, promise,
>    `execute` and pool forms (the rule: r11.1). The event form is an accepted gap (owner, 2026-12-08).

> *Owner, 2026-12-08, two rulings that extend this decision to pg:*
> - **R1.** The helper records pg's `db.client.operation.duration` itself, with the mysql2 mechanism, and mutes
>   upstream's: one point per ended query span, sampled or not, in the span's context, with `error.type` and
>   `db.response.status_code` on every failure (B62). This replaces "pg is unchanged" in r11 item 2.
> - **R2.** The row-value rule also covers pg type parsers that throw (B63). A patch of pg's row parsing is
>   allowed behind a version or shape gate: an unknown pg keeps today's behaviour, with one warning. The mysql2
>   event form stays a documented gap: `_patchQuery` is not patched.

> *Corrected 2026-12-08 (r11.1, independent review of SM9 and the two rulings; every finding reproduced):*
> 1. **A packet the driver cannot read was a success (H1).** mysql2 marks every exception of its row parser. A conversion
>    now needs evidence: a `SyntaxError` (`JSON.parse`), or, with `typeCast`, an error whose frames are in the row
>    parser and not in a packet reader. Without it the call is a failure, and when the text may be a value the
>    record has the type and the frames only, with Python's body.
> 2. **The mark moved.** 2.2.0 to 3.24.6: `_localStreamError` (L1; before 2.2.0 the driver does not catch the
>    error). From 3.25.0: `_rowError`, with the whole response read. Found by running 3.26.1. A version with
>    neither gives a failure without text and one warning.
> 3. **The connection (L2).** Before 3.25.0 it is closed only when no command waits; a waiting one reads leftover
>    packets. An error on such a connection is never a conversion.
> 4. **Later statements (L3).** Before 3.25.0 nothing tells whether a rejected value stopped them: in six runs on MySQL
>    8.4.11 (fast, slow and large results; a command waiting or not) all of them had run. Documented, not a failure.
> 5. **Pool and cluster queries (M1).** Upstream ended the span at the first OK packet, so a later statement's failure was
>    a success. A query with a callback now ends with it, through `_patchCallbackQuery`, no new patch (B65).
> 6. **Unix sockets (M3).** The path and no port, as Python, on the spans and points of both drivers (B64). Upstream's mysql2
>    attributes do not show the socket: `InstrumentationBase._wrap` is overridden to know the connection while
>    upstream's `query` or `execute` runs. `_patchQuery` is untouched and the event form keeps its gaps.
> 7. **pg (R2).** pg reports a type parser's error even when the server or the connection failed after it. Only what a
>    parser threw counts, and only when `ReadyForQuery` ended the query; otherwise a failure without text. The seams:
>    three methods of `Client.Query.prototype` and instrumentation-pg's `_getClientQueryPatch`. The gate is a
>    behaviour check on a query that is never sent, not a version list: it passes on 14 versions, 8.0.3 to 8.23.1.
>    The native client is not covered.

> *Corrected 2026-12-08 (r11.2, re-review of SM9; every finding reproduced or confirmed in the source):*
> 1. mysql2's own query timeout is made in the same file as the row parser (N1): with `typeCast` its record lost its
>    text and a version was wrongly called unmarked. The evidence is a frame of the `row` method, not of the file
>    (frames read on seven versions, 2.2.0 to 3.26.1).
> 2. A packet reader's error anywhere in the `cause` chain (16 levels, cycles read once) is no conversion, also under a
>    `SyntaxError`; nor is a stack that holds those of two errors (N2, N3). **Limit, accepted (coordinator):** a
>    `typeCast` that replaces the reader's error and keeps no trace of it gives a success; the
>    application's `typeCast` is never wrapped.
> 3. pg: a verdict belongs to one query and is read once (N4). A `Query.prototype` that cannot be patched gives
>    the warning, not an exception in the query (N5). *Corrected 2026-12-08 (last pass, P1 and P2, reproduced):*
>    instrumentation-pg writes its wrapper into the application's config object (`{ text, callback }`), and the helper
>    put that one back, so a reused or shared object ended another query's span. The application's function is
>    now restored around upstream's whole `query`, and a span that ended takes no exception or status. A `cause`
>    that is no `SyntaxError` and whose frames cannot be read is no evidence of a conversion.
> 4. pg (8.11.6 and newer, not 8.10.0) calls `Error.captureStackTrace` on the error of a promise query: a frozen error or a value that is no
>    object becomes pg's `TypeError`, a failure (N6). The three methods stay patched after `disable()`.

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

> *Corrected 2026-12-09 (r13.1, SM14 code review; owner rulings of 2026-12-09):*
> 1. Seam names. Item 2 below said the Go constant is in `version.go`: `ScopeName` and `Version` are in
>    `go/ext/{otelsql,otelredis,otelaws}/scope.go`, with `rescopedTracerProvider` / `rescopedMeterProvider`,
>    innermost under `dbTracerProvider` (`ext/otelsql/sql.go`), `sanitizingProvider` (`ext/otelredis/redis.go`)
>    and `errorSanitizingProvider` (`ext/otelaws/aws.go`). Item 1 said Node.js `db.ts` exports the
>    wrappers: they are in `nodejs/packages/otel-helper/src/internal/scope.ts`, re-exported by
>    `internal/contrib`. `Version` is the module's release line and equals the core version its `go.mod`
>    requires (the test's check).
> 2. A version text that is only build metadata (`+abc`) gives the .NET fallback, not an empty string;
>    Python treats a `None` or empty metadata version like missing metadata (empty, warned once).
> 3. **Owner rulings 2026-12-09:** (a) the .NET helper meter reports the package (informational)
>    version, confirmed; (b) the Python system metrics declare schema URL 1.45.0, confirmed; (c) losing
>    the library distinction by scope name (SQLAlchemy vs a raw driver, node-redis vs ioredis, botocore's
>    per-service tracer names) is accepted and documented, no per-library sub-scopes; the Go `Version`
>    constant and the Python `RENAMED_METRICS` key on both SQL scopes are accepted as proposed.
>
> *Amended 2026-12-09 (r13, SM14; measured on this branch: XSAM otelsql v0.44.0, redisotel v9.23.0,
> otelaws v0.73.0; Python contrib 0.63b0 and 0.67b1; Node.js instrumentation-pg, -mysql2, -redis,
> -ioredis, -aws-sdk at the workspace lock; .NET 1.21.0 contrib, Npgsql 10.0.3, MySqlConnector
> 2.6.2 and 3.0.0).* The choice below stands; r13 records how it is done.
>
> 1. **Where each language re-scopes.** The wrapper replaces the name and the version the upstream
>    code asks for and keeps everything else it passes (schema URL, attributes, options). It sits
>    closest to the real provider, so every other wrapper still sees upstream's request and the
>    global provider (and the scope filter of [`../scope-filter/`](../scope-filter/design.md))
>    sees the new name.
>    - Go: `dbTracerProvider` and `noDurationMeterProvider` (`ext/otelsql`; XSAM's meter and
>      `RegisterDBStatsMetrics` share it), `sanitizingProvider` and a meter wrapper passed to
>      `redisotel.InstrumentMetrics` (`ext/otelredis`; before r13 the pool metrics used the global
>      provider under redisotel's name), `errorSanitizingProvider` (`ext/otelaws`; otelaws has no
>      meter). Each module exports `ScopeName` and `Version`.
>    - Python: the tracer wrappers `_ErrorDescriptionDroppingTracerProvider` (Sql, or Redis with its
>      `redis` flag; also the raw drivers, which use the SQL wrapper) and `_AwsTracerProvider`; a
>      meter wrapper passed as `meter_provider=` to `SQLAlchemyInstrumentor` (the pool metric) and
>      `BotocoreInstrumentor` (its Bedrock `gen_ai` metrics; contrib redis creates no meter);
>      `_attach_engine` builds its tracer and meter through the same wrappers; the helper histogram
>      (`_sql_metrics.py`, also the raw-driver points). Module `_scope.py`.
>    - Node.js: once, in the core registry (`contrib.ts`), around the provider `setup()` binds, for
>      every child of `-sql`, `-redis` and `-aws`; `db.ts` exports the two wrappers.
>    - .NET: only the helper's own meter can be re-scoped (Q9 table below).
> 2. **Version source** (S-M5). Go: a `Version` const per ext module (`version.go`); a test keeps it
>    equal to the core version the module's `go.mod` requires, which the release raises with the
>    tag. Python: `importlib.metadata.version("staffops-otel-helper")`, PEP 440 spelling
>    (`0.3.0rc3`); a missing distribution (a vendored copy) gives an empty version, warned once.
>    Node.js: each package's `VERSION` (a test keeps it equal to `package.json`). .NET: the core
>    assembly's `AssemblyInformationalVersion` without build metadata (`0.3.0-rc.5`); r1–r12 said
>    "the assembly version", which reads `0.3.0.0` (`AssemblyName.Version`), not the package version.
> 3. **Schema URLs** (M3, M12). Helper-owned or rewritten: Go, Python, Node.js and .NET
>    `db.client.operation.duration` (1.45.0); the Node.js `-sql` and `-redis` meters, all of whose
>    synchronous instruments `dbMeterProvider` rewrites (1.45.0); the Python system-metrics meter,
>    all of whose instruments SM16 rewrites (1.45.0; SV-D13 r12 left this to SM14; name and version
>    stay upstream's, as SV11 names only the opt-in packages). Kept: every span; XSAM's and
>    redisotel's meters (no URL); the SQLAlchemy pool meter and the Bedrock meters (contrib's);
>    the Node.js `-aws` meter (upstream's). Each language has a test that no metric name has two
>    schema URLs under one scope name. *.NET:* `MeterOptions.TelemetrySchemaUrl`; measured 2026-12-09, the
>    1.21.0-beta.1 Prometheus exporter writes it as `otel_scope_schema_url` (OTLP not measured).
> 4. **Rules keyed on a scope.** Python `RENAMED_METRICS` (SV4): the SQL pair keys on
>    `StaffOps.OtelHelper.Sql` and also on contrib's name, which an application's own
>    `SQLAlchemyInstrumentor` keeps; the system-metrics pairs keep upstream's scope name (unchanged).
>    Node.js `RENAMED_SCOPES` (`metrics-endpoint.ts`): `StaffOps.OtelHelper.Sql` only, since only the
>    helper renames `db.client.connection.max`; an application's own pg instrumentation keeps the
>    `.max` name, which a pattern matches directly. Go has no rule keyed on an opt-in scope; .NET's
>    rules key on the native names, which do not change. A name an application may also use
>    (`@opentelemetry/instrumentation-pg`) no longer selects the helper's rename.
> 5. **Lost by the rename** (trade-off, documented): Python botocore's per-service tracer names
>    (`opentelemetry.instrumentation.botocore.sqs`) all become `StaffOps.OtelHelper.AWS`, each
>    keeping its extension's schema URL; the upstream version of every re-scoped scope (CHANGELOG
>    maps helper versions to upstream versions).
>
> **Scope-name table** (what SM13 documents; `—` none emitted):
>
> | Package | Go | Python | Node.js | .NET (Q9) |
> |---|---|---|---|---|
> | SQL spans | `StaffOps.OtelHelper.Sql` (was `github.com/XSAM/otelsql`) | `StaffOps.OtelHelper.Sql` (was `opentelemetry.instrumentation.sqlalchemy`, and per raw driver contrib's dbapi name) | `StaffOps.OtelHelper.Sql` (was `@opentelemetry/instrumentation-pg`, `-mysql2`) | `Npgsql`, `MySqlConnector`, `OpenTelemetry.Instrumentation.SqlClient` (native) |
> | SQL metrics | `StaffOps.OtelHelper.Sql`: the duration (1.45.0) and XSAM's `db.sql.*` (no URL; was XSAM's name) | `StaffOps.OtelHelper.Sql`: the duration (1.45.0; was `staffops_otel_helper.ext.sql`, no URL) and the pool metric (contrib's URL; was contrib's name) | `StaffOps.OtelHelper.Sql` (1.45.0): the duration and pg's pool metrics (were `@opentelemetry/instrumentation-pg`) | `StaffOps.OtelHelper.Sql` (the duration, 1.45.0); `Npgsql`, `MySqlConnector`, `OpenTelemetry.Instrumentation.SqlClient` (native) |
> | Redis | `StaffOps.OtelHelper.Redis`, spans and pool metrics (was `github.com/redis/go-redis/extra/redisotel`) | `StaffOps.OtelHelper.Redis`, spans (was `opentelemetry.instrumentation.redis`) | `StaffOps.OtelHelper.Redis`, spans (was `@opentelemetry/instrumentation-redis`, `-ioredis`) | `OpenTelemetry.Instrumentation.StackExchangeRedis` (native, spans only) |
> | AWS | `StaffOps.OtelHelper.AWS`, spans (was `go.opentelemetry.io/contrib/instrumentation/github.com/aws/aws-sdk-go-v2/otelaws`) | `StaffOps.OtelHelper.AWS`, spans and Bedrock metrics (was `opentelemetry.instrumentation.botocore[.<service>]`) | `StaffOps.OtelHelper.AWS`, spans and Bedrock metrics (was `@opentelemetry/instrumentation-aws-sdk`) | `AWSSDK.<Service>` (native, created by `AWSSDK.Core`) |
> | MongoDB | per mongodb-instrumentation | per mongodb-instrumentation | per mongodb-instrumentation | `MongoDB.Driver` (native; owner ruling) |
> | Not re-scoped anywhere | a driver or client the application instruments itself, outside the helper's functions, keeps upstream's name (Python: dbapi meters of drivers an application instrumented itself) ||||
>
> **Q9 table (.NET, documented exceptions).** The drivers and contrib packages create their own
> `ActivitySource` and `Meter`; re-creating their activities would change sampling and parenting
> (Q9). Version: the driver's or contrib's own.
>
> | Opt-in | Spans | Metrics |
> |---|---|---|
> | `StaffOps.OtelHelper.Sql` | `Npgsql`, `MySqlConnector`, `OpenTelemetry.Instrumentation.SqlClient` | helper `StaffOps.OtelHelper.Sql` (`db.client.operation.duration` of Npgsql and MySqlConnector); `Npgsql`, `MySqlConnector`, `OpenTelemetry.Instrumentation.SqlClient` |
> | `StaffOps.OtelHelper.Redis` | `OpenTelemetry.Instrumentation.StackExchangeRedis` | — |
> | `StaffOps.OtelHelper.AWS` | `AWSSDK.<Service>` (`AWSSDK.SQS`, `AWSSDK.SimpleNotificationService`, …) | — |
> | MongoDB (owner ruling) | `MongoDB.Driver` | per mongodb-instrumentation |
>
> **Scope-filter hand-off** (H4, X1): written as a dated note in
> [`../scope-filter/tasks.md`](../scope-filter/tasks.md); SM14 implements no SFT task.

**Choice.**

- Every tracer and meter provider the opt-ins pass upstream replaces the
  requested scope name by `StaffOps.OtelHelper.<Package>` and the version by the
  helper package version. Schema URL: **spans and untouched instruments keep
  the requested one** (XSAM declares none, contrib per opt-in mode; M12, S-M6);
  **every instrument the helper owns or rewrites declares 1.45.0** (M3): the
  SV-D7 histogram, Python `_sql_metrics` and the dbapi points forwarded to it
  (SV-D8), SV-D10, the Node.js pg duration and pool metrics of `dbMeterProvider`,
  .NET `DbOperationDuration`. *Corrected 2026-12-07: r2 kept the upstream URL on
  rewritten instruments, so `db.client.operation.duration` would have existed
  under `StaffOps.OtelHelper.Sql` with both 1.33.0 (dbapi) and 1.45.0
  (SQLAlchemy): two series that a backend without the schema label merges or
  rejects.* A test per package: one metric name has one schema URL.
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
2026-12-04). Keeping the upstream schema URL on spans and untouched instruments
avoids declaring v1.45 on keys the helper did not check.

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
| Go `ext/otelsql` | **Gap.** Spans at the driver-connection level, below `database/sql`'s `ErrBadConn` retry (a retry gives a second span); XSAM defaults emit `sql.rows`, `sql.conn.reset_session`, `sql.conn.prepare`, `sql.connector.connect`; the MySQL `ErrSkip` attempt span (SV-D7) | `sql.go:161`; A43 row (run `20261116t1812`: `sql.conn.query`, `sql.rows`, `reset_session`); `go-sql-driver/mysql` `connection.go:448-450,507-509` | `SpanOptions{OmitConnResetSession: true}` only; `sql.rows`, `sql.conn.prepare` and `sql.connector.connect` become error-only spans in the SV-D7 layer (3c), because their errors are recorded nowhere else; the pending MySQL span (SV-D7, *corrected 2026-12-08*); per-attempt spans and other drivers' skip spans stay gaps, accepted for 0.3.0 (owner, Q10, 2026-12-07; a `*sql.DB` wrapper is the promotion) |
| Python SQLAlchemy | one span per cursor execute expected; contrib may create connect spans | unmeasured | measure; suppress connect spans carrying `db.system.name` |
| Python DB-API | one span per `execute` / `executemany` / `callproc`; a cursor class that retries or calls itself has one; psycopg2 `execute_values` / `execute_batch` one per page; under SQLAlchemy, for pre-ping and for the queries of a new connection none | *measured 2026-12-08 (SM8)*: `python/tests/test_sm8_dbapi.py`, points and spans per driver and method, sampled and not | done in SM8 |
| Python redis | contrib wraps `execute_command`, redis-py retries inside it | unmeasured | measure with a forced connection error |
| Node.js pg | one span per query; `pg.connect` / `pg-pool.connect` spans | unmeasured | measure; suppress or document |
| Node.js mysql2, redis, ioredis | one span per query/command | unmeasured | measure (ioredis per-command retries) |
| .NET Npgsql, SqlClient, MySqlConnector | one activity per command; possible connection-open activities; SqlClient configurable retry may give per-attempt activities. The helper's own propagation-only activities in `DbOperationDuration.cs:139-143` are not exported and do not count | unmeasured | measure; drop extra activities in the sanitizing processor where the helper sees them |
| Go redisotel | one span per command if its hook wraps go-redis's retry loop; dial spans | unmeasured | measure with `MaxRetries` > 0 |
| .NET StackExchange.Redis | one activity per command | unmeasured | measure |

> *Measured 2026-12-09 (SM15, r14).* The table above is the plan; this is what one API call
> exports, in Docker against the compose services (`postgres:17.11-alpine`, `mysql:8.4.11`,
> `redis:7.4.12-alpine`, miniredis), under a sampled parent, before → after. "spans" counts the
> CLIENT spans, "failed" the ERROR ones; "rec" the failure records; "pts" the
> `db.client.operation.duration` points. Logs: the `SV12TABLE|` lines of the tests named.
>
> | Package | Call | Before (spans / failed / rec / pts) | After | Action |
> |---|---|---|---|---|
> | Go `ext/otelsql` | statement (new or pooled connection), MySQL with and without `interpolateParams`, PostgreSQL | 1 / 0 / 0 / 1 (SM7) | unchanged | verified: `OmitConnResetSession` (`sql.go:223`), error-only prepare, rows and connect spans (SM7). A failed fetch adds its `sql.rows` ERROR span (SV-D7 3c); a refused connect 1 / 1 / 1 / 0; a transaction has its begin and commit spans (separate API calls). `mysqltest/db_test.go` `TestOneSpanAndPointPerCall`, sampled and not |
> | Go redisotel | first call of a new connection | Redis 7.4 with a password: `connect CLIENT CLIENT SET` 4 / 1 / 0; miniredis: `connect HELLO CLIENT CLIENT SET` 5 / 2 / 0 | unchanged | none planned: **gap → Q15** |
> | Go redisotel | warm call; WRONGTYPE; `LOADING` then success (`MaxRetries: 1`); `LOADING` every attempt | 1 / 0 / 0; 1 / 1 / 1; 1 / 0 / 0; 1 / 1 / 1 | unchanged | none: the retry is inside the one span (redisotel's process hook wraps go-redis's retry loop) |
> | Go redisotel | refused server, `MaxRetries: 1` | `connect` ×10 + `GET`: 11 / 11 / 1 | unchanged | **gap → Q15** (`ext/otelredis/sm15_test.go`) |
> | Python SQLAlchemy | `engine.connect()` + `SELECT 1`, first and pooled connection (psycopg2, psycopg, PyMySQL, mysqlclient) | `connect SELECT` 2 / 0 / 0 / 1 | `SELECT` 1 / 0 / 0 / 1 | **applied**: the `connect` span is pending until the call fails (`_db_status.py` `_PendingConnect`, `_connect_on_error_only`) |
> | Python SQLAlchemy | refused connect | `connect` 1 / 1 / 1 / 0 (unsampled: 0 / 0 / 1 / 0) | unchanged | failure kept: span, `error.type`, `db.system.name`, type-only event, record in its context |
> | Python SQLAlchemy | failed statement | `connect SELECT …` 2 / 1 / 1 / 1 | 1 / 1 / 1 / 1 | as above |
> | Python SQLAlchemy | asyncio engine (asyncpg, aiomysql): success, then refused connect | (connect spans as sync) | `SELECT`, `connect` ERROR: 2 / 1 / 1 / 1 | as above |
> | Python redis | warm; WRONGTYPE; server closed the connection, retried (`Retry(NoBackoff(), 2)`); refused, two retries | 1 / 0 / 0; 1 / 1 / 1; 1 / 0 / 0; 1 / 1 / 1 | unchanged | none: contrib's span wraps `execute_command` and its retry; redis-py's handshake is not traced (`test_sm15_span_granularity.py`) |
> | Node.js pg | `client.connect()` | `pg.connect` 1 / 0 / 0 / 0 | 0 | **applied**: `pg.connect` and `pg-pool.connect` pending until they fail (`connect-spans.ts`) |
> | Node.js pg | `pool.query()` new connection; pooled; `pool.connect()` + query | 3 (`pg.connect pg-pool.connect SELECT`); 2; 2 — each 0 failed / 0 rec / 1 pt | 1 / 0 / 0 / 1 each | as above |
> | Node.js pg | `pool.query()` failed statement | 2 / 1 / 1 / 1 | 1 / 1 / 1 / 1 | as above |
> | Node.js pg | refused: `client.connect()`; `pool.query()`; `pool.connect(cb)`; unknown database | 1 / 1 / 1; 2 / 2 / 2; 2 / 2 / 2; 1 / 1 / 1 (`3D000`) | 1 / 1 / 1 each (`pg.connect`) | a pool connect failing with its `pg.connect`'s recorded text is that failure (one span, one record); another pool failure keeps its own span |
> | Node.js mysql2 | connection query (connects), failed, `execute()`, pool first and warm | 1 / 0 / 0 / 1; 1 / 1 / 1 / 1; 1 / 0 / 0 / 1; 1 / 0 / 0 / 1 | unchanged | none |
> | Node.js mysql2 | refused: `connection.query()`; `pool.query()` | 1 / 1 / 1 / 1; **0 / 0 / 0 / 0** | unchanged | **gap → Q17** (the pool failure has no span and no record, upstream) |
> | Node.js redis (node-redis) | `client.connect()`; GET; WRONGTYPE; server closed the connection, then GET; refused `connect()` | `connect` 1 / 0 / 0; 1 / 0 / 0; 1 / 1 / 1; `GET` 1 / 0 / 0; `connect` 1 / 1 / 1 | unchanged | none (the connect span is the explicit call's) |
> | Node.js ioredis | first call (lazy connect); GET; WRONGTYPE; server closed the connection, then GET; refused, `maxRetriesPerRequest: 2` | `connect HELLO CLIENT CLIENT INFO GET` 6 / 0 / 0; 1 / 0 / 0; 1 / 1 / 1; 6 (+ the other client's `CLIENT KILL`); `connect` ×7 in this run (one per reconnect attempt, timing-dependent) + one `GET` ERROR, 1 record | unchanged | **gap → Q16** (`otel-helper-redis/test/sm15.test.cjs`) |
> | .NET Npgsql 10.0.3 | first open + `SELECT 1`; pooled open + `SELECT 1` | `CONNECT otel_test SELECT` 2 / 0 / 0 / 1; 1 / 0 / 0 / 1 | 1 / 0 / 0 / 1 each | **applied**: a successful `CONNECT` is dropped in the sanitizing processor (`DbConnectSpans.cs`) |
> | .NET Npgsql | failed command; refused open; wrong password | 1 / 1 / 1 / 1; `CONNECT` 1 / 1 / 1 / 0; — | unchanged; wrong password `CONNECT` 1 / 1 / 1 / 0, `28P01` | failure kept |
> | .NET MySqlConnector 2.6.2 | open + `SELECT 1`, first and pooled | `Open SELECT` 2 / 0 / 0 / — each (the before run did not drain MySqlConnector's deferred points) | 1 / 0 / 0 / 1 each | **applied**: a successful `Open` is dropped (as Npgsql) |
> | .NET MySqlConnector | failed command; refused open; wrong password | `Open SELECT …` 2 / 1 / — / — (late record and point not flushed in the before run); `Open` 1 / 1 / 1 / 0; — | 1 / 1 / 1 / 1; unchanged; `Open` 1 / 1 / 1 / 0, `1045` | failure kept (3.0.0 leg: see tasks SM15) |
> | .NET StackExchange.Redis | GET; WRONGTYPE | 1 / 0 / 0; 1 / 0 / 0 (Unset: the documented gap) | unchanged | none |
> | .NET SqlClient | — | not measured: no SQL Server in the compose file, no SqlClient package in the test project | — | **Q18** |
>
> `db.client.operation.duration`: one point per statement call in every row measured (SV12's last
> bullet), none for a connect; the Go and Python unsampled legs too (Go `TestOneSpanAndPointPerCall`,
> Python `test_sm15_span_granularity.py` and `test_sm8_dbapi.py`). The rule never keys on an
> attribute: Python on the helper's SQLAlchemy tracer and the span name, Node.js on the tracer the
> helper binds to instrumentation-pg and the two names, .NET on the driver's source and its open
> activity; an application's own `connect` / `pg.connect` / `Open` span with `db.system.name` is
> exported (tests). A suppressed span had no child in any measurement; .NET keeps an open that has
> one, Python and Node.js parent a span started inside a pending connect to the caller. No state
> outlives a call (Python and Node.js: the pending object; .NET: a custom property on the open's
> own activity).

> *Owner rulings 2026-12-09 (Q15–Q19) and review round 1, applied the same day (r14.1).* Measured
> after the change, same setup, spans / failed / rec / pts:
>
> | Package | Call | Before (r14) | After (r14.1) | Ruling / finding |
> |---|---|---|---|---|
> | Go redisotel | first call, new connection | Redis 7.4 `connect CLIENT CLIENT SET` 4 / 1 / 0; miniredis 5 / 2 / 0 | `connect SET` 2 / 0 / 0 (both) | **Q15** (*round 3, 2026-12-10*): the handshake is held by the command it runs in (`deferred.go`, its `*call`, at most 16, only ended spans leave) and exported only when that command fails. The dial is exported as before: go-redis dials in its own goroutine with `context.Background()` (`internal/pool/pool.go` `queuedNewConn`, v9.23.0) and may deliver the connection to another waiting command, so no command owns it (review round 2, M1/M2; owner ruling 2026-12-10: dials exported always, tasks Q15) |
> | Go redisotel | first call fails (WRONGTYPE, miniredis) | — | `connect HELLO CLIENT CLIENT GET` 5 / 3 / 1 | Q15: the handshake exported with its errors; one record, the command's |
> | Go redisotel | refused, `MaxRetries: 1` | 11 / 11 / 1 | unchanged (the dials are not held) | — |
> | Go redisotel | background fill (`MinIdleConns`) and Pub/Sub dial, refused | — | an ERROR `connect`, no record, as before r14 | review M1 |
> | Go redisotel | two goroutines: A blocked, B ends first | — | A fails, B succeeds: A's `HELLO` exported, B's dropped; A succeeds, B fails: B's only | review M2 (`TestSV12ConnectionSpansBelongToTheirCommand`, `-race`) |
> | Node.js ioredis | new client + first GET; server closed the connection, then GET | 6 / 0 / 0; 7 (with the other client's `CLIENT KILL`) | `GET` 1 / 0 / 0; `CLIENT GET` 2 / 0 / 0 | **Q16**: connects ioredis makes itself and its own handshake commands (`HELLO`, `CLIENT`, `AUTH`, `INFO`, `SELECT`, `READONLY`; not a Cluster client's topology questions or `ASKING`) held per client (`connection-spans.ts`, at most 16) |
> | Node.js ioredis | new client, first command fails | — | `connect HELLO CLIENT CLIENT INFO GET` 6 / 1 / 1 | Q16 |
> | Node.js ioredis | explicit `client.connect()` (lazyConnect), then GET | — | `connect GET` 2 / 0 / 0 | the application's own connect keeps its span |
> | Node.js ioredis | wrong password, no command | — | `connect HELLO CLIENT CLIENT` 4 / 3 / 1 | a failure with a record is exported at once (never hidden) |
> | Node.js ioredis | refused, `maxRetriesPerRequest: 2` | 7 connects + GET, 1 failed, 1 rec | 3 connects + GET in this run, 1 / 1 (≤ 16 connects) | Q16 |
> | Node.js mysql2 | refused `pool.query()` promise / callback, `pool.execute()`: sampled; unsampled | 0 / 0 / 0 / 0 | 1 / 1 / 1 / 1; 0 / 0 / 1 / 1 | **Q17**: `pool-failures.ts`, the span through the tracer bound to instrumentation-mysql2 (name, `error.type=_OTHER`, `server.*`, `db.namespace`, statement, record, point) |
> | Node.js mysql2 | `pool.getConnection()` of the application, refused | 0 | 0 (not a query; documented) | Q17 covers the query path only |
> | Node.js pg | refused `pool.query()` unsampled | — | 0 spans, 1 record (`db.system.name=postgresql`), 0 pts | review L2 |
> | .NET SqlClient | — | not measured | not measured | **Q18**: a recorded gap (no SQL Server container; configurable retry and a failed `Open` unproved) |
> | Node.js pg | pool connect failing with its `pg.connect`'s text | 1 span, 1 record | unchanged | **Q19** accepted |
>
> Review: **M1** (.NET) the open is classified before the sanitizing rules run, so a rule that throws
> (and strips `db.query.text`) cannot make a command look like an open (test). **M2** (.NET,
> measured): exemplars recorded while a dropped open is `Activity.Current` name a span that is never
> exported — MySqlConnector `db.client.connections.pending_requests`, `.wait_time`, `.create_time`
> (every open: the pool is checked inside `Open`), Npgsql `db.client.operation.npgsql.bytes_read` / `.bytes_written`
> and `System.Net.NameResolution` `dns.lookup.duration` (first open). Keeping every open an
> exemplar names would keep every MySqlConnector open, so this is the **documented effect** (gap,
> not a fix; **owner ruling Q20, 2026-12-09: accepted as a documented known effect**): such an exemplar opens no span; the helper's `db.client.operation.duration` exemplars
> and the call's log records name exported spans (test). **L1** a `pg.connect` stands for its pool
> connect only once its span exists; **L3** a failure after a pending span ended is reported once;
> **L4** a span started inside a connect that then fails is its sibling (the caller's child; with
> no caller, a root of its own trace), Python and Node.js; **L5** (.NET) a child that ends after its
> open finds it dropped (a parent id never exported; neither driver starts one); **L6** the Go
> refused-dial test no longer pins the dial count. *(Round 3, 2026-12-10.)* Go: the held spans belong to the
> command, not the client (no state outlives the command, so `Close` has nothing to release).
> Node.js ioredis: an unended held span is never dropped from the buffer (only the oldest ended one
> leaves); the first queued command to end decides for the connection work they share. Node.js
> mysql2: a missing upstream `mysql2` definition is reported once; `PoolCluster` queries are not
> covered (as `getConnection()`).

**Justification.** Owner ruling; extra CLIENT spans with `db.system.name`
inflate service-graph database edges and span metrics.

**Trade-offs.** Hidden row-fetch and connect time when they succeed. The rule for
every language: suppressing a span must not lose a failure (SM15 tests a failing
connect and fetch for each package before it suppresses anything).

**When it would be wrong.** A consumer diagnoses pool problems from connect spans.

**Reversal action.** Re-enable the upstream option per language.

**Alternatives.** Accept upstream granularity: rejected by the owner ruling.

## SV-D13 — Other core-emitted keys (R10)

> *Amended 2026-12-09 (r12, SM16; owner rulings of 2026-12-09).* The Python paragraph of r4–r11
> is replaced below. Its "name renames: views in the helper (name-only, safe)" was wrong: a view
> cannot change the unit, so `system.swap.usage` (bytes in a `pages` unit) would have kept a wrong
> Prometheus suffix, and the attribute keys of the same metrics moved in v1.45 too. Its reversal
> action ("remove the views") went with it. Measured against contrib system-metrics 0.63b0 and
> 0.67b1 (the two ends of the supported range, identical apart from formatting), psutil 7.2.2, and
> the semconv v1.45.0 model files `system/metrics.yaml`, `process/metrics.yaml`,
> `cpython/metrics.yaml`, the `cpu`, `disk`, `network`, `process` and `system` registries and their
> `deprecated/` files.

**Choice.** SM16 inventories, per language, every semconv key and metric the
core (not the opt-ins) emits, with its v1.45 status.

### Python system metrics (`SystemMetricsInstrumentor`, `instrumentation.py`)

The helper passes upstream's instrumentor a thin meter-provider wrapper
(`_system_metrics.py`). The wrapper returns the global provider's meter for the
same scope, and each instrument upstream creates through it is created under the
v1.45 name and unit, with a callback that rewrites the attribute keys and values
of every observation. Only the instruments of that instrumentor go through it:
an application's own metric of the same name is untouched. The scope stays
upstream's (`opentelemetry.instrumentation.system_metrics`, its version, schema
URL `https://opentelemetry.io/schemas/1.11.0`): the wrapper does not change the
schema URL, which now names an older version than the names; SM14 owns scope
names and schema URLs.

**Names and units** (owner ruling 1). The first three are v1.45 renames; the
other four were never in semconv under the upstream name, and the v1.45 metric
is an exact equivalent. `system.swap.usage` values are bytes (psutil
`swap_memory()`: "used swap memory in bytes"), so its unit becomes `By`.

| Upstream (unit) | v1.45 (unit) | Old Prometheus name | New Prometheus name |
|---|---|---|---|
| `system.network.connections` (`connections`) | `system.network.connection.count` (`{connection}`) | `system_network_connections` | `system_network_connection_count` |
| `system.network.packets` (`packets`) | `system.network.packet.count` (`{packet}`) | `system_network_packets_total` | `system_network_packet_count_total` |
| `process.open_file_descriptor.count` (none) | `process.unix.file_descriptor.count` (`{file_descriptor}`) | `process_open_file_descriptor_count` | `process_unix_file_descriptor_count` |
| `system.network.dropped_packets` (`packets`) | `system.network.packet.dropped` (`{packet}`) | `system_network_dropped_packets_total` | `system_network_packet_dropped_total` |
| `system.disk.time` (`s`) | `system.disk.operation_time` (`s`) | `system_disk_time_seconds_total` | `system_disk_operation_time_seconds_total` |
| `system.swap.utilization` (`1`) | `system.paging.utilization` (`1`) | `system_swap_utilization_ratio` | `system_paging_utilization_ratio` |
| `system.swap.usage` (`pages`) | `system.paging.usage` (`By`) | `system_swap_usage_pages` | `system_paging_usage_bytes` |

**Attribute keys and values** (owner ruling 2), on every observation of the
helper's instrumentor:

| Metrics (v1.45 names) | Upstream key → v1.45 key | Values |
|---|---|---|
| `system.cpu.time`, `system.cpu.utilization` | `state` → `cpu.mode`; `cpu` → `cpu.logical_number` | `irq` → `interrupt`; `cpu.logical_number` = upstream's `cpu` − 1 (0-based) |
| `system.memory.usage`, `system.memory.utilization` | `state` → `system.memory.state` | kept (`used`, `free`, `cached`; Q12) |
| `system.paging.usage`, `system.paging.utilization` | `state` → `system.paging.state` | kept (`used`, `free`) |
| `system.disk.io`, `system.disk.operations`, `system.disk.operation_time` | `device` → `system.device.name`; `direction` → `disk.io.direction` | kept |
| `system.network.packet.count` | `device` → `system.device.name` (the v1.45 key of this metric, not `network.interface.name`); `direction` → `network.io.direction` | kept |
| `system.network.packet.dropped`, `system.network.errors`, `system.network.io` | `device` → `network.interface.name`; `direction` → `network.io.direction` | kept |
| `system.network.connection.count` | `protocol` → `network.transport`; `state` → `network.connection.state`; `family` and `type` dropped | the eleven psutil TCP states → v1.45 values (below); counts of observations that become equal are summed |
| `process.cpu.time` | `type` → `cpu.mode` | kept (`user`, `system`) |
| `process.context_switches` | `type` → `process.context_switch.type` | kept |
| `process.disk.io` | `direction` → `disk.io.direction` | kept |

Decisions taken in SM16 (the owner rulings left them open):

1. **`cpu.logical_number`.** Upstream writes `cpu` = the psutil index + 1 (`_get_system_cpu_time`,
   `_get_system_cpu_utilization`, 0.63b0 and 0.67b1). The wrapper writes `cpu.logical_number` =
   that value − 1, so 0-based as v1.45 asks ("in the range [0..n-1]"). The key changes anyway, so
   the shift breaks nothing more. Only a positive integer is converted; any other value keeps the
   `cpu` key as upstream wrote it, and a `cpu.logical_number` upstream already wrote is kept.
2. **`family` and the socket `type`.** Dropped. `type` repeats `network.transport` (psutil's
   default `inet` kind lists TCP and UDP only, which upstream maps from the socket type); `family`
   (IPv4 / IPv6) has no key on `system.network.connection.count` in v1.45, and its Prometheus value
   depends on the Python version (`10` on 3.11+, `AddressFamily.AF_INET6` on 3.10, an `IntEnum`'s
   `str()`). An asynchronous instrument keeps one value per attribute set, so the counts of
   connections that differ only in those keys are summed; without the sum the IPv4 count would
   be lost behind the IPv6 one.
3. **Connection states.** `ESTABLISHED`, `SYN_SENT`, `SYN_RECV`, `FIN_WAIT1`, `FIN_WAIT2`,
   `TIME_WAIT`, `CLOSE`, `CLOSE_WAIT`, `LAST_ACK`, `LISTEN`, `CLOSING` map one to one to
   `established`, `syn_sent`, `syn_received`, `fin_wait_1`, `fin_wait_2`, `time_wait`, `closed`,
   `close_wait`, `last_ack`, `listen`, `closing`. The platform states with no v1.45 value
   (`DELETE_TCB`, `IDLE`, `BOUND`) are written as psutil gives them. *(r12.1, coordinator after the
   independent review, 2026-12-09)* psutil's `NONE` (every UDP socket) writes no
   `network.connection.state`: the v1.45 states are TCP states (was `NONE` in r12).
4. **Other upstream keys.** *(r12.1, coordinator, 2026-12-09)* `cpython.gc.*` lose upstream's extra
   `generation` text label; `cpython.gc.generation` stays (upstream: "remove this a few releases
   after 1.40.0"; the owner breaks consumers once). Were `cpython.gc.generation` missing, `generation`
   would be renamed to it. An attribute key the tables do not name passes through.
5. **Instrument kind.** *(r12.1)* `system.paging.usage` is created as an observable UpDownCounter, as
   v1.45 defines it (upstream: a Gauge); `/metrics` is unchanged (`system_paging_usage_bytes`, type
   `gauge`, measured).

**Disabled metrics.** `RENAMED_METRICS` (`metrics.py`) lists each upstream and
v1.45 name pair in the system-metrics scope: a pattern that matches either name
adds a drop view for the other, in that scope only, and the unscoped view of the
pattern itself drops the name it matches. Every view the helper registers is a
drop view and an application cannot add one to the helper's provider, so no
other stream can bring a dropped metric back. A pattern with `*` behaves the
same; an upper-case pattern still matches nothing (A21).

**`OTEL_PYTHON_SYSTEM_METRICS_EXCLUDED_METRICS`.** Upstream matches its globs
against its configuration keys only (`system.network.dropped.packets`,
`process.open_file_descriptor.count`). The helper builds the configuration
itself from upstream's `_DEFAULT_CONFIG` and drops a key when a pattern matches
the key, the name upstream creates for it, or its v1.45 name, with upstream's
`fnmatch`. On macOS upstream has no connection metric (psutil issue 1219); the
helper's configuration inherits that. When the module has no `_DEFAULT_CONFIG`
dictionary (a future contrib), the helper lets upstream build its own, warned
once: names and keys are still rewritten, but the `process.runtime.*` metrics
may come back.

**`process.runtime.<implementation>.*`** (owner ruling 3): not created by
default. Replacements, all emitted by the same instrumentor:

| Removed | Use |
|---|---|
| `process.runtime.cpython.memory` (`type=rss`, `vms`) | `process.memory.usage` (RSS), `process.memory.virtual` (VMS) |
| `process.runtime.cpython.cpu_time` | `process.cpu.time` (`cpu.mode`) |
| `process.runtime.cpython.thread_count` | `process.thread.count` |
| `process.runtime.cpython.context_switches` | `process.context_switches` (`process.context_switch.type`) |
| `process.runtime.cpython.cpu.utilization` | `process.cpu.utilization` (divided by the CPU count; the old one was not) |
| `process.runtime.cpython.gc_count` (unit `By`, label `count`) | `cpython.gc.collections` (`cpython.gc.generation`): the closest, not the same measure. `gc_count` was `gc.get_count()`, the current allocation count per generation since its last collection; `cpython.gc.collections` counts collections (*r12.1*) |

There is no helper switch to turn them back on (decision of SM16: a switch is a
new env var or option, so a contract change). An application that needs them
instruments `SystemMetricsInstrumentor` itself before `setup_telemetry()`, with
its own `config`; it then gets every system metric under upstream's names, keys
and units.

**An application that instruments it first.** `SystemMetricsInstrumentor` is a
singleton, and `cls()` runs `__init__` again on the running instance: up to r11
`setup_telemetry()` reset that application's `config` and `labels`. The helper
now leaves an instrumented instance alone and warns once per process that its
metrics keep upstream's names and attributes. Setup called twice does nothing
the second time (lifecycle rule); after `shutdown_telemetry()` the helper
uninstruments, so the next setup builds the instrumentor again with the wrapper.

**Failures.** The rewrite never raises into the SDK's collection: an
observation it cannot rewrite is passed on unchanged and logged once per
metric and exception type (helper logger, WARNING); the wrapper holds no state
between collections (the connection sum lives in one callback call). *(r12.1)* A
callback that is not a function (a generator object, which the SDK drives with
`send`) cannot be wrapped: its observations keep upstream's keys, warned once per
metric.

### Python HTTP client spans (owner ruling 4)

contrib httpx and requests write `network.peer.address` = the URL's host and
`network.peer.port` = its explicit port on every client span (source of 0.63b0
and 0.67b1). v1.45 defines
`network.peer.address` as the peer's address (an IP or a socket path), not a
host name. The helper passes both instrumentors a tracer-provider wrapper
(`_http_peer.py`) that removes both keys from the start attributes unless the
host is an IP literal (`ipaddress.ip_address`, IPv6 with or without brackets and
zone). `server.address` keeps the host name. Only spans of the helper's
instrumentation: `HTTPXClientInstrumentor.instrument_client(client)` called by
the application, and an application's own spans, keep upstream's keys.

### Documented, not changed (Python and .NET)

- .NET `dotnet.gc.heap.generation`: the runtime's `System.Runtime` meter writes
  the label `gc.heap.generation` where v1.45 says `dotnet.gc.heap.generation`;
  the fix belongs to dotnet/runtime.
- .NET thread pool, `System.Diagnostics.DiagnosticSource` 11.0.0 (required by
  OpenTelemetry 1.21): `dotnet.thread_pool.thread.count` and
  `dotnet.thread_pool.queue.length` are ObservableUpDownCounters (they were
  ObservableCounters), as v1.45 defines them (`updowncounter`). The helper keeps
  upstream's type, so their Prometheus names lose `_total`:
  `dotnet_thread_pool_thread_count`, `dotnet_thread_pool_queue_length`, type
  `gauge` (measured 2026-12-09, one scrape of a `net10.0` process on the helper of
  this branch; `dotnet.thread_pool.work_item.count` stays a counter) (B70).
- Python `system.thread_count`: `threading.active_count()` of the process, not
  system-wide, and not in semconv; kept.
- Python units without braces on metrics that v1.45 did not rename
  (`system.disk.operations` `operations`, `system.network.errors` `errors`;
  `process.context_switches` and `process.thread.count` without a unit). The
  Prometheus names are unchanged by those units (the exporter adds no suffix a
  name already ends with), so the units are left.
- Python `system.memory.usage` stays a Gauge (v1.45: UpDownCounter): it is not
  renamed, so the wrapper does not create it differently (*r12.1*; the renamed
  `system.paging.usage` is an UpDownCounter, decision 5).
- Python `server.port` is absent on httpx and requests client spans when the URL
  has no explicit port (contrib writes the URL's port only).
- HTTP method `QUERY` is recorded as `_OTHER`: Go, the .NET server metric, and
  Python at the lower end of its contrib range.
- Python writes `user_agent.synthetic.type` by default (contrib ASGI); not
  changed here.
- Short `exception.type` names (the class name without its module or namespace)
  on application log records in Python and .NET, and on the .NET
  `dotnet.exceptions` label (`error.type`); v1.45 asks for the fully qualified name.
- Python scope schema URLs: `opentelemetry.instrumentation.system_metrics` says
  1.11.0, the HTTP instrumentations 1.11.0 or 1.21.0 by version. Not changed
  here (SM14).

### Other languages

- Go and .NET runtime metrics: unchanged between v1.43 and v1.45 (registry
  diff); inventoried for completeness. The .NET thread-pool type change above
  is DiagnosticSource's, not semconv's.
- Python gRPC SERVER spans: `net.peer.ip`, `net.peer.port`, `net.peer.name` and
  `rpc.user_agent` (M7), handled by the SV-D3 rule in SM4. Node.js gRPC writes
  none of them at the pinned 0.300.0 (checked in source 2026-12-07, against the
  finding); its non-semconv `grpc.error_name` / `grpc.error_message` are listed
  in the inventory.
- Go HTTP and runtime: SV-D14 and SV-D15 (contrib v0.73.0). HTTP keys are
  unchanged in semconv itself; what Go emits is not.

**Justification.** R10 says "any core-emitted semconv keys"; the owner wants the
migration complete (coordinator, 2026-12-05; rulings of 2026-12-09).

**Trade-offs.** Every Python system-metric dashboard and alert changes (B17,
B66–B69); the wrapper depends on upstream creating each instrument through the
meter it is given, and on upstream's 1-based `cpu` (both checked at 0.63b0 and
0.67b1, unit-tested on both CI legs).

**When it would be wrong.** A consumer's dashboards depend on the old Python
system-metric names and 0.3.0 cannot change them; or upstream starts writing the
v1.45 names itself (then the rename tables match nothing and upstream's output
passes through, which is the goal).

**Reversal action.** Instrument `SystemMetricsInstrumentor` with no
`meter_provider` and no `config` (one branch in `configure_instrumentations`),
remove the system-metric pairs from `RENAMED_METRICS`, and drop the
`tracer_provider` of the httpx and requests instrumentors.

**Alternatives.** Out-of-scope rows: rejected (owner intent). Views: rejected
(r12; cannot change the unit, and a renaming view next to a drop view leaves the
renamed stream). Dropping the deprecated memory states: rejected by the owner
(Q12). Re-recording the memory metrics to add `available`: out of proportion.
A helper switch for `process.runtime.*`: rejected (a contract change).

## SV-D14 — Go HTTP on otelhttp v0.73.0: keep the contract, delete what upstream now does

Paths below are in `instrumentation/net/http/otelhttp` at contrib v0.73.0
unless they start with `go/`.

**Choice.**

1. **Client span name (A58).** Upstream's default is now the same rule (the
   method upper-cased if it is one of the nine standard ones, else `HTTP`;
   `internal/semconv/util.go` `httpMethodSpanName`). `httpClientSpanName` and its
   `WithSpanNameFormatter` option are deleted; the A58 tests stay and run against
   the upstream default.
2. **`error.type` (A56, A40).**
   - *Client metric*: upstream now records the status code, with the A56
     condition (≥ 400 or < 100; `client.go` `MetricOptions`, `statusErrorType`).
     `clientErrorTypeTransport` and `clientLabelerScope`'s Labeler copy are
     deleted; a small wrapper stays for `CloseIdleConnections`, which upstream
     still does not forward. One documented promise ends: upstream appends its
     value **after** the Labeler's and the last one wins, so an application's
     `error.type` in the client Labeler no longer wins on a failed status.
     Other Labeler keys still work, also when added during the request: with the
     copy they did not reach that request's metric (B35, *r5*).
   - *Transport errors*: unchanged (Go type name on span and metric).
   - *Server*: upstream still writes no `error.type`, so the A40 handler
     stays. Its status tracking mirrors upstream's `RespWriterWrapper`, which now
     also sees `ReadFrom` (`io.Copy`) and marks the implicit 200 at the first
     `Write`, also when that write returns `0, err` (`resp_writer_wrapper.go`
     `Write`, `readFrom`). The helper's `ReadFrom` hook does the same (S4): if no
     header was written, it copies the first 512 bytes through its own hooked
     `Write` (`io.Copy` from an `io.LimitReader`, a destination without `ReadFrom`),
     returns on an error or a shorter source, and only then calls the underlying
     `ReadFrom`; with the header written it calls `ReadFrom` directly. An empty
     source writes nothing and leaves the status open. Test: `Content-Length: 3`, a
     longer source through `io.Copy` (the write fails), then `WriteHeader(500)`:
     status 200 and no `error.type`, as upstream. Flush
     needs no change: httpsnoop v1.1.0 sends `FlushError` through the `Flush`
     hook. The "`ReadFrom` is not seen" texts change.
3. **`url.query` on server spans: every value redacted** (Q14, owner, 2026-12-07).
   v0.72.0 recorded no
   query. v0.73.0 sets `url.query` at span start (`server.go`
   `RequestTraceAttrs`) and redacts five names only: `X-Amz-Signature`,
   `X-Amz-Credential`, `X-Amz-Security-Token`, `sig`, `X-Goog-Signature`. Five of
   the ten contract names (D1 "URL query redaction", A28, A30) would leak:
   `Signature`, `AWSAccessKeyId`, `access_token`, `X-Goog-Credential`,
   `GoogleAccessId`; so would any unlisted secret (`token`, an OAuth `code`),
   which Go spans never carried before.
   - `NewHTTPHandler` passes a new tracer-provider wrapper
     (`otelhttp.WithTracerProvider`). Its `Start` rebuilds the start options (as
     `ext/otelaws/aws.go` `errorSanitizingTracer.Start` does) with `url.query`
     rewritten: split on `&` only; each part becomes `name=REDACTED`, or
     `REDACTED` as a whole (S2) when it has no `=`, when the value is empty or only
     `=` characters (a bare or base64 token: `c2VjcmV0LXRva2Vu=`), or when the text
     before the first `=` is not `[A-Za-z0-9._~%\[\]-]{1,64}` (so a `;` or `?`, as in
     `a;secretvalue=1`, always hides the part). `flag=` therefore loses its name.
     *Corrected 2026-12-07 (r5):* that rule allows `%`, so `token%3Dsecret=1`, which a
     client that encodes its query twice sends, was exported as the name
     `token%3Dsecret`. A name is now also hidden, as a whole part, when its
     percent-encoding is malformed or when the decoded name holds `=`, `&`, `;`, `?`, `#`
     or `%` (a `%` left after decoding is a further encoding, `token%253Dsecret=1`).
     What this guarantees is that **no parameter value** reaches a span; a service
     that uses a secret as a well-formed parameter *name* with a value still
     exports that name. *Added 2026-12-07 (r5.1):* the text of a panic is not covered
     either: the SDK writes it in the span's exception event, and an error that quotes the
     URL takes the query there (as before v0.73.0; a separate task). *Corrected 2026-12-09 (contract task A68):* the helper now recovers, keeps the type on the span and writes the text to a correlated record. **Size:** the result
     has at most 2048 bytes (`maxServerQuery`), cut only between two parts, with one last
     `REDACTED` for the rest, which is not read. Each part gives at least nine bytes, so
     this bounds the work too. Client `url.full` is not bounded *(corrected 2026-12-09, contract task A69: it is, at the same 2048 bytes, in every language)*: the application chooses
     the URL, and it was the same before (measured: 1 MB of `sig=&` gives 2.7 MB, by
     otelhttp's own redaction). Rewriting before the SDK's `Start` means samplers
     and processors never see the raw text either; adding a second attribute
     would not give that.
   - **The provider is chosen before the headers are extracted.** At the
     wrapper's `Start` the context already holds the *extracted remote* parent,
     whose `TracerProvider()` is the no-op provider (the A67 defect,
     `trace/noop.go`): reusing `redactingProvider` as committed would drop the
     server span of every request with a `traceparent`, and taking the global
     provider there would ignore a local SDK parent with its own provider. So the
     outer handler that A67 adds around otelhttp (`contextParentHandler`,
     `go/parentprovider.go`) does the choice. *Checked 2026-12-07 against A67's
     shape (implemented, in final review, not committed):* its rule is "use the
     parent's provider unless the parent has no real provider (a no-op one)", so a
     span of another implementation keeps its own provider. *(Corrected 2026-12-07,
     r4.1: r4 quoted the first rule, "unless it is an SDK span".)* Today the handler changes the
     request only when the context holds a valid span whose provider is a no-op one,
     replacing it by `globalProviderSpan`, and its comment says that
     `WithTracerProvider` cannot do this job because the tracer sees the context
     after extraction. That holds for a tracer that decides by itself, so SM17
     extends the handler: for **every** request it stores
     `parentProvider(trace.SpanFromContext(r.Context()))` under a private context
     key, which survives the extraction, and the wrapper's `Start` reads it (without
     the key: the global provider). Its `MultipartForm` copy-back then runs for
     every request; `globalProviderSpan` is no longer needed, since otelhttp does
     not look at the parent's provider when `WithTracerProvider` is set; the comment
     is rewritten. A67's tests (remote-only parent, local SDK parent of another
     provider, a `traceparent` over an SDK parent) stay green unchanged.
   - It returns the SDK span itself, so `ReadOnlySpan` assertions hold.
   - **Client `url.full`** keeps `redactingSpan` and the ten names, because the
     upstream list is shorter. Upstream runs first and also treats `;` and `?`
     as separators for its five names: `x=1;sig=a` becomes `x=1;sig=REDACTED` in
     Go, while the other languages keep it (stricter, accepted). The empty
     status description (A37) stays: upstream still writes `err.Error()`.
4. **Opt-in metrics (A30).** The body sizes are now created only when
   `OTEL_GO_X_HTTP_METRICS_OPTIN` lists them **at construction**
   (`handler.go` `configure`, `transport.go` `applyConfig`, `internal/x/x.go`), so
   `OTEL_HELPER_HTTP_OPT_IN_METRICS=true` alone would record nothing.

   **Order (S3), per metric name**: the code option (`WithHTTPOptInMetrics`, on or
   off, for all names) > the user's `OTEL_GO_X_HTTP_METRICS_OPTIN`, for the names it
   lists > `OTEL_HELPER_HTTP_OPT_IN_METRICS`, for all names > off. So a user who
   lists only `http.server.request.body.size` gets that metric with the helper
   switch unset or `false`. *(r3 dropped it: the view ignored the variable.)*
   - ~~The helper reads the user's value **once, before its first write**, and keeps
     it, so a second `Setup` does not take its own additions for the user's.~~
     *Corrected 2026-12-07 (r5.1):* the helper writes its additions between the entries
     `otelhelper-added` and `otelhelper-end`, and the user's value is what is outside them.
     That holds for a second `Setup`, for a name the application appends later, and for a
     helper in a child process that inherits the variable (its explicit `false` works).
     otelhttp compares whole entries with metric names, so the two mean nothing to it
     (tested). A child that uses otelhttp **without** the helper records the inherited
     names: remove the variable from its environment.
   - When the helper switch turns metrics on, it adds
     `http.server.request.body.size`, `http.server.response.body.size`,
     `http.client.request.body.size` and the new `http.client.active_requests` to the
     variable, once per process, keeping the user's entries. `Setup` does it for
     the resolved option; `NewHTTPHandler` / `NewHTTPTransport` do it when no `Setup`
     has run and `OTEL_HELPER_HTTP_OPT_IN_METRICS` is true (a package-level client).
   - The view (`go/metrics.go` `httpOptInMetricsView`) drops the names the order
     leaves off, instead of all or none.
   - `WithHTTPOptInMetrics(true)` in code after the helper built a handler or
     transport warns once: those record only the names the variable already listed.
   - **Applications that call otelhttp directly** (documented): upstream reads the
     variable each time a handler or transport is constructed. One built before
     `Setup` sees only what the user set; the helper cannot see that and does not
     warn. Build it after `Setup`, or set the variable in the environment.
   The INFO line "has no `http.server.active_requests` instrument" stays true.
5. **Metric attributes: follow upstream, add nothing back.**
   `http.server.request.duration` loses `server.address` / `server.port` (no
   `WithServerName`); `http.client.request.duration` loses `url.scheme` and
   always has `server.port`. The helper does not set
   `OTEL_GO_X_HTTP_METRIC_ATTRIBUTES_OPTIN`; a user who sets it gets the key back.
6. **Types.** `otelhttp.Transport` is no longer exported; the helper already
   returns `http.RoundTripper`.

**Where Go stands next to the other languages afterwards** (Python, Node.js,
.NET from `parity/README.md`, `overview.md` and the SR10 allowlist; SM17 re-reads
the metric labels from the demo):

| Item | Go v0.73.0 + helper | Python | Node.js | .NET |
|---|---|---|---|---|
| Client span name | `{method}` | same | same (an extension method stays raw) | same |
| Server `url.query` | names; every value `REDACTED` (a part that may hide a secret in its name: `REDACTED` as a whole) | ten names redacted, other values kept | as Python | every value `Redacted` (upstream text) |
| Client `url.full` | ten names; `;` also separates for five of them | ten names | ten names | `?*` |
| Server duration `server.address` / `.port` | none (new: now equal) | none | none | none |
| Server and client duration `network.protocol.name` | `http` (Go only) | none | none | none |
| Client duration `url.scheme` | none (new difference with .NET and `fetch`) | none | `fetch` yes, `node:http` no | yes |
| Client duration `server.port`, default port | always (new) | unmeasured | unmeasured | unmeasured |
| Opt-in metrics with the switch on | body sizes (server both, client request) and client active requests | server active requests and body sizes | none | server active requests, client connection metrics |

**Justification.** Owner ruling Q13. Upstream now implements A56 and A58, so the
helper's copies would only drift. `server.address` on a server metric is Opt-In
in semconv because the client controls `Host`; `url.scheme` on client metrics is
Opt-In and `server.port` Required (`docs/http/http-metrics.md` v1.45.0:88-89,
581-587): the new set is the conformant one. Redacting every server query value
is the only rule under which no parameter value can reach a span, whatever the
parameter is called; .NET already does it (owner decision O3), the owner chose it
for Go (Q14), and `url.query` stays present, as semconv
requires when a query was received (`http-spans.md:545`).

**Trade-offs.** Go `url.query` shows which parameters came, not their values, and
differs from Python and Node.js (accepted by the owner, Q14). The helper writes a process environment
variable (precedent: Python `_semconv.py:94`); child processes inherit it, and in
a cgo program `setenv` can race with C code reading the environment, so it
happens once, at start-up. The variable is experimental upstream and may be
renamed (parity cases guard it).

**When it would be wrong.** The owner wants searchable query values; a consumer's
dashboards need `server_address` on Go server metrics; upstream replaces the
experimental variable.

**Reversal action.** `url.query` with values: call `redactQuery` (the ten names)
in the wrapper instead, one line; or drop the attribute there. Whole item: pin
`otelhttp` to v0.72.0, restore `go/httpclient.go` and the `WithSpanNameFormatter`
option from git, and remove the server wrapper and the environment write.

**Alternatives.** Rely on upstream's five names: rejected (leaks five contract
names). The ten names, as Python and Node.js: rejected by the owner (Q14); it
would start exporting unlisted inbound secrets from services that export none
today. A span processor rewriting `url.query`:
rejected (samplers see the raw value first). Ask users to set
`OTEL_GO_X_HTTP_METRICS_OPTIN` too: rejected (breaks the A30 switch). Record the
body sizes in the helper: rejected (principle 7).

## SV-D15 — Go: escape hatches v0.73.0 removes are reported, not rebuilt

**Choice.** Two switches stop working in Go:

- `OTEL_SEMCONV_STABILITY_OPT_IN` tokens `rpc/old` and `rpc/dup` for gRPC
  (`rpc.server.duration` / `rpc.client.duration` in ms, `rpc.system`,
  `rpc.service`). `rpc` and `rpc/dup` keep their meaning for `ext/otelaws`.
- `OTEL_GO_X_DEPRECATED_RUNTIME_METRICS=true`: 13 `process.runtime.go.*` metrics
  and `runtime.uptime`. They were already off by default in v0.72.0 (the flag's
  default is false), so only users of the variable lose them. Successors:
  `goroutines` → `go.goroutine.count`; `mem.heap_*` → `go.memory.used` and
  `go.memory.allocated` (different split); `gc.count` → `go.memory.gc.cycles`,
  opt-in through `OTEL_GO_X_RUNTIME_METRICS_OPTIN`, which the helper leaves to
  the user; `gc.pause_ns` → none that the helper wires (upstream's
  `go.memory.gc.pause.duration` needs its `Producer`); `cgo.calls`, `lookups`,
  `live_objects`, `uptime` → none.

`Setup` writes one diagnostics line per process, naming the variable only: WARN
for `rpc/old` and for a true `OTEL_GO_X_DEPRECATED_RUNTIME_METRICS`, INFO for
`rpc/dup` (still valid for AWS). The default `go.*` metrics keep names and
attributes: v0.73.0 observes `go.memory.used` per detailed class and hides that
attribute through the SDK's default-attribute advice (`runtime.go`,
`metricx.WithDefaultAttributes`). SM17 asserts that the exported `go.memory.used`
still has only `go.memory.type`, with the helper's views installed.

**Justification.** Principle 8: a migration setting that silently does nothing
is a silent loss. Rebuilding removed pre-stable metrics would keep alive names
semconv dropped.

**Trade-offs.** A fleet-wide `rpc/dup` adds one INFO line per Go start.

**When it would be wrong.** A 0.2.0 user cannot move dashboards in one step.

**Reversal action.** Pin `otelgrpc` (with SV-D3's reversal) or `runtime` to
v0.72.0, where the switches work, and remove the line.

**Alternatives.** Silence, documentation only: rejected (principle 8).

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
| B3 | gRPC spans gain `rpc.status_code`, `rpc.system.name` (*r7.1* Python: the status the server ended the call with, so `UNKNOWN` where `rpc.grpc.status_code` is 0 because the handler raised; SERVER spans also `network.peer.address`, `network.peer.port`, `user_agent.original`; failure records too); `rpc` mode removes the legacy keys and makes `rpc.method` fully qualified | Python, Node.js | `{span.rpc.grpc.status_code=5}` | `{span.rpc.status_code="NOT_FOUND"}` (all four) |
| B4 | RPC metric label `rpc_response_status_code` → `rpc_status_code` (*r6:* not .NET, which has no RPC metric). Go: `rpc/old` and `rpc/dup` no longer bring back `rpc.server.duration` / `rpc.client.duration` (ms) or the old span keys (SV-D15) | Go, .NET (per SM6) | `…{rpc_response_status_code=…}` | `…{rpc_status_code=…}` |
| B5 | AWS spans gain `messaging.system.name` (`aws.sqs`, `aws.sns`); `messaging.system` by the SV-D3 rule | Go, Python, Node.js, .NET | `{span.messaging.system="aws_sqs"}` | `{span.messaging.system.name="aws.sqs"}` |
| B6 | .NET AWS on `V1_45_0`, *measured (r6)*: `SQS.SendMessage` / `SNS.Publish` CLIENT → PRODUCER; SQS and SNS spans gain `messaging.destination.name`, `.operation.name`, `.operation.type`, `.message.id`, `.batch.message_count`, `aws.sns.topic.arn`, SQS `server.address` / `server.port`; `aws.queue_url` → `aws.sqs.queue.url`; `http.status_code` → `http.response.status_code` (absent without a response); DynamoDB gains `db.system.name`; the tokens `rpc` and `rpc/dup` now act on AWS spans | .NET | `{kind=client && name="SQS.SendMessage"}`; `{span.aws.queue_url=~".+"}`; `{span.http.status_code=404}` | `{kind=producer && name="SQS.SendMessage"}`; `{span.aws.sqs.queue.url=~".+"}`; `{span.http.response.status_code=404}` |
| B7 | Pool `db.client.connection.max` → `.limit` | Node.js, .NET | `db_client_connection_max` | `db_client_connection_limit` |
| B8 | Python SQLAlchemy pool metric follows the installed contrib (*r7*: every engine, and the attributes): `db.client.connections.usage` {`pool.name`, `state`} < 0.67b0, `db.client.connection.count` {`db.client.connection.pool.name`, `db.client.connection.state`} ≥ 0.67b0; a disabled-metrics pattern on either name drops it | Python | `db_client_connections_usage_connections{state="used"}` | `db_client_connection_count{db_client_connection_state="used"}` |
| B9 | Go SQL exemplars name the DB CLIENT span; value = span duration; *(r9, measured)* the metric moves to the scope `StaffOps.OtelHelper.Sql` (schema URL 1.45.0), so its series restart where the scope is a label | Go | `db_client_operation_duration_seconds_count{otel_scope_name="github.com/XSAM/otelsql"}` | `…{otel_scope_name="StaffOps.OtelHelper.Sql"}`; exemplar opens the query |
| B10 | Python raw driver statements produce CLIENT spans and points; drivers the app instrumented itself are left alone (warned) | Python | — | `db_system_name="mysql"` series |
| B11 | Node.js mysql2 duration histogram (*r11, measured*: scope `StaffOps.OtelHelper.Sql`; `error.type` and `db.response.status_code` on a failure) | Node.js | — | new series: `db_client_operation_duration_seconds_count{db_system_name="mysql"}`. Queries without a `db_system_name` filter now include MySQL |
| B12 | Demo apps write `messaging.system.name` | demo | `span.messaging.system` | `span.messaging.system.name` |
| B13 | Opt-in scope names `StaffOps.OtelHelper.Sql` / `.Redis` / `.AWS`; Python helper meter renamed (*r13:* per language B72–B77) | Go, Python, Node.js; .NET per Q9 | `otel_scope_name="github.com/XSAM/otelsql"` etc. | `otel_scope_name="StaffOps.OtelHelper.Sql"` |
| B14 | Fewer DB CLIENT spans per call (row, connect, prepare, reset, skip, pre-ping); Go keeps the row, connect and prepare spans when they fail. *(r9, measured, Go)* one `QueryRow` with an argument: MySQL 5 → 1, PostgreSQL 3 → 1, SQLite 2 → 1 spans | per SM15 | span counts per `db.system.name` drop | one per call |
| B15 | Go `console` exporters (otel v1.48.0), *measured 2026-12-07 (r5)*: attributes as `{"key":value}`; on the resource and metric points one object instead of a list; log `Body` a plain value; other field order. The stdout log fallback does not change | Go | `{"Key":"s","Value":{"Type":"STRING","Value":"x"}}`; `"Body":{"Type":"STRING","Value":"hello"}` | `{"s":"x"}`; `"Body":"hello"` |
| B16 | Go MySQL: no span for the skipped `ErrSkip` attempt *(r9: with `interpolateParams` on too)*; a prepare span only when it fails, named by the statement summary, with a duration point *(r9, measured: every driver; a MySQL statement with arguments that the server rejected had **no** point, so error ratios rise to their real value)* | Go | `sql.conn.exec` + `sql.conn.prepare` + `sql.stmt.exec` | `sql.stmt.exec` only |
| B17 | Python system metrics renamed (`system.network.connection.count`, `process.unix.file_descriptor.count`, …); *(r12)* the full list, the labels and the removed metrics: B66–B68 | Python | old names | v1.45 names |
| B18 | .NET requires OpenTelemetry ≥ 1.21 (NU1605 for apps pinning 1.20.x) and `System.Diagnostics.DiagnosticSource` ≥ 11.0.0, also on net10.0 (NU1605 for apps pinning 10.x); Go consumers move to otel v1.48.0, contrib v0.73.0, grpc v1.85.0 and, with `ext/otelaws`, aws-sdk-go-v2 v1.49.0 (SV-D1); Go floor 1.26.0 unchanged | .NET, Go | — | — |
| B19 | `http.server.request.duration` loses `server.address` and `server.port` | Go | `…{server_address="shop.example"}` | `service_name`, `http_route` |
| B20 | `http.client.request.duration` loses `url.scheme` and gains `server.port` for default ports (80, 443); `server.address` / `server.port` (spans too) follow a `Host` the caller overrides; `error.type` = status code now wins over one in the client Labeler | Go | `…{url_scheme="https"}`; `…{server_port=""}` | `…{server_port="443"}` |
| B21 | RPC duration buckets 14 → 41: no `le` 0.075, 0.75, 2.5, 7.5; about 2.6 times the series per RPC histogram (SV-D6) | Go | `…_bucket{le="0.75"}` | `…_bucket{le="0.8"}` |
| B22 | Server spans from `NewHTTPHandler` gain `url.query`, parameter names only: every value is `REDACTED`, at most 2048 bytes (SV-D14). Spans of an application's own otelhttp handler: B27 | Go | — | `{span.url.query=~".*page=.*"}` |
| B23 | AWS spans gain `aws.sns.topic.arn` (SNS publish) and `db.operation.name` (DynamoDB) | Go | — | new keys |
| B24 | `error.type` of a single-error `errors.Join` is the inner error's type (and, *r5*, `exception.type` of the failure record) | Go | `error.type="*errors.joinError"` | the inner type |
| B25 | `OTEL_GO_X_DEPRECATED_RUNTIME_METRICS` removed: no `process.runtime.go.*` / `runtime.uptime` (off by default since v0.72.0) | Go | `process_runtime_go_goroutines` | `go_goroutine_count` |
| B26 | `/metrics` scope labels: `otel_scope_version` 0.73.0 on the contrib scopes, so their series restart; `otel_scope_schema_url` 1.45.0 on `otelgrpc` (was 1.43.0; read in the source) and `runtime` (was empty; measured). *Corrected 2026-12-07 (r5): the `otelhttp` scope has no schema URL, before or after* | Go | matchers on those labels | new values |
| B27 | **Applications that call `otelhttp` directly, and `NewHTTPHandler` of every helper version before this one (0.2.x, 0.3.0 up to rc.3) built with otelhttp ≥ v0.73.0, for example because another module raised it** *(second case added 2026-12-07, r5.1; reproduced)*. **Possible secret exposure**: their server spans gain `url.query` with only five parameter names redacted (`X-Amz-Signature`, `X-Amz-Credential`, `X-Amz-Security-Token`, `sig`, `X-Goog-Signature`); any other value (`access_token`, `token`, `code`) is exported. Also: `otelhttp.Transport` no longer exists (compile error), and their client spans are renamed | Go | `*otelhttp.Transport`; `{name="HTTP GET"}` | `http.RoundTripper`; `{name="GET"}`; use `NewHTTPHandler`, or remove `url.query` in the Collector |
| B28 | `go.opentelemetry.io/otel/log/global` left the log API module for a deprecated module with one planned release: an application that imports it does not build until `go mod tidy` adds it | Go | `global.SetLoggerProvider` | `otel.SetLoggerProvider`, `otel.GetLoggerProvider` |
| B29 | With the HTTP opt-in metrics on: a new metric `http.client.active_requests` (series per method, `server.address`, `server.port`) | Go | — | `OTEL_HELPER_DISABLED_METRICS=http.client.active_requests` removes it |
| B30 | Responses sent with `io.Copy` (`ReadFrom`): `http.response.body.size` (span, and metric when on) now counts the copied bytes, and the status is the 200 sent with the first byte, where a later ignored `WriteHeader(500)` used to be recorded with its `error.type` | Go | sizes of 0 or too low | real sizes |
| B31 | **Upgrade Go before .NET.** .NET sends `traceparent` flags `03` (sampled) or `02`; Go otel ≤ v1.41.0 (Go helper 0.2.x, any Go service pinned there) rejects `03` and starts a new trace, directly behind .NET or further down the same trace | .NET → Go | a trace that ends at the Go service | Go helper 0.3.0, or otel ≥ v1.42.0, in every Go service the trace reaches. *(r7)* The same holds for traces started by Python, on every supported SDK and since the released helper 0.2.0: not new in 0.3.0, so far undocumented |
| B32 | Providers start in `StartingAsync`, so telemetry of other services' `StartingAsync` is exported (it was lost); *measured (r6)*: `MeterProvider.ForceFlush(timeout)` returns `false` at its timeout and cancels the request, where it waited for the answer and returned `true` | .NET | — | — |
| B33 | `/metrics`, *measured (r6)*: of two series with the same name and labels one is written, with a warning (both were, and a scraper rejects the response); *(r6.1)* **a metric whose name is a sample of another one is left out** (histogram `aa.hist`, counter `aa.hist.sum`), with a warning; no `# UNIT` line when the name does not end in the unit; array and map labels as JSON and `byte[]` as Base64, so those series restart; the order of the labels in a line | .NET | `{ids="System.Int32[]"}` | `{ids="[1,2]"}` |
| B34 | *(r5)* `/metrics`: attribute keys that collide once sanitized (`a.b`, `a_b`) are joined in the order of the original keys, not sorted by value, on data points and `target_info` | Go; Python (SM4); Node.js with SM5 (.NET already does) | `a.b="y"`, `a_b="x"`: `{a_b="x;y"}` | `{a_b="y;x"}` |
| B35 | *(r5)* Attributes added to the client Labeler while the request runs reach that request's `http.client.request.duration` (the helper no longer copies the Labeler at the start): new labels, so possibly more series | Go | — | — |
| B36 | *(r5)* Go consumers move to `prometheus/client_golang` v1.25.0 | Go | — | — |
| B37 | *(r6)* MySqlConnector 2.6: `error.type` is the MySQL error number (owner, Q6), on the span and on `db.client.operation.duration`; `db.response.status_code` on the span is text, not an integer; a failed connection (the driver's 1042) and 2000–2999 are `_OTHER` without a status code *(r6.1)*; a driver command timeout is `timeout` without a status code (was the class and `-1`) | .NET | `{error_type="MySqlConnector.MySqlException"}` | `{error_type="1146"}` |
| B38 | *(r6)* HTTP-shaped gRPC server spans (no upstream gRPC key) gain `rpc.status_code` and `rpc.system.name`; *(r6.1)* so do the spans of unknown methods and services that gRPC answered, in both modes (`UNIMPLEMENTED`; not a 401, a CORS preflight or a 500 of a middleware), which become ERROR with `error.type` when the key is on; a query that tells gRPC from HTTP by the absence of `rpc.*` changes | .NET | — | `{span.rpc.status_code="NOT_FOUND"}` |
| B39 | *(r6, corrected r6.1)* MySqlConnector **3.0**, when the application moves to it: no `exception` event and no `db.statement`. The correlated ADR-014 record stays, written from the status description: the message for a driver error, only the code name (`NoSuchTable`) for a server error, no stack trace. The same for 2.6 with `OTEL_SEMCONV_STABILITY_OPT_IN=database`, where a driver error also gives only a code name (`CommandTimeoutExpired`, or `None`). The helper supports 2.6 and 3.0 | .NET | `exception.stacktrace` and the server text in the `StaffOps.OtelHelper.Database` record | log the exception where it is caught |
| B40 | *(r6)* `OpenTelemetry.Instrumentation.AWS` 1.21: the context goes into a copy of the message attributes; after a send `request.MessageAttributes` is another instance, and the application's dictionary is not changed *(read in the sources)* | .NET | code that reads the injected `traceparent` from its own dictionary | `request.MessageAttributes` |
| B41 | *(r6)* Upstream changes the helper passes through, *read in the changelogs, not measured*: a span status description is cut at `OTEL_SPAN_ATTRIBUTE_VALUE_LENGTH_LIMIT`; `OTEL_DIAGNOSTICS.json` writes rolling `otel-dotnet-*.log` files; the console exporter writes arrays as nested JSON and `byte[]` as Base64 | .NET | — | — |
| B42 | *(r7)* SQS and SNS spans: `messaging.url` → `aws.sqs.queue.url`, `messaging.destination` → `messaging.destination.name` (new on SQS), `messaging.destination_kind` is gone; *(r7.1)* SQS `aws.queue_url` → `aws.sqs.queue.url`; every AWS span `http.status_code` → `http.response.status_code`; in every mode (SV-D4) | Python | `{span.messaging.destination="orders"}`; `{span.http.status_code=404}` | `{span.messaging.destination.name="orders"}`; `{span.http.response.status_code=404}` |
| B43 | *(r7)* SDK 1.46: a span with `OTEL_SPAN_ATTRIBUTE_COUNT_LIMIT` attributes (128) drops **new** keys, not the oldest; on a full span the keys written at its end (`error.type`, `rpc.status_code`) are lost, the status and the record are not | Python | — | raise the limit |
| B44 | *(r7)* SDK 1.46: the first ERROR description stays; a later ERROR, bare or not, no longer replaces it. A description the application set on its own span survives `traced` / `record_failure`, which cleared it | Python | — | do not set one |
| B45 | *(r7)* SDK 1.46 baggage: a space goes out as `%20` (was `+`), `+` is no longer read as a space (`a b` from Python ≤ 1.45 arrives as `a+b`), keys are not encoded or decoded (an invalid token is left out, warned), every `baggage` header is read | Python → Python | — | upgrade the receivers last, or avoid spaces |
| B46 | *(r7)* contrib 0.67: an exception after the response started (a broken stream after a 200) gives `error.type` = the class name, on the span and as a label of `http.server.request.duration` (new series) | Python | `{error_type=""}` | `{error_type="ValueError"}` |
| B47 | *(r7)* SDK 1.46: `from opentelemetry.sdk._logs import LoggingHandler` raises `ImportError`; `opentelemetry._logs`, `opentelemetry.sdk._logs` warn. The console log exporter adds `instrumentation_scope`. `Resource.merge` with another schema URL keeps all attributes and clears the URL (the other resource was dropped, with an ERROR) | Python | the SDK handler | `opentelemetry.instrumentation.logging.handler`, `opentelemetry.logs` |
| B48 | *(r7.1, measured against `eac8a8f`)* Failure records of sync handlers that call `abort_with_status`: for a code that is no server error (`NOT_FOUND`) there is none (there was one, `error.type=UNKNOWN`, empty message); `INTERNAL` has `error.type=INTERNAL` and the details (was `UNKNOWN`, empty), also when the handler catches grpcio's exception (there was none) | Python | `error.type="UNKNOWN"` | `error.type="INTERNAL"` |
| B49 | *(r8, r8.1)* SNS `Publish` spans lose `messaging.destination` and `messaging.destination_kind` in every mode, as in Python (owner, 2026-12-08); SQS spans gain `aws.sqs.queue.url` (next to `url.full`) | Node.js | `{span.messaging.destination="alerts"}`; `{span.url.full=~".*/orders"}` | `{span.messaging.destination.name=~".*:alerts"}`; `{span.aws.sqs.queue.url=~".*/orders"}` |
| B50 | *(r8)* gRPC servers: trailing metadata passed to a unary or client-streaming callback now reaches the client (dropped in rc.1 and rc.2); failure records gain `rpc.status_code` and `rpc.system.name`; an error whose `code` is a number but no gRPC code (`5.5`, negative) is an ERROR SERVER span with `error.type=UNKNOWN` and a record (was Unset). *(r8.1)* A call that answered OK writes no record for an exception the handler recorded (rc.2 wrote one with `error.type=UNKNOWN`); the span-status rule also applies to an application's own SERVER span that names gRPC only by `rpc.system.name` | Node.js | — | — |
| B51 | *(r9)* A panic of the driver in connect, prepare or a statement (not while rows are read): ERROR span with `error.type=_OTHER`, a failed point (none for connect) and one record with the panic text (was: Unset span with the text in `exception.message`, a successful point, no record). The panic goes on with the same value | Go | — | `{error_type="_OTHER"}` |
| B52 | *(r9)* A failed connection of a driver without `driver.DriverContext` (modernc.org/sqlite; lib/pq by its source) gives the `sql.connector.connect` ERROR span and its record (there was neither) | Go | — | `{name="sql.connector.connect" && status=error}` |
| B53 | *(r9)* A failed row fetch that the driver reports again from `Close` as an equal error (modernc.org/sqlite) has one event and one record (were two); with two different errors the first decides the span's `error.type` (was the last) | Go | — | — |
| B54 | *(r9)* `driver.ErrSkip` is a skip only where `database/sql` takes it as one (the value itself, from `ExecContext` / `QueryContext`): a wrapped one, or one from a prepared statement, reaches the application and is now an ERROR span, a failed point and a record (were: Unset, none, none) | Go | — | — |
| B55 | *(r9)* The driver's context holds the caller's span, not XSAM's, in connect and prepare (**every driver**) and, with driver `mysql`, in `ExecContext` / `QueryContext`: those spans start when the driver has answered, with the time the call began, or not at all. Affected: pgx `ConnectTracer`, dialers with their own spans, drivers that log with the context, and processors that act on the goroutine while the span runs (profile labels: nothing for these spans) | Go | dialer spans under `sql.connector.connect` | under the caller's span; siblings of the ERROR span when the connect fails |
| B56 | *(r9, owner ruling 2026-12-08)* Go 1.27 with pgx or go-sql-driver/mysql: a value `Scan` cannot convert to the destination gives no ERROR `sql.rows` span and no record, as on Go 1.26 (were one of each, the record with the row's value in its text). A value the driver itself cannot decode is a reported fetch failure on 1.26 and ignored on 1.27 (read in the source, not reproduced). Other drivers that implement `driver.RowsColumnScanner`, and wrappers of these two, are reported as before: their `ScanColumn` may read from the network | Go | `{name="sql.rows" && status=error}` counted them | log the `Scan` error where it is returned |
| B57 | *(r10)* With `instrument_sql()` or the default `SQL` path, statements on `engine.raw_connection()` and statements of engines SQLAlchemy's instrumentation does not trace (created before it) get the driver's span and point (had none). *(r10.1, measured)* With MySQL, `execution_options(isolation_level=...)` on a connection gives two (`SET`, `COMMIT`; `AUTOCOMMIT` none; the reset none); `Connection.get_isolation_level()` gives one with every driver. The scope of those spans is the driver instrumentation's | Python | — | `{otel_scope_name="opentelemetry.instrumentation.psycopg"}` on spans |
| B58 | *(r10)* PyMySQL and mysqlclient connections and cursors are proxies, psycopg2 connections and psycopg / psycopg2 cursors subclasses: `isinstance` holds, `type(x) is ...` does not. `setup_telemetry()` and `instrument_sql()` import every installed driver of SV-D8. `instrument_sql()` without SQLAlchemy returns `True` when a driver is installed (raised `ImportError`) | Python | `type(conn) is psycopg2.extensions.connection` | `isinstance(conn, ...)`; `instrument_sql(engine=...)` leaves the drivers alone |
| B59 | *(r10.1, owner ruling 2026-12-08)* SQLAlchemy over PyMySQL, mysqlclient, `psycopg_async`, aiomysql, asyncmy or asyncpg (*r10.2:* the last three; no other driver): a row value the driver's converter rejects gives an Unset span, a successful point and no record (were ERROR, `error.type=_OTHER` and a record with the row's value in its text); in an `executemany` it stays a failure, and its record has no exception text. An exception that is not the driver's has no code: `SystemExit(1)` during a MySQL statement is `_OTHER` (was `error.type="1"`) | Python | `{error_type="_OTHER"}` counted them | log the conversion error where it is raised |
| B60 | *(r10.2)* SQLAlchemy over PostgreSQL with no host in the URL (`?host=`, a `creator`): the `db.client.operation.duration` point of a **failed** statement has `server.address` and `server.port`, as a successful one (had neither), so those series restart. A connection the driver has already closed (psycopg 3, a statement interrupted while the server does not answer) has no address | Python | `{error_type!="",server_address=""}` | `{error_type!="",server_address="db"}` |
| B61 | *(r11, owner ruling 2026-12-08; r11.1)* mysql2 2.2.0 or newer, callback, promise, `execute` and pool queries: a row value a `typeCast` function rejects, or a JSON column the driver cannot parse, gives an Unset span, a successful point and no record (were ERROR, `error.type=_OTHER` and a record with the error's text). Not the event form. *(r11.2)* Limit: a `typeCast` that replaces the driver's error for an unreadable packet, without a `cause`, is a success too | Node.js | `{span.db.system.name="mysql" && span.error.type="_OTHER"}` counted them | log the conversion error where it is caught |
| B62 | *(r11.1, owner ruling 2026-12-08)* pg `db.client.operation.duration` is the helper's: scope `@opentelemetry/instrumentation-pg` → `StaffOps.OtelHelper.Sql` (schema URL 1.45.0), so its series restart where the scope is a label. A failure has `db.response.status_code`, and `error.type` is the SQLSTATE or `_OTHER` (was the driver's `code`, `ECONNREFUSED` included). A rejected promise query is a failure (was a success) and a `query()` that throws has a point (had none): **error ratios rise to their real value** | Node.js | `db_client_operation_duration_seconds_count{otel_scope_name="@opentelemetry/instrumentation-pg"}`; `{error_type="ECONNREFUSED"}` | `…{otel_scope_name="StaffOps.OtelHelper.Sql",db_system_name="postgresql"}`; `{error_type="_OTHER"}` |
| B63 | *(r11.1, owner ruling 2026-12-08)* pg: a row value a type parser rejects gives an Unset span without an event, a successful point and no record (were ERROR, `_OTHER` and a record with the error's text). When the server or the connection fails after it: ERROR, `_OTHER`, a record without the text. Not the native client | Node.js | `{span.db.system.name="postgresql" && span.error.type="_OTHER"}` counted them | log the conversion error where it is caught |
| B64 | *(r11.1)* Unix sockets: `server.address` is the path of the socket and `server.port` is absent, on spans (pg connect spans too) and points. Was `localhost` and 3306 (mysql2), the directory and the port (pg) | Node.js | `{server_address="localhost",server_port="3306"}`; `{server_address="/var/run/postgresql"}` | `{server_address="/var/run/mysqld/mysqld.sock"}`; `{server_address="/var/run/postgresql/.s.PGSQL.5432"}` |
| B65 | *(r11.1)* mysql2 pool and cluster `query` with a callback or promise and several statements: the span ends with the last result (was the first OK packet), so it is longer, and a later statement's failure is ERROR with its code and record (was a success) | Node.js | — | `{span.error.type="1064"}` |
| B66 | *(r12, owner ruling 2026-12-09)* Python system metrics under the v1.45 name and unit (SV-D13): `system.network.connections` → `system.network.connection.count`, `system.network.packets` → `system.network.packet.count`, `system.network.dropped_packets` → `system.network.packet.dropped`, `system.disk.time` → `system.disk.operation_time`, `system.swap.usage` → `system.paging.usage` (unit `pages` → `By`; the values were always bytes; *r12.1* an UpDownCounter, `/metrics` type still `gauge`), `system.swap.utilization` → `system.paging.utilization`, `process.open_file_descriptor.count` → `process.unix.file_descriptor.count`. `OTEL_HELPER_DISABLED_METRICS` and `OTEL_PYTHON_SYSTEM_METRICS_EXCLUDED_METRICS` match the old and the new name | Python | `system_network_connections`; `system_network_packets_total`; `system_network_dropped_packets_total`; `system_disk_time_seconds_total`; `system_swap_usage_pages`; `system_swap_utilization_ratio`; `process_open_file_descriptor_count` | `system_network_connection_count`; `system_network_packet_count_total`; `system_network_packet_dropped_total`; `system_disk_operation_time_seconds_total`; `system_paging_usage_bytes`; `system_paging_utilization_ratio`; `process_unix_file_descriptor_count` |
| B67 | *(r12, owner ruling 2026-12-09)* Python system-metric labels (SV-D13 table): `state` → `cpu.mode` (`irq` → `interrupt`), `system.memory.state`, `system.paging.state` or `network.connection.state` (lower-case v1.45 values: `ESTABLISHED` → `established`, `SYN_RECV` → `syn_received`, `CLOSE` → `closed`, …); `cpu` → `cpu.logical_number`, **0-based** (was 1-based); `device` → `system.device.name` (disk, `system.network.packet.count`) or `network.interface.name` (other network metrics); `direction` → `disk.io.direction` or `network.io.direction`; `type` → `cpu.mode` (`process.cpu.time`) or `process.context_switch.type`; `protocol` → `network.transport`; `family` and the socket `type` dropped from the connection count, whose IPv4 and IPv6 counts are summed; *(r12.1)* psutil's `NONE` (UDP) writes no `network.connection.state`; `cpython.gc.*` lose the `generation` label (`cpython.gc.generation` stays) | Python | `system_cpu_time_seconds_total{state="irq",cpu="1"}`; `system_network_io_bytes_total{device="eth0",direction="receive"}`; `system_network_connections{protocol="tcp",state="ESTABLISHED",family="2"}`; `process_cpu_time_seconds_total{type="user"}` | `system_cpu_time_seconds_total{cpu_mode="interrupt",cpu_logical_number="0"}`; `system_network_io_bytes_total{network_interface_name="eth0",network_io_direction="receive"}`; `system_network_connection_count{network_transport="tcp",network_connection_state="established"}`; `process_cpu_time_seconds_total{cpu_mode="user"}` |
| B68 | *(r12, owner ruling 2026-12-09)* Python `process.runtime.cpython.*` (memory, CPU time, GC count, thread count, CPU utilization, context switches) are no longer emitted; no switch brings them back (SV-D13) | Python | `process_runtime_cpython_thread_count`; `process_runtime_cpython_memory_bytes{type="rss"}`; `process_runtime_cpython_cpu_time_seconds_total`; `process_runtime_cpython_context_switches_total`; `process_runtime_cpython_cpu_utilization_ratio`; `process_runtime_cpython_gc_count_bytes_total` | `process_thread_count`; `process_memory_usage_bytes` (`process_memory_virtual_bytes` for `vms`); `process_cpu_time_seconds_total`; `process_context_switches_total`; `process_cpu_utilization_ratio` × CPU count; `cpython_gc_collections_total` (*r12.1:* counts collections, not the allocation count `gc_count` was; the closest) |
| B69 | *(r12, owner ruling 2026-12-09)* httpx and requests client spans: `network.peer.address` and `network.peer.port` only when the URL's host is an IP literal (IPv6 included); a host name stays in `server.address` | Python | `{span.network.peer.address="api.example"}` | `{span.server.address="api.example"}` |
| B70 | *(r12, measured 2026-12-09)* `dotnet.thread_pool.thread.count` and `dotnet.thread_pool.queue.length` are UpDownCounters with `System.Diagnostics.DiagnosticSource` 11.0.0 (B18): Prometheus type `gauge`, no `_total`; `rate()` over them no longer applies | .NET | `dotnet_thread_pool_thread_count_total`; `dotnet_thread_pool_queue_length_total` | `dotnet_thread_pool_thread_count`; `dotnet_thread_pool_queue_length` |
| B71 | *(r12)* An application that instruments `SystemMetricsInstrumentor` itself before `setup_telemetry()`: its `config` and `labels` are no longer reset by setup; its metrics keep upstream's names and keys, warned once | Python | — | — |
| B72 | *(r13)* The scope version of every re-scoped opt-in scope is the helper package version (B13): Go the ext module's (`0.3.0-rc.3`), Python's distribution (`0.3.0rc3`), Node.js the package's (`0.3.0-rc.2`); was upstream's (redisotel `semver:9.23.0`, XSAM's, contrib's). Series keyed on `otel_scope_version` restart | Go, Python, Node.js | `otel_scope_version="semver:9.23.0"` | `otel_scope_version="0.3.0-rc.3"` |
| B73 | *(r13)* Go: redisotel spans and pool metrics, XSAM spans and `db.sql.*`, otelaws spans move to `StaffOps.OtelHelper.Redis` / `.Sql` / `.AWS`; the SQL duration gains a scope version (it had none) | Go | `db_sql_connection_open{otel_scope_name="github.com/XSAM/otelsql"}`; `db_client_connections_usage{otel_scope_name="github.com/redis/go-redis/extra/redisotel"}`; `{instrumentation:name="github.com/XSAM/otelsql"}` | `…{otel_scope_name="StaffOps.OtelHelper.Sql"}`; `…{otel_scope_name="StaffOps.OtelHelper.Redis"}`; `{instrumentation:name="StaffOps.OtelHelper.Sql"}` |
| B74 | *(r13)* Python: the helper meter `staffops_otel_helper.ext.sql` becomes `StaffOps.OtelHelper.Sql` with schema URL 1.45.0 (also the raw-driver points); SQLAlchemy and raw-driver spans and the pool metric move to `StaffOps.OtelHelper.Sql`, redis spans to `.Redis`, botocore spans (every per-service name) and Bedrock metrics to `.AWS` | Python | `db_client_operation_duration_seconds_count{otel_scope_name="staffops_otel_helper.ext.sql"}`; `{instrumentation:name="opentelemetry.instrumentation.sqlalchemy"}`; `{instrumentation:name=~"opentelemetry.instrumentation.botocore.*"}` | `…{otel_scope_name="StaffOps.OtelHelper.Sql"}`; `{instrumentation:name="StaffOps.OtelHelper.Sql"}`; `{instrumentation:name="StaffOps.OtelHelper.AWS"}` |
| B75 | *(r13)* Python system metrics: schema URL `1.11.0` → `1.45.0` (SM16 rewrote names, units and keys); the scope name and version are unchanged | Python | `otel_scope_schema_url="https://opentelemetry.io/schemas/1.11.0"` (where exported) | `…/schemas/1.45.0` |
| B76 | *(r13)* Node.js: pg and mysql2 spans, pg pool metrics (`db.client.connection.count`, `.idle.*`, `.limit`, …) move to `StaffOps.OtelHelper.Sql`; redis and ioredis spans to `.Redis`; aws-sdk spans and Bedrock metrics to `.AWS`; the `-sql` and `-redis` meters declare schema URL 1.45.0 | Node.js | `db_client_connection_count{otel_scope_name="@opentelemetry/instrumentation-pg"}`; `{instrumentation:name="@opentelemetry/instrumentation-pg"}` | `…{otel_scope_name="StaffOps.OtelHelper.Sql"}`; `{instrumentation:name="StaffOps.OtelHelper.Sql"}` |
| B77 | *(r13)* .NET: the `StaffOps.OtelHelper.Sql` meter's version is the package version (`0.3.0.0` → `0.3.0-rc.5`) and it declares schema URL 1.45.0; the driver and contrib scopes are unchanged (Q9) | .NET | `otel_scope_version="0.3.0.0"` | `otel_scope_version="0.3.0-rc.5"` |
| B78 | *(r14, SM15, measured)* Python: contrib sqlalchemy's `connect` span (`Engine.connect()`, also under `Session`, `engine.begin()`, `AsyncEngine.connect()`) is exported only when the connect fails; a successful call has its statement span only (2 → 1 CLIENT spans per `with engine.connect(): execute`) | Python | `{name="connect" && span.db.system.name=~".+"}` on every checkout | only failed connects |
| B79 | *(r14, SM15, measured)* Node.js pg: `pg.connect` and `pg-pool.connect` are exported only when they fail; a pool connect failing with its `pg.connect`'s error is one span (`pg.connect`) and one record, was two of each. `pool.query()` 3 → 1 spans on a new connection, 2 → 1 on a pooled one | Node.js | `{name="pg-pool.connect"}` on every pool query | only failed connects |
| B81 | *(r14.1, Q15, measured; corrected 2026-12-10, round 3)* Go redisotel: the handshake spans of a new connection (`HELLO`, `CLIENT`) belong to the command they run in and are exported only when that command fails (at most 16 per command); the dial (`connect`) is exported as before (it runs in go-redis's own goroutine, outside any command). The first command of a new connection: 4 → 2 spans against Redis 7.4 (`connect SET`), and no ERROR `CLIENT` span in a successful call | Go | `{name="HELLO" && span.db.system.name="redis"}`, `{name="CLIENT"}` on every new connection | only next to a failed command |
| B82 | *(r14.1, Q16, measured; wording corrected 2026-12-10, round 3)* Node.js ioredis: the connects ioredis makes itself and its own handshake commands (`HELLO`, `CLIENT`, `INFO`, `AUTH`, `SELECT`, `READONLY`) are held per client and exported only when the client's next command fails (the first queued command to end decides), or at once for a failure with a record (at most 16 ended spans per client; an unended one is never dropped); first command 6 → 1 spans. They are exported as they were started: roots of their own traces (ioredis starts them with no caller span), not children of the command. An explicit `client.connect()` keeps its span | Node.js | root `connect` / `HELLO` / `INFO` traces per connection | only when a command of the client fails |
| B83 | *(r14.1, Q17, measured)* Node.js mysql2: a `pool.query()` / `pool.execute()` whose pool gets no connection has one ERROR CLIENT span, one record and one `db.client.operation.duration` point (`error.type=_OTHER`), was nothing | Node.js | — | new failed series `db_client_operation_duration_seconds_count{db_system_name="mysql",error_type="_OTHER"}` |
| B84 | *(2026-12-10, SM10 follow-up, owner ruling; unit-tested, not yet measured on k8s01)* Go `ext/otelsql`: DB spans and `db.client.operation.duration` points gain `server.address` and `server.port` (int): `WithServerAddress(host, port)` (new option), else the host and port of a PostgreSQL URL / keyword DSN or a go-sql-driver/mysql `tcp(…)` / `unix(…)` address, else `PGHOST` / `PGPORT` (PostgreSQL drivers, not with `service=`). A TCP endpoint without a port gets the driver default (5432, 3306), as Python, Node.js and .NET record it: **owner ruling 2026-12-10, SQL `server.port` is always written, the default port included** (v1.45 says a default port SHOULD NOT be set, `docs/db/database-spans.md` "Database server address"; the Mongo cases follow v1.45, MG-D8, no default port). `hostaddr=` is not read (pgx v5.13 ignores it); `PGSERVICE` skips `PGHOST` / `PGPORT` as `service=` does; a PostgreSQL URL whose password holds an unencoded `/`, `?` or `#` gives none (review H1: `net/url` reads part of the userinfo as host:port). A PostgreSQL socket directory is the socket's path (`<dir>/.s.PGSQL.<port>`, the directory cleaned as pgx joins it; as Node.js B64) and a MySQL `unix(…)` its path, both without `server.port`. None for host lists, unparsable DSNs, other MySQL networks, SQL Server, SQLite. The `db.sql.*` pool metrics are unchanged. The duration series gain two labels (series restart) | Go | `db_client_operation_duration_seconds_count{db_system_name="postgresql"}` (no `server_address`) | `…{server_address="demo-postgres",server_port="5432"}` |
| B85 | *(2026-12-10, SM10 review, owner ruling; unit- and contrib-tested on both CI legs, not yet measured on k8s01)* Python: a SERVER span whose `server.address` is `host:port` — contrib ASGI (0.63b0–0.67b1) writes the socket's `server[0]:port` when the port is not 80 (`get_host_port_url_tuple`, `_set_http_host_server`; seen as `10.244.73.169:8080` in the SM10 run) — gets the host in `server.address` (an IPv6 address without brackets) and the port in `server.port` (int) when that is absent; CLIENT spans untouched. *Corrected 2026-12-10 (CI run 48620734977, both Python legs):* not start attributes only — contrib writes the same attribute dict again on the live span right after start (`OpenTelemetryMiddleware.__call__`: one `set_attribute` per key in 0.63b0, `asgi/__init__.py:773-775`; `set_attributes(attributes)` in 0.67b1, `asgi/__init__.py:788-789`), which put `host:port` back. `ServerAddressProcessor.on_start` now also patches the live SERVER span's `set_attribute` / `set_attributes` (the A28 URL-redaction pattern): a later `host:port` `server.address` write is split the same way, every other write passes through. The HTTP server metrics are unchanged (contrib's `_server_duration_attrs_new` and `_server_active_requests_count_attrs_new` hold neither key, `opentelemetry/instrumentation/_semconv.py` 0.67b1:157-178, 0.63b0:169-173) | Python | `{span.server.address=~".*:[0-9]+" && kind=server}` | `{span.server.address="10.244.73.169" && span.server.port=8080}` |
| B86 | *(2026-12-10, SM10 review, owner ruling; tested on an in-process PostgreSQL wire stub and real PostgreSQL in CI)* Node.js `-sql`: the ADR-014 record of a failed pg query (callback, `callback` in the config object, promise) carries `exception.stacktrace` (pg's error object kept where pg hands it to the callback or rejects the promise, through the existing `_getClientQueryPatch` seam; bounded as every record, A71), as Go, Python and .NET; after a rejected row value the stack is a copy without the error's text. pg connect records and the mysql2 streaming form still have none (upstream hands no error object) | Node.js | Loki `{service_name=~"demo-node-.*"} \| json \| exception_stacktrace=""` on pg failures | the stack present |
| B80 | *(r14, SM15, measured)* .NET: Npgsql's `CONNECT <database>` and MySqlConnector's `Open` activities are not exported when they succeed (no `ERROR`, `error.type` or `exception` event, no child span); MySqlConnector 2 → 1 spans per open + command, Npgsql 2 → 1 on a physical open. An exporter the application adds before `AddOtelHelper()` still exports them | .NET | `{name="Open" && resource.service.name="…"}`; `{name=~"CONNECT .*"}` | only failed opens |

Compared with Go `0.2.0`, B19–B21 only refine metrics that 0.3 already renamed
(`http.server.duration` → `http.server.request.duration`, …); they matter to
users of a 0.3 release candidate. B4's and B25's second halves matter to 0.2.0
users who planned to migrate with `rpc/dup` or the runtime variable:
`CHANGELOG.md:225-226` and `go/README.md:447` advise exactly that and must change.
B27's `url.query` line is the **first** Go line of the breaking section, marked as
a security note: the helper cannot redact a span it does not create.

## Parity cases (reference)

Database, Redis and AWS have no fixture kind (`parity/README.md` "Rules the
fixture cannot express", updated to name `messaging.system.name`); SV3–SV8 stay
unit and opt-in tests.

| Case | Kind | Change |
|---|---|---|
| `resource.schema_url_1_45` | `http_server` | new expect key `resource_schema_url`; `https://opentelemetry.io/schemas/1.45.0`; SV1 |
| `grpc.server_rpc_status_code_name` | `grpc_server` | `/parity.v1.Echo/NotFound`; new expect keys `server_span_attrs` / `client_span_attrs` (key → value or `{absent: true}`); `rpc.status_code=NOT_FOUND`, `rpc.system.name=grpc`, `rpc.response.status_code` absent; SV2 |
| `grpc.ok_rpc_status_code_name` | `grpc_server` | `/parity.v1.Echo/Ping`; `rpc.status_code=OK`, both spans; SV2 |
| `grpc.rpc_mode_drops_legacy_keys` | `grpc_server` | env `OTEL_SEMCONV_STABILITY_OPT_IN=http,rpc` (with `http`, so Python keeps stable HTTP and writes no old-HTTP warning, `_semconv.py:56-66,96-108`; M3); both spans: `rpc.status_code=OK`, `rpc.system.name=grpc`, `rpc.method=parity.v1.Echo/Ping`; `rpc.response.status_code`, `rpc.grpc.status_code`, `rpc.system`, `rpc.service` absent (the keys that stay were added 2026-12-07, SM1 review) |
| `grpc.rpc_dup_keeps_status_code` | `grpc_server` | env `http,rpc/dup`; `rpc.status_code=OK`, `rpc.system.name=grpc`, `rpc.response.status_code` absent, `rpc.method` fully qualified (legacy-key presence differs by language and is unit-tested) |
| `http.server_url_query_redacted` | `http_server` | new expect key `server_span_attrs` on this kind; `GET /orders?access_token=parity-secret&page=2`: `server_spans: 1`, and `url.path` exactly `/orders`, and `url.query`, `url.full`, `http.target` and `http.url` each `{"not_contains": "parity-secret"}`, which also holds on an absent key; `pass` in every language before the migration, so in Go it guards the v0.73.0 bump. *Corrected 2026-12-07 (SM1): this row asked for "no `parity-secret` in any attribute"; the runners cannot sweep an object, so the sweep over every attribute stays in the SM17 unit tests (SV14).* The `url.query` text differs by language (SV-D14 table) and is unit-tested |
| `http.opt_in_metrics_scrape_body_size_on`, `…_code_on`, `…_disabled_pattern_wins` | `http_server` | unchanged and still `pass` in Go: they fail on a bare v0.73.0 bump, which is the guard for SV-D14 item 4 |
| `http.opt_in_metrics_scrape_active_requests_on` | `http_server` | Go stays `skip:no-upstream-go-otelhttp-active-requests`: v0.73.0 adds only the **client** metric |
| `parity/README.md:455` | — | Go row: `otelhttp` v0.73; extras are `network.protocol.name` only (the "no `error.type` on 5xx" text is stale since A40) |
| `grpc.server_span_name_semconv`, D16 HTTP `error.type` cases | — | notes cite v1.45.0 |
| scope-filter cross-spec case | owned by scope-filter (SFT, after SM14) | a pattern on an upstream SQL scope name no longer disables the re-scoped SQL spans (H4) |

New expect keys land in the README schema and the four validators and runners
(Go, Python, Node.js `harness.cjs`, .NET `ParityHarness.cs`) in SM1.

## Demo, verify, soak and dashboards (reference)

- Apps write `messaging.system.name` (and `messaging.system` by default;
  *SM10, 2026-12-10:* "by default" is the SV-D3 rule read from
  `OTEL_SEMCONV_STABILITY_OPT_IN` by one demo helper per language, Go
  `demokit.MessagingSystem`, Python `democommon.messaging_system`, Node.js
  `messagingSystem` in `lib/messaging.js`, .NET `DemoTelemetry.MessagingSystemTags`;
  the demo sets no opt-in, so both keys are written):
  `go/demo/worker/worker.go:249`, `go/demo/api/handler.go:207`,
  `python/demo/worker/worker.py:87`, `python/demo/api/api.py:122`,
  `nodejs/demo/lib/messaging.js`, `dotnet/demo/Worker/Consumer.cs:42`,
  `dotnet/demo/Api/OrderEndpoint.cs:144`. Demo unit tests:
  `nodejs/demo/test/messaging.test.js:47,78`, `python/demo/tests/test_api.py:150`,
  `python/demo/tests/test_worker.py:121`, `go/demo/api/handler_test.go:142`.
- `testing/k8s/verify.py:1521`: today the producer pick compares
  `messaging.system` with `redis`; SM10 changes it to `messaging.system.name`. The messaging edge (`verify.py:1595`,
  `connection_type` `messaging_system`) comes from the PRODUCER/CONSUMER span
  kind in Tempo's service-graph processor, and the database edge from its
  `DatabaseNameAttributes` config (`config.go` ~91, `db.system` and
  `db.system.name`) — read on Tempo `main` 2026-12-04; the deployed version is
  unverified, so SM10's demo run (cells `e.edges`, `e.edge.db`) is the check.
  *(Corrected 2026-12-10, SM10 observability review, finding F1: the edges
  `e.edges` / `e.edge.db` read are not Tempo's. They come from the gateway
  Collector's `service_graph` connector, opentelemetry-collector-contrib
  v0.165.0 (`specs/demo-environment/design.md:46-47,68`); Tempo 3.1.1 runs no
  metrics generator (`specs/soak-simulation/design.md:746-749`). In
  `connector/servicegraphconnector/connector.go` at v0.165.0: the messaging edge
  is the PRODUCER / CONSUMER pair (`:259-264`, `:301-309`, `ConnectionType = MessagingSystem`);
  a CLIENT or PRODUCER span with a database name becomes a database edge whose
  server is that name (`:274-278,295-299`); the name attributes are
  `defaultDatabaseNameAttributes = {db.name, db.namespace}` (`:57`, applied when
  the config sets none, `:123-124`), not `db.system`; the virtual-node peer
  attributes `defaultPeerAttributes` include `db.system` and `db.system.name`
  (`:51-55`, applied at `:119-120`). So the database edge needs `db.namespace` (or
  the legacy `db.name`) on the CLIENT span, which every language's SQL span has.
  The question of the deployed Tempo version no longer applies: SM10's demo run
  passed `e.edges` and `e.edge.db` in all four languages against this connector.)*
- Fixtures `testing/k8s/demo/fixtures/tempo-*.json` regenerated with
  `record_parity_fixture.py`. *(Corrected 2026-12-10, SM10: the Tempo fixtures
  are recorded by `verify.py record` (`testing/k8s/demofixtures.py`) from a live
  demo run; `record_parity_fixture.py` records `soak-extras-parity.json`. Until
  the SM10 run re-records them, the PRODUCER and CONSUMER spans of the four `ok`
  fixtures carry `messaging.system.name` added by hand, so the unit tests match
  the new `verify.py` pick.)* *(2026-12-10: re-recorded from the SM10 run, images
  `6d6dc21`, with `verify.py record --service-version 6d6dc21`; no hand edits left.)*
- `testing/k8s/demo/expected.json`: `go.b.db_client` `xfail:A43` → `pass` after
  SM7 (A43 closed in the same change); comment rewritten.
- `otelhttp` v0.73.0 on the demo (read 2026-12-07): no `expected.json` cell
  changes. `verify.py:1506` already wants the client span name `POST`, the
  upstream default now; `b.http_server` and `b.rpc_server` read `_bucket` series
  without a fixed `le`; the demo sends no query string. Go fixtures change in
  scope version and status key.
- Soak (M6), only `testing/k8s/soak/sr10-gaps.json` (*corrected 2026-12-07:
  `soakextras.py` holds no such key*):
  - the six `rpc_response_status_code` entries go (no language has the key); the
    six `rpc_grpc_status_code` entries stay (Go and .NET have none);
  - the four Go `server_address` / `server_port` entries on
    `http_server_request_duration_seconds_{count,sum}` go (no difference left);
    the two `network_protocol_name` ones stay;
  - the two `url_scheme` entries on `http_client_request_duration_seconds_{count,sum}`
    list `["python"]` as missing and must list `["go", "python"]`: an entry has to
    cover every missing language (`soakextras.py:1195`) or SR10 fails;
  - new label differences (client `server_port`) are ruled from a demo run
    before A66.
  - *(r7)* the Python demo lock is on contrib 0.67b1: the entries on the Python
    pool metric `db_client_connections_usage` become `db_client_connection_count`
    (which Node.js and .NET also emit, so some gaps close), from a demo run.
  The A66 handoff names this file, the Collector dimensions above and the larger
  Go RPC histograms (SV-D6).
- Dashboards `dashboards/demo/*.json`: no query uses a renamed key or metric
  (grep 2026-12-04; again 2026-12-07 for `url_scheme`, `server_address`,
  `server_port`, `process_runtime_go_*`, `HTTP POST` and fixed `le` values: none).
  The RPC p95 panel of `01-overview.json` and the RPC heatmap of
  `05-exemplars.json` sum over `le`: wrong only while v0.72 and v0.73 pods run
  together. MySQL probe services are outside the `demo-…` regex. A50 re-checks
  text panels.
