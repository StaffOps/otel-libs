# Semantic conventions v1.45 migration — tasks

**Status**: r8.1 — r4.2 was reviewed and the owner questions answered 2026-12-07; the Go and .NET parts are implemented and reviewed, the Python part (SM2, SM4) is implemented and reviewed, the Node.js part (SM2, SM5) is implemented (r8), review round 1 is applied (r8.1) and its confirmation is open. Spec:
[requirements](requirements.md), [design](design.md). Contract row: A64
([`../config-contract-v0.3/tasks.md`](../config-contract-v0.3/tasks.md));
[ADR-018](../decisions/ADR-018-0.3.0-scope-expansion.md) R9, R10, R12, R13.
All languages land in the same release (ADR-018). Every code task follows the
AGENTS.md change loop: implement and test in Docker (≥ 90 % coverage gate), an
`observability` and a `dev` agent try to refute it, then `code-review` and an
independent refuter in parallel; a P0 or P1 from either returns the task to
implementation. Commit each validated task on the work branch; push only when
the owner asks.

> *Corrected 2026-12-05 (r2):* tasks rewritten after review r1 (dispositions
> below): SM2 carries the Go v1.48 effects and the .NET contrib set; SM3 the
> Go context wrapper; SM7 the `ErrSkip` design; SM8 the meter-wrapper duration
> and test infrastructure; SM14 the metric paths; SM16 is new (R10 core keys);
> SM10 adds soak files and demo unit tests; SM13 lists B1–B18; the effort
> estimate is recorded.

> *Corrected 2026-12-07 (r7, measured in the Python part; design r7 note):* SM2 and SM4 record
> what was measured; SM13 lists B42–B48 too, and its upgrade note names Python next to .NET.

> *Corrected 2026-12-07 (r6, measured in the .NET part; design r6 note):* SM2 and SM6 record
> what was measured; SM13 lists B37–B41 too.

> *Corrected 2026-12-07 (r5, measured in the Go part; design r5 note):* SM4 and SM5 gain
> the label order of B34; SM13 lists B34–B36 too; SM2 and SM17 record what was measured.

> *Corrected 2026-12-07 (r4.2, upstream re-check J2; owner answer):* SM-R is done. SM2
> gains the .NET effects of SV-D1 and the wire test; SM13 the upgrade-order note, the
> DiagnosticSource floor, the security line and B31–B33.

> *Amended 2026-12-07 (r4.1, owner answers):* every question is answered, all as
> recommended. No task gains or loses work. Q11 was adopted under the owner's
> delegation in r4; the owner has since approved it personally.

> *Corrected 2026-12-07 (r4, review of r3):* SM7 omitted the spans that carry
> prepare, fetch and connect errors (S1) and put a test driver into consumers'
> module graph; SM8, SM11, SM13, SM15 and SM17 follow S2–S6. Owner questions: Q14
> decided, the ones a user does not notice adopted, the rest open.

> *Corrected 2026-12-07 (r3, review round 2):* Q13 is decided (all of Go contrib
> to v0.73.0): SM2 carries the Go contrib bump, SM3 shrinks (no gRPC wrappers),
> SM17 is new (Go HTTP and runtime). SM2 **owns** the .NET 1.21 bump; r2 listed it
> as a dependency (M4). SM7 gains MySQL in `go-tests` and CI (M5). SM10 no longer
> names `soakextras.py`. SM13 lists B1–B26. The estimate is refreshed.

| Task | Description | Depends on | Requirement | Status |
|---|---|---|---|---|
| SM-R | Confirm r4 (`spec-refuter` + `dev`: S1–S6 only); re-check cited upstream versions and lines on the day; owner answers the open questions (Q1–Q4, Q6, Q7, Q10, Q12: answered 2026-12-07) | — | all | ✅ 2026-12-07: r1 reviewed 2026-12-04 (spec + dev part A), r2 reviewed 2026-12-05 (round 2), r3 written and reviewed 2026-12-07, r4 written the same day; owner questions all answered 2026-12-07; r4 confirmed 2026-12-07 at `080f630`: S1–S6 applied, no new finding of MEDIUM or above. Upstream re-checked the same day, by reading sources and registries: the Node.js instrumentations at the locked versions, the .NET 1.21 package list (all on nuget.org; no 1.21.x fix release, so 1.21.0 stays) and the semconv v1.45.0 pages match the spec; no release since 2026-12-05 changes a pin. Its .NET findings (J2-H1, J2-M1, J2-M2) are applied in r4.2 (table at the end) |
| SM0 | `SV` in `tools/trace_matrix.py` `ID_PATTERN` and its tests, `tools/trace-allow.txt` entries for uncited SV ids (removed as tests cite them); same change as SM1 | SM-R | SV10 | ✅ 2026-12-07: `SV` in `ID_PATTERN` with a test; allow-list entries for SV1–SV15; a parity case with an `xfail` in any language no longer counts as evidence |
| SM1 | Parity: expect keys `resource_schema_url`, `server_span_attrs` / `client_span_attrs` in the README schema and four validators/runners; cases of design "Parity cases" (env `http,rpc` / `http,rpc/dup`); `xfail:SM2`…`xfail:SM6` until each language lands (no case uses `xfail:SM17`), none left at 0.3.0 final without an owner ruling (SV10); notes moved to v1.45.0; README "Rules the fixture cannot express" | SM0 | SV1, SV2, SV10, SV14 | ✅ 2026-12-07: keys, validators and runners in four languages; six cases (402 in total), only `http.server_url_query_redacted` `pass` before the migration, in all four; the Go, Python and Node.js release gates fail on every `xfail` and every skip of their language that is not on its list of recorded differences, release candidates included; Go and Python text matchers reject non-strings, as Node.js and .NET. The `parity/README.md` Go `otelhttp` v0.73 row moves with SM17 |
| SM2 | Schema `1.45.0` in four languages (SV-D1). **Go**: otel v1.48.0, contrib v0.73.0 (`otelhttp`, `otelgrpc`, `runtime`, `otelaws`), `otelslog` v0.21.1, the exporter versions of SV-D1, in all seven Go modules; first step: prove that XSAM v0.44.0 and redisotel v9.23.0 build and pass with them; imports `semconv/v1.45.0`; `otel/log/global` → `otel.SetLoggerProvider`/`GetLoggerProvider`; stdout exporter output diff (B15); shutdown, D1.c, resource-merge and error-handler tests re-run. The Go part, SM3 and SM17 are **one commit** (the suite is red in between). **.NET: owns the OpenTelemetry 1.20.1 → 1.21.0 bump**: the full package list of SV-D1 (core, exporters, contrib, AWS/Sql/Redis packages, `Exporter.InMemory` in the tests) and the five `dotnet/demo/*/packages.lock.json`; C6 test flipped incl. `IdentityResourceTests.cs:609`, foreign-schema test kept, comments; release-skill .NET SDK-bump checklist; the .NET effects of SV-D1 handled or recorded (B31–B33), with the four tests it names. **Wire test** (Docker): a .NET 1.21 service calls a Go service on otel v1.31.0 and one on the current version, sampled and unsampled, and .NET → current Go → Go v1.31.0; record which headers are accepted, and correct B31 if the result differs. Node.js lock `@opentelemetry/semantic-conventions` 1.45.0 (floor `^1.44.0` stays). Python caps to include SDK 1.46.x / contrib 0.67b1, lower leg kept, `ci/latest.txt`, `ci/lower.txt` | SM1 | SV1 | ✅ **Go, .NET and Python parts measured 2026-12-07, Node.js 2026-12-08** (closed 2026-12-08 with the review of SM5). **Node.js:** only `@opentelemetry/semantic-conventions` moves, 1.44.0 → 1.45.0, in the workspace and custom-signals lock files (the demo lock had it); ranges unchanged, so no new minimum for consumers; all three install with a valid tree, no known vulnerability in the production dependencies; the suite passes with the lock alone. `traceparent`: `01` / `00` on SDK 3.0.0 and 3.1.2, a parent's `03` becomes `01`, with traces disabled it is passed on. The suite on the next upstream generation: design SV-D1 "Node.js effects". **Python:** caps `<1.47` / `<0.68b0`, floors unchanged (1.42.0 / 0.63b0); both ends install, `pip check` clean, SDK 1.46.1 with contrib 0.67b1; in the demo lock only the OpenTelemetry packages move. With the caps raised alone the helper did not import (the SDK's `LoggingHandler` is gone): `_otel_logs.py`. Then, before SM4, 5 tests failed on the latest leg, all expected (the schema literal in two tests and one parity xpass, a test's patch point, upstream's 500-path description, B44). Two leaks the bump would have opened are closed and tested: a header value echoed by the server through the renamed HTTP log exporter logger (reproduced), and the endpoint path the gRPC exporter now logs. `traceparent` of a Python root span: `03` on 1.42.0, 1.45.3 and 1.46.1; a parent's `01` stays `01` from 1.45.3 on and became `03` on 1.42.0. Effects: design SV-D1 "Python effects", B43–B47. Queued spans survive a blocked application processor, as before. SQLAlchemy 2.1.10 passes the SQL tests with contrib 0.67b1. **.NET:** the full 1.21 set of SV-D1 restores, builds without a warning and runs together on `net10.0`, the five demo lock files regenerated (only the OpenTelemetry packages and the new `System.Diagnostics.DiagnosticSource` 11.0.0 move). On the bare bump two tests failed, both expected: the C6 test and the root-trace flags of `SamplerPropagatorDebugTests`. B32 and B33 are measured (design r6), `OTEL_METRIC_EXPORT_MAX_BATCH_SIZE` had to be wired, GHSA-6xq4-gr25-qg2x is reproduced on 1.20.1 and gone (`Sdk121EffectsTests`). **Wire test** (real HTTP, the .NET helper on 1.20.1 and on 1.21.0, the Go helper 0.2.0 on otel v1.31.0 and the current one on v1.48.0): .NET 1.21 sends `03` sampled and `02` unsampled; Go v1.31.0 starts a new, sampled trace on `03` and continues on `02`; Go v1.48.0 continues both and keeps the flags; .NET → Go v1.48.0 → Go v1.31.0 arrives as `03` and splits at the last hop, as `02` it continues; .NET 1.20.1 (`01`, `00`) continues everywhere. `propagation.TraceContext` alone: v1.41.0 rejects `03`, v1.42.0 accepts it. B31 needs no correction. Upgrade order in `dotnet/README.md`. **Go:** The set works together: seven modules build, vet and are tidy with XSAM v0.44.0 and redisotel v9.23.0, Go 1.26 and 1.27; govulncheck clean. Inherited minimums not in SV-D1: `client_golang` v1.25.0; new indirect `cenkalti/backoff/v7`, `pandatix/go-abnf` (both MIT). **Stdout exporters (B15)**: attributes `{"Key":"s","Value":{"Type":"STRING","Value":"x"}}` → `{"s":"x"}` (an object, not a list, on the resource and on metric points), log `Body` a plain value, field order changed; the helper's own stdout log fallback is byte-for-byte unchanged. Shutdown: with a processor blocked past the context, `Shutdown` returns the deadline error, no processor is shut down, and a second call returns nil without doing it (tested; SV-D1 does not say the second part); an already-ended context behaves as in v1.47; lifecycle, D1.c, parity `insecure`, resource-merge and error-handler tests pass unchanged. **Ruled 2026-12-07 (coordinator: follow the specification):** `exporters/prometheus` v0.70.0 joins colliding label values in key order; the contract row and the parity case changed (`metrics.scrape_colliding_label_values_key_order`, Go `pass`, B34). **`Shutdown` (r5.1):** the helper's batch processors are flushed and stopped before the provider (SV-D1). **Release order, a hard requirement (r5.1, H2):** (1) tag and push the core `go/vX`; (2) in one commit bump the core requirement to it in `go/ext/otelsql/go.mod` and `go/demo/go.mod`, `go mod tidy` both; (3) run `go/ext/check-core.sh otelsql` on that commit and stop if it fails; (4) only then tag `go/ext/otelsql/vX`. Until (2), `ext/otelsql` requires core rc.3 with otelhttp v0.73.0, and a consumer exports raw query values: `TestRequiredCoreRedactsServerQuery` fails without the `replace` (measured). The same holds for every later ext module that requires the core |
| SM3 | Go: otelgrpc v0.73.0 writes the v1.45 keys (no helper wrapper, SV-D3): `errortype.go` comments, `exception_detail_test.go`, a test that span and metric carry `rpc.status_code` and not the old key, D16 and A37 suites green; AWS keys by the SV-D3/SV-D4 rule from otelaws v0.73.0's `messaging.system.name` (`ext/otelaws/aws.go:72,105,369,374`), detection by either key, B23 additions asserted; citations in `ext/otelsql`, `ext/otelredis` | SM2 (same commit) | SV2, SV3, SV5 | ✅ implemented and measured 2026-12-07, independent review approved 2026-12-07: otelgrpc v0.73.0 writes `rpc.status_code` on both spans and both call-duration metrics (41 boundaries), no `rpc.response.status_code`; four parity cases and `resource.schema_url_1_45` flipped to `pass` for Go. AWS: `messaging.system.name` always, `messaging.system` by the rule, either key and spelling accepted, `aws.sns.topic.arn` and DynamoDB `db.operation.name` asserted (`ext/otelaws/messaging_test.go`) |
| SM4 | Python: gRPC wrapper filters start attributes and writes, `rpc.status_code`, `rpc.system.name`, `rpc` / `rpc/dup` rule incl. `rpc.method`, and on SERVER spans `net.peer.*` / `rpc.user_agent` (M7); `_exception_detail.py` keys; AWS keys and values, botocore legacy keys mapped (SV-D4); `_attach_engine` feature-detect, both contrib legs tested (SV-D5); `/metrics` colliding label values in key order (`metrics.py` `_merged`: the keys are already sorted, stop sorting the values; B34, case `metrics.scrape_colliding_label_values_key_order`); citations | SM2 | SV2, SV3, SV4, SV5 | ✅ **implemented and measured 2026-12-07, independent review closed 2026-12-08.** Six Python parity statuses are `pass` (five here, `resource.schema_url_1_45` in SM2). gRPC on real sync and aio servers, four streaming shapes: `rpc.status_code` is the status the server ended the call with; limits in `python/HOW-TO.md` section 4; design SV-D3 (r7) has the rules contrib's placeholder made necessary. AWS through botocore: the mode table of Go. `_attach_engine` on both contrib generations, one name per pool; a disabled-metrics pattern on either name works, only for contrib's scope. Label order: key order on points and `target_info`. Every new rule has a test that fails without it (35 mutations on a copy; two tests were vacuous at first and were corrected). Python 3.10, 3.11 and 3.13 pass on both legs (97.3 % lower, 97.5 % latest; the one `xfail` is A51), and so do the demo tests, the Python smoke rows, the wheel in a clean environment and the demo images. **Review round 1 applied (r7.1):** the status from grpcio's servicer context, on the span and the record (H1); closed server streams (M1); `abort_with_status` details (M2, B48); older AWS keys never over a current one (L2); `aws.queue_url` and `http.status_code` mapped, as .NET. **Round 2 applied:** the helper never patches a span object another call may share (`_spans.py`, N1): with no-op tracing (`OTEL_HELPER_DISABLED_SIGNALS=traces`, a `NoOpTracerProvider`) every call wrapped `trace.INVALID_SPAN` again and failed with `RecursionError` after about a thousand. Older than this change: reproduced on `v0.3.0-rc.3` for gRPC, SQLAlchemy and Redis, the last two with `OTEL_SDK_DISABLED=true` too. An unusable `context.code()` falls back to the reported code (N2). **Not changed, reported:** a handler that raises or calls `abort_with_status` leaves the SERVER span Unset (D16 gap); no SERVER span for an unknown method (contrib). **A69 for Python, measured:** `a=&` does not grow (only listed names are redacted); 1 000 000 bytes of `sig=&` give a 2 600 000-byte server `url.query`, 60 000 bytes give 156 025 in a client `url.full`; 400 requests with 8000 bytes of `sig=&` made one 8.4 MB export, a 4 MiB gRPC receiver refused it (gzip too) and an unrelated span of the batch was lost |
| SM5 | Node.js: `GrpcServerStatusProcessor.onEnding` for every gRPC span (OK and ERROR, CLIENT and SERVER), `rpc.status_code`, `rpc.system.name`, `rpc` rule with key deletion and `rpc.method`; `exception-detail.ts`; AWS keys; pg `.max` → `.limit` in `dbMeterProvider`, disabled-metrics both names; `/metrics` colliding label values in key order (`metrics-endpoint.ts` `mergedLabels`; B34, case `metrics.scrape_colliding_label_values_key_order`); citations | SM2 | SV2, SV3, SV4, SV5 | ✅ **implemented and measured 2026-12-08, independent review approved 2026-12-08.** Six Node.js parity statuses are `pass` (five here, `resource.schema_url_1_45` in SM2). gRPC on a real grpc-js server, four streaming shapes, three modes: `rpc.status_code` on both spans and on the failure record is the status the client received; where it cannot be, `nodejs/HOW-TO.md` section 3 has the table. The keys are written in the tracer wrapper, not in `onEnding` (design r8 note 1). AWS: the mode table of Go, Python and .NET through a real SQS client; B49. pg `.max` → `.limit`, a pattern on either name drops it, only in the pg scope (**SM14:** `RENAMED_SCOPES` in `metrics-endpoint.ts` must follow the new scope name). Label order: key order on points and `target_info`. Each new rule has a test that fails without it (51 mutations on a copy). Node.js 22.15.0, 22, 24 and 26 pass (core lines 99.0 %, the opt-in packages 99.2 % or more), and so do the package, install and version checks, the demo tests and the Node.js smoke rows on 24 and 22.15.0. **Fixed here because they break an application's calls, both older than this change:** (1) the helper assigned methods on non-recording spans it did not create; when an application's no-op provider returns one shared object, calls fail after some hundreds to thousands (`spans.ts`; published rc.1: AWS after about 500 calls, pg after about 4600; rc.2 also gRPC after about 3000 and HTTP after about 2000); traces disabled, `OTEL_SDK_DISABLED=true` and unsampled calls were not affected. 20 000 calls each of gRPC, pg, mysql2, redis, ioredis, AWS and HTTP in those modes: no failure, no shared object changed, a flat heap. (2) instrumentation-grpc drops the trailers of unary and client-streaming handlers (B50; rc.1 and rc.2). **Review round 1 applied (r8.1):** H1 the failure record of an unsampled span of another class or of a second API copy is back (B51 removed; 20 000 calls per library under an application's own span class); M1 an application's own spelling in `rpc.status_code` no longer clears its ERROR; M2 and L2 the status is the error the handler gave its callback, not an attribute the application wrote; L1 no record for a call that answered OK; L3 a refused duplicate registration leaves the handler as it was; L4 negative codes documented; B49 by the owner's answer. **Not changed, reported:** a handler that throws, and a cancelled response stream that is not ended, export no SERVER span; a callback error without a code leaves the span Unset (D16 gap); a handler error with `details` and no `message` writes no record. **A69 for Node.js, measured:** no growth with `a=&`, and `sig=&` shrinks (a repeated redacted name is written once: 1 000 000 bytes give 12). When a name is redacted the whole query is percent-encoded again, at most three times its size: 15 000 bytes of `sig=&` and then `'` give a 44 999-byte server `url.query` and client `url.full`. Node.js accepts 16 KiB of request headers by default. 400 requests with 8000 such bytes: a 4 MiB gRPC receiver refused the export and an unrelated span of the batch was lost; with `a=&` the same requests made 3.3 MB and passed |
| SM6 | .NET: processor rename to `rpc.status_code` (+ from `grpc.status_code`); measure the RPC metric source and key, rename or record (B4); `ServerFailures.cs:54,59`; Npgsql view `.limit` + `OTEL_HELPER_DISABLED_METRICS` both names (case); AWS `V1_45_0`, re-measure vs A30, map `http.status_code` / `aws.queue_url`, `messaging.system` by the SV-D3 rule (no upstream dup); MySqlConnector 3.0.x leg next to 2.6.x (`error.type` source, A55 deferral re-checked); citations | SM2 | SV2, SV3, SV4, SV5 | ✅ implemented and measured 2026-12-07, independent review approved 2026-12-07. gRPC: `GrpcSpanRules` renames on both spans and adds `rpc.status_code` and `rpc.system.name` to HTTP-shaped server spans; the failure record carries `rpc.status_code`; four parity cases and `resource.schema_url_1_45` flipped to `pass` for .NET. RPC metrics: none exist (72 instruments, grpc-dotnet 2.62.0 and 2.85.0), so no rename and no gap beyond the recorded one. Npgsql: `.max` → `.limit` through `AddOtelHelper`, a pattern on either name drops it (a unit and a provider test; the fixture has no database kind). AWS: `V1_45_0` plus the rules of SV-D4 (r6), real SQS, SNS, S3 and DynamoDB clients against a fake endpoint; gaps: kind of batch sends and receives, `S3.GetObjectMetadata`, no `server.address` outside SQS. MySqlConnector: the suite runs with 2.6.2 and, `MYSQLCONNECTOR_VERSION=3.0.0`, with 3.0.0 (both legs in CI); `error.type` is the error number in both; 3.0 sets the status before the activity stops, so the A55 deferral is only needed for 2.6 and stays; 3.0 writes no `exception` event, so the ADR-014 record comes from the status description (B39). **Review round 1 applied (r6.1):** that record (H1), the repeat rule of the scrape warnings (H2, L4), unknown gRPC methods and services (M1), the dropped family of B33 (M2), the accepted MySQL numbers (L2), an AWS opt-in test through the environment (L3). **Round 2 (r6.2):** UNIMPLEMENTED only for a `POST` with HTTP 200 (R1), `thread.id` of an application (R2), negative driver codes (R3) |
| SM7 | Go A43 + `ErrSkip` (SV-D7): method carried in the span name (B1), outermost span layer recording at `End`, helper histogram, XSAM statement points dropped except a wrongly filtered call, MySQL `SpanFilter` with the driver's own DSN rules (M1), `DisableErrSkip: false` with the swallow rule, error-only spans for prepare, rows and connect (S1, SV-D7 3c); tests of SV-D7 item 4; real-MySQL tests in their own module `go/ext/otelsql/mysqltest`, MySQL in compose `go-tests` and the CI Go job, `go-sql-driver/mysql` test-only (M5); close A43's Go part in the contract tasks | SM3 | SV6, SV12 | ✅ *Implemented 2026-12-08, independent review approved 2026-12-08.* As designed: the method in the span name, the helper histogram recorded at `End` in the span's context, error-only prepare, rows and connect spans, the test module, MySQL (and PostgreSQL) in `go-tests`. **Different from SV-D7, for the review:** (1) no `SpanFilter` and no DSN rules (items 3a, 3a2). go-sql-driver/mysql checks the connection and the arguments before it skips (`connection.go:664-675`), so the filter hid a named-parameter error and a statement on a closed connection: no span, no record (measured with v1.11.0). Instead the MySQL `exec` / `query` span is pending, as in item 3c, and starts when the driver has answered, unless it skipped. That also closes the MySQL part of Q10 (item 3a3). (2) XSAM reports the error to the layer through its span error getter, not `RecordError`: an override would be the first frame of the record's stack trace. (3) `ErrSkip` by identity, as `database/sql` compares it. (4) Drivers without `DriverContext` go through `otelsql.OpenDB`: XSAM has no connect span for them. (5) **Owner ruling 2026-12-08:** a column conversion error in `Scan` is not a database failure, so Go 1.27 behaves as 1.26. The error value cannot tell it from a failed fetch; the XSAM method that reports it can, for a driver whose `ScanColumn` only converts bytes in memory. That was read in pgx v5.13.0 and go-sql-driver/mysql v1.11.0, so the rule holds for those two packages only (`scan.go`); check it again when either is raised. Breaking rows B51–B56. Open: CI job, demo flip (SM10), A43 row |
| SM8 | Python DB-API (SV-D8): extra; the per-driver table (targets, factories, maps; H2) with tracer and meter wrappers; private names behind one guard; already-instrumented detection in both call orders (M6); dbapi points forwarded to the helper histogram with the SQLAlchemy label set and a comparison test (S5; no `db.operation.name`, driver code from the exception being raised, sampled and unsampled, B2; no `returned_rows`); double-span spike (contextvar vs connection mark), `pool_pre_ping`, asyncio, `cursor_factory` and `AsyncConnection` tests; socket address; test infra (compose `depends_on`, build deps, binary wheels) | SM4 | SV7 | ✅ *Done 2026-12-08.* PyMySQL, mysqlclient, psycopg2 and psycopg (sync and async) through contrib's `wrap_connect` and cursor tracers, with the span rules, the histogram and the failure records of the SQLAlchemy path (`python/staffops_otel_helper/_dbapi.py`). **Different from SV-D8** (its r10 note has the measurements): (1) the spike kept neither mechanism: the cursor SQLAlchemy executes is marked, and the connection while it is in a SQLAlchemy pool; (2) the helper times the call itself, dbapi's point counts a cancelled call as a success; (3) the caller's cursor and connection classes are wrapped, contrib replaces them; (4) row values a converter rejects, composed literals and merged statements never reach telemetry; (5) the drivers are in `python/ci/test-drivers.txt`, in no extra. Breaking rows B10, B57–B60. *Review 2026-12-08: 1 HIGH, 5 MEDIUM, 8 LOW, fixed or documented (SV-D8 r10.1 note); re-review: 3 MEDIUM, 4 LOW, fixed (r10.2 note); third pass: 1 MEDIUM (the failed point on a connection psycopg closed), fixed with a test, 1 LOW accepted. No later review: the third-pass fix was checked by its author's tests only.* Owner 2026-12-08: the two isolation-level statements of SQLAlchemy's MySQL dialects keep their spans, documented (B57). Left to other tasks: scope names (SM14), MySQL probe (SM11) |
| SM9 | Node.js mysql2 histogram (SV-D10) with tests against real MySQL; README line replaced | SM5 | SV8 | ✅ *Done 2026-12-08.* Reviewed (1 HIGH, 3 MEDIUM, 5 LOW, SV-D10 r11.1), re-reviewed (2 MEDIUM, 4 LOW, r11.2); third pass: 1 MEDIUM (a reused pg config object with a callback), 1 LOW, both fixed with tests; those two fixes had no later review. One point per ended query span of mysql2 and, by the owner's ruling of the same day, of pg (`nodejs/packages/otel-helper-sql/src/internal/duration.ts`); row values that cannot be converted are no database failure (`row-values.ts`, `pg-rows.ts`); Unix socket addresses; pool queries with several statements. Tests `duration.test.cjs`, `row-values.test.cjs`. **Different from SV-D10**: its r11, r11.1 and r11.2 notes. Breaking rows B11, B61–B65. Accepted gap (owner): the mysql2 event form |
| SM14 | Scope names (SV-D11): re-scope every tracer and meter provider the opt-ins pass (Go ext-local wrappers incl. redisotel `InstrumentMetrics` and XSAM `RegisterDBStatsMetrics`; Python SQLAlchemy pool meter and helper meter; Node.js `db.ts`), schema URL 1.45.0 on every owned or rewritten instrument and upstream's elsewhere, with a one-URL-per-metric test (M3), version source per language with a test; scope-keyed rules updated; .NET table per Q9; hand the scope-filter cross-spec case to scope-filter (SFT, after SM14) | SM3–SM6 | SV11 | ✅ *Implemented 2026-12-09 (r13), review closed 2026-12-09.* Design SV-D11 r13 note (where each language re-scopes, version sources, schema URLs, scope-keyed rules, the Q9 table, the scope-name table for SM13); breaking rows B72–B77; scope-filter hand-off note dated 2026-12-09 in [`../scope-filter/tasks.md`](../scope-filter/tasks.md). Go: `ScopeName` / `Version` and re-scoping wrappers per ext module (`scope.go`), redisotel pool metrics now through the wrapper, the duration gains a version; Python: `_scope.py`, tracer wrappers, `meter_provider=` for SQLAlchemy and botocore, helper histogram `StaffOps.OtelHelper.Sql` 1.45.0, system-metrics meter 1.45.0, `RENAMED_METRICS` on both scopes; Node.js: re-scoping in the core registry (`internal/scope.ts`), `RENAMED_SCOPES` on `StaffOps.OtelHelper.Sql`; .NET: `HelperVersion`, the helper meter's version and `TelemetrySchemaUrl`. Tests: Go `ext/*/scope_test.go`, Python `test_sm14_scope.py` (and the `requested_scopes` fixture in `sm8_support.py`), Node.js `contrib.test.cjs`, `semconv145.test.cjs`, package tests (the redis library tag in `scenario.cjs`), .NET `ScopeTests.cs`. Legs: Go 1.26 green, Go 1.27 one core failure in `TestHTTPOptInOrder` (core untouched, see the SM14 report), otelaws on both; Python 3.10 lower and 3.13 latest; Node.js 22.15.0, 24, 26; dotnet-tests; one `/metrics` scrape per language. Open: the independent review and refuter, the SM13 docs pages, the release skill's Go `Version` bump *Closed 2026-12-09:* independent code-review approved with changes (no BLOCKING/HIGH); its two MEDIUM (SV11 not counted by trace_matrix; wrong seam names in the r13 notes, corrected as r13.1) and four LOW items are fixed and re-reviewed. Owner rulings of that day in the r13.1 note. Rerun after the fixes: Go 1.26, otelaws 1.26, Python 3.10 lower and 3.13 latest, Node.js 22.15.0 and 24, .NET filtered (ScopeTests, Sql, DbOperationDuration); the rest runs in CI. The release skill's Go `Version` step and the SM13 pages stay open. |
| SM15 | Span granularity (SV-D12): measure per package (success, failure, forced retry) in Docker; apply planned actions, never hiding a failure (Go: SM7's error-only spans, not the `Omit*` options); record evidence; the Go gaps of Q10 are accepted (owner, 2026-12-07), any other gap the measurement finds goes to the owner; tell A66 that DB span counts per call change before span-family bounds are set | SM3–SM8 | SV12 | ✅ *Implemented 2026-12-09, not yet reviewed.* Measured (design SV-D12 "Measured 2026-12-09"). Applied: Python SQLAlchemy `connect`, Node.js `pg.connect` / `pg-pool.connect` and .NET Npgsql `CONNECT` / MySqlConnector `Open` spans exported only when they fail (failure tests first: refused connect, wrong password, failed statement; span, `error.type` and one record kept, sampled and not). Go `ext/otelsql`: SM7's actions verified, no change. Tests citing SV12: `go/ext/otelredis/sm15_test.go`, `go/ext/otelsql/mysqltest/db_test.go`, `python/tests/test_sm15_span_granularity.py`, `nodejs/packages/otel-helper-{sql,redis}/test/sm15.test.cjs`, `dotnet/.../Sm15SpanGranularityTests.cs`. Breaking rows B78–B80. *r14.1 (2026-12-09):* owner rulings Q15–Q19 applied (Go redisotel and Node.js ioredis connection spans only with a failed command, mysql2 pool failure span, SqlClient a documented gap, pg rule accepted; B81–B83) and review round 1 (M1, M2 measured and documented, L1–L6). *Closed 2026-12-10:* review rounds 2 and 3 (Go connection spans per command, background and Pub/Sub dials exported, ioredis buffer never drops an unended span, mysql2 silent-skip warning, Q20) found no BLOCKING/HIGH/MEDIUM left; Q15 dial ruling of 2026-12-10. Legs after round 3: go-tests full and otelredis `TestSV12*` `-race -count=5`, Node.js 24 and 22.15.0; .NET full and Python latest after round 2 (unchanged since). A66 told: DB span counts per call change. |
| SM16 | Core key inventory (SV-D13): per language, every semconv key and metric the core emits vs v1.45; Python system-metrics views for renamed names, `system.memory.state` values kept as upstream emits them, gap recorded (Q12), `process.runtime.cpython.*` reviewed; findings table in design SV-D13 | SM2 | SV13 | ✅ *Implemented 2026-12-09 (r12, owner rulings of 2026-12-09); independent review approved after one test fix, its findings applied the same day (r12.1: no state for psutil `NONE`, no `generation` label, `system.paging.usage` an UpDownCounter, uncallable callbacks warned, the `gc_count` replacement worded, the end-to-end test independent of the machine's sockets); confirmation of r12.1 open; not done.* *Closed 2026-12-09:* the r12.1 fixes have tests and the coordinator's reading, no later review; full Python legs on both contrib ends and a plain container pass. Python system metrics through a meter-provider wrapper (`python/staffops_otel_helper/_system_metrics.py`): v1.45 names, units, keys and values (SV-D13 tables), `process.runtime.*` not created, disabled-metric patterns on the old and the new name (`RENAMED_METRICS`), `OTEL_PYTHON_SYSTEM_METRICS_EXCLUDED_METRICS` also on the names; an application's own instance is no longer re-initialized; httpx and requests `network.peer.*` only for IP literals (`_http_peer.py`). Decisions of this task: `cpu.logical_number` 0-based, `family` and socket `type` dropped with counts summed, psutil `NONE` kept, `generation` kept, no switch for `process.runtime.*`. Tests `python/tests/test_sm16_system_metrics.py`; Python 3.10 / 3.13 lower (contrib 0.63b0) and 3.11 / 3.13 latest (0.67b1) green, coverage 97.32–97.55 %; one `/metrics` scrape each of Python (both ends) and .NET (thread-pool gauges, B70). Soak readers moved (`testing/k8s/soakcount.py`, `soakplatform.py`), not yet read on the cluster. Breaking rows B66–B71. Open: the independent review and refuter, the docs pages outside `python/` and `dotnet/` (SM13), `tools/trace-allow.txt` keeps `SV13` until the tests cite it |
| SM17 | Go HTTP and runtime on contrib v0.73.0 (SV-D14, SV-D15): server tracer-provider wrapper redacting every `url.query` value and the parts that may hide one in the name (S2), the provider chosen before header extraction by extending A67's `contextParentHandler`; `httpClientSpanName`, `clientErrorTypeTransport` and the Labeler copy deleted, A56/A58 tests kept (the Labeler-precedence test rewritten), `CloseIdleConnections` kept; `ReadFrom` hook in the A40 handler, first 512 bytes through the hooked `Write` (S4); opt-in metrics by the order of SV-D14 item 4, per name, and the too-early warning (S3); diagnostics lines for the removed switches; `go.memory.used` attribute test; client and server metric labels read from a demo run into the SV-D14 table | SM2 (same commit), A67 (contract tasks) | SV14, SV15 | ✅ implemented and measured 2026-12-07, independent review approved 2026-12-07. **Review round 1 applied (r5.1):** `url.query` at most 2048 bytes (before: one request with 1 MB of `&` cost the batch), marked opt-in additions, the panic limit. **Still open: the client and server metric labels read from a demo run into the SV-D14 table (needs the cluster).** Query sweep: raw requests on a real server, sampled and not, with and without `traceparent`; nothing in sampler, processor, span, metric, error handler or diagnostics; otelhttp v0.73.0 has no `http/dup` mode. Stricter than SV-D14 item 3: a name with a malformed escape or an encoded `=`, `&`, `;`, `?`, `#` or `%` is `REDACTED` as a whole (`token%3Dsecret=1`, a query encoded twice, passed the allowed-character rule). `go/a67_test.go` unchanged and green. `WithHTTPOptInMetrics(true)` after a handler was built: the warning is per constructor (server or client names missing). Also changed, not in the breaking table: client Labeler attributes added during the request now reach its metric. B26 is right for `runtime` and `otelgrpc` only: the `otelhttp` scope keeps an empty `otel_scope_schema_url` |
| SM10 | Demo: seven app files and four demo test files to `messaging.system.name` (+ old key by default); `verify.py:1521`; fixtures regenerated; `expected.json` `go.b.db_client` → `pass`; soak file `sr10-gaps.json` (RPC, Go HTTP server and client rows, design "Demo, verify, soak"); A66 handoff (soak Collector span-metrics dimensions `rpc.status_code`, `messaging.system.name`; 41-boundary Go RPC histograms); demo run on `k8s01` with the observability reviewer's score (cells `e.edges`, `e.edge.db` confirm the Tempo version) | SM3–SM7, SM14, SM15, SM17 | SV6, SV10 | ✅ *Code part 2026-12-10 (6d6dc21), demo run 2026-12-10; observability score and findings recorded 2026-12-10 (below).* Apps: `messaging.system.name` always, `messaging.system` by the SV-D3 rule through one demo helper per language (Go `go/demo/internal/demokit/messaging.go`, Python `democommon.messaging_system`, Node.js `messagingSystem` in `nodejs/demo/lib/messaging.js`, .NET `DemoTelemetry.MessagingSystemTags`), the opt-in read once per process, each with the same 13-input opt-in table in its tests; the four listed demo tests plus `dotnet/demo/Tests/WorkerTests.cs`. `verify.py:1521` picks the PRODUCER by `messaging.system.name` (regression test `test_producer_is_picked_by_messaging_system_name`). `expected.json` Go `b.db_client` → `pass` (no xfail cell left). `sr10-gaps.json`: six `rpc_response_status_code` and four Go HTTP server `server_address`/`server_port` entries removed, `url_scheme` lists `go`, `python`. A66 hand-off: dated note in [`../soak-simulation/tasks.md`](../soak-simulation/tasks.md); `testing/k8s/verify.py` joined the soak `FREEZE_PATHS`. **Ordering:** deploy the SM10 images (tag `6d6dc21` or later) before any `verify.py demo` or end-of-window soak check: the new `verify.py` judges older images' producer spans FAIL on `e.trace`. **Demo run 2026-12-10** on k8s01, run `20261116t1812`, all twelve images `6d6dc21`, window [1796923226, 1796924126] (900 s, settle 120 s): `verify demo: NA 5, PASS 59; OK`. Go, Python, .NET: every cell PASS except the expected NA (Python `b.rpc_server`); Node.js the four expected NA b cells. Go `b.db_client` PASS (20 trace ids, 30/30 pairs resolve to DB CLIENT spans); `e.edges` and `e.edge.db` PASS in all four (messaging edge / linked CONSUMER traces 1.00, 1.00, 1.00, 0.99). Fixtures re-recorded (`verify.py record --service-version 6d6dc21`, all 16), no hand edits left. *Closed 2026-12-10:* the demo-run rulings of `sr10-gaps.json` (pool metrics) were applied that day (its note); SM17's SV-D14 table from this run's labels stays with SM17 ("Still open"). **Observability score 2026-12-10** (observability reviewer, run `20261116t1812`, images `6d6dc21`): overall go 9.6, python 9.6, node 9.7, dotnet 9.6; every PASS cell re-confirmed against the backends (Tempo, Prometheus, Loki). Findings and dispositions (owner rulings 2026-12-10): **F1** the service-graph edges come from the gateway Collector's `service_graph` connector (contrib v0.165.0), not Tempo, which runs no metrics generator: design "Demo, verify, soak" corrected (dated). **F2** the AG14/AG15 note at the top of `sr10-gaps.json` was stale (Python has `db.client.operation.duration`; .NET has `db_namespace` and `error_type` on it); refreshed, and semconv v1.45 makes `db.operation.name` Conditionally Required, not Required, on that metric (`docs/db/database-metrics.md` v1.45.0 notes [5], [6]). **Go DB address**: `ext/otelsql` gained `server.address` / `server.port` on DB spans and the duration metric (B84; `go/ext/otelsql/server.go`, the demo passes `WithServerAddress`), the four Go entries on `db_client_operation_duration_seconds_{count,sum}` left `sr10-gaps.json`. **Node.js DB record stack**: pg failure records carry `exception.stacktrace` (B86). **Python server address**: ASGI SERVER spans' `host:port` split (B85). **F5** Node.js span start times are whole milliseconds (`@opentelemetry/sdk-trace` 3.0.0 `dist/Span.cjs:44,54`): LOW, cosmetic, gap note in `nodejs/README.md` "Known differences". **F6** `db.npgsql.data_source` keeps host, port, database and user name while `db.user` is removed: INFO, docs note in `dotnet/README.md`. **F7** a platform Collector CR status note: hand-off to the platform owner only, no repo change. B84–B86 are unit- and CI-tested; their k8s01 measurement is the next demo run's (SM12 refuter or A66) |
| SM11 | MySQL probe (SV-D9, parameterized 1064): `testing/k8s/mysql/` manifests (MySQL by digest), probe images, `verify.py mysql`, `expected.json`; run on `k8s01`; per-language, per-check report here with reviewer scores; owner rules gaps | SM6–SM9, SM14, SM15 | SV9 | ✅ *Done 2026-12-10, pending CI for the review fixes.* ◐ *Phase 1 (code) 2026-12-10, run on k8s01 the same day (below):* `testing/k8s/mysql/probe.sh` (render, apply-db, run in waves of at most 2 Jobs, delete-jobs, delete; MySQL 8.4.11 by index digest, emptyDir, generated passwords in a file-mounted Secret, Service port 3307), seven variants (`go`, `python-pymysql`, `python-mysqlclient`, `python-sqlalchemy`, `node`, `dotnet-mc26`, `dotnet-mc30`), probe programs (`go/ext/otelsql/mysqltest/cmd/mysqlprobe`, `testing/k8s/mysql/{python,node,dotnet}/`), `testing/k8s/build-mysqlprobe.sh` (one image at a time, 5 GB disk guard), `verify.py mysql` (`testing/k8s/mysqlprobe.py`; cells span, per_call, failure, record, histogram, exemplar, edge) with `testing/k8s/mysql/expected.json` (predictions: all pass but the Node.js exemplar, n/a) and `testing/k8s/demo/test_verify_mysql.py`. Implementation choices: design SV-D9 note of 2026-12-10. *Run `sm11a` 2026-12-10 (images 4f9f3b7, k8s01, MySQL 8.4.11):* python-pymysql, python-mysqlclient, python-sqlalchemy, node, dotnet-mc26, dotnet-mc30: span, per_call, failure, record, histogram PASS in all six (one DB CLIENT span per statement, no pre-ping or connect span; 1062 and 1064 on spans and points; one ERROR record per failure; scope `StaffOps.OtelHelper.Sql`, .NET `MySqlConnector`); exemplar PASS in five (4–5 exemplars, all DB CLIENT spans), Node.js NA as expected; edge PASS in all six (`probe[database]=5`) on the verify rerun at 18:24 UTC (the Jobs ended 18:21 UTC). The first verify started 100 s after the last Job and missed the edges of the last four variants (window end before their flush): a timing error of the run, not a gap; `probe.sh` and the README now say to wait 3 min. *Run `sm11b` 2026-12-10 (Go image d477b32; bce0a44 gave Go `server.address`/`server.port`, 3387b33 fixed the probe's unused import, a phase-1 error that had failed the Go CI jobs of 4f9f3b7; Job ended 18:50 UTC, verify at 18:53 UTC):* go: span, per_call (one span per statement on the ErrSkip path without `interpolateParams`: no span for the skipped attempt), failure, record, histogram, exemplar (5/5 DB CLIENT spans), edge all PASS. All seven variants: 48 PASS and 1 NA (Node.js exemplar, as expected), no gap. MySQL and the Jobs deleted after the run (`probe.sh delete`). *Review 2026-12-10:* observability reviewer scores go 10, python-pymysql 10, python-mysqlclient 10, python-sqlalchemy 9.9, node 9.7, dotnet-mc26 9.0, dotnet-mc30 9.1; every check passed on the live backends. Findings and disposals (owner rulings of the same day, design SV-D9 note): (1) .NET MySqlConnector 2.x `server.port` was the text `"3307"`: fixed in `DbSpanRules` (parsed to an int) with a unit test; `verify.py mysql` now checks the OTLP type (the sm11a rerun shows mc26 `span` FAIL on the old image, as expected); (2) exception event: SV-D9 text corrected to "at most one, `exception.type` only"; (3) the .NET DB failure record gains `db.system.name`, `error.type`, `db.response.status_code` with a test; its severity text `Error` (others `ERROR`) is reported, not changed; (4) legacy keys on the duration metric differ per language (Go and Python `db_system` and `db_name`, Node.js `db_system`, .NET neither): gap noted in the design and the per-language READMEs, the root README sentence goes to the coordinator; (5) verify window: the metric cells end at least 150 s after the variant's root span, BLOCKED when verified too early; sm11a rerun: every edge PASS in one pass; (6) MySqlConnector 3.0 records with a code name only (B39): accepted gap, no change. The .NET fixes are not yet on an image or run on k8s01 |
| SM12 | Whole-change review: `code-review` on the combined diff, refuter on a clean clone (build, parity, demo verify); `testing/verify.sh`; spec_lint and trace_matrix green | SM10, SM11, SM16 | all | ☐ |
| SM13 | CHANGELOG (Unreleased): **first, as a prominent note, the upgrade order of B31: Go before .NET** (also in the .NET and Go READMEs and `CONSUMING.md`); B1–B77 under "Breaking — telemetry output changes", with B27's `url.query` exposure as the first Go line, marked as a security note, and B28 also in the Go upgrade steps; the Collector span-metrics dimensions under "Collector / platform prerequisites", ".NET requires OpenTelemetry ≥ 1.21 and DiagnosticSource ≥ 11.0.0, also on net10.0", a .NET security line for GHSA-6xq4-gr25-qg2x, the Go minimum versions of B18, and a correction of the migration advice at `CHANGELOG.md:225-226` (both switches are gone, SV-D15). Docs **last** (A50 rules): root README env table (`rpc`, `rpc/dup`, `messaging`, `messaging/dup` rows), per-language README/HOW-TO/TESTS (Go, from v0.73.0: `go/README.md:117` (`rpc/old`, `rpc/dup`), `:128` and `:161` (opt-in metrics, their order, direct otelhttp users who build before `Setup`), `:273-309` (status reading, `ReadFrom`), `:314-316` (span name, stale since A58), `:447` (runtime variable), schema URL row; `go/HOW-TO.md:117`, `:135-152` (Labeler, Transport type), `:190`, `:538`, `:851-854`; `parity/README.md:455`), package READMEs, `docs/site/library/overview.md` rows "URL redaction" (`:99`, Go now records `url.query`), "AWS attribute values" (`:100`), "HTTP opt-in metrics" (`:135`), "Python and Node.js gRPC" (`:84`), "Go SQL duration exemplars (A43)" (`:116`), a new row for the HTTP metric label differences (SV-D14 table), `docs/site/library/auto-instrumentation.md` (`:31` versions, `:71`, `:105` opt-ins), `docs/site/observe/signals/traces.md` (`url.query`), and gap rows (pool metrics, RPC buckets, MariaDB as `mysql`, .NET scope names, Go skip spans for other drivers, Python memory states), the scope-name table, AGENTS.md, `tools/regen_index.py` pages | SM12 | SV10 | ☐ |

## Effort estimate (refreshed 2026-12-07 for r4)

**An estimate, not a measurement**: dev-days, one developer, review loops
included. The r2 figures came from the dev review (S-M10); the later changes are
the author's and not reviewed.

| Task | r2 | r4 | Why it moved |
|---|---|---|---|
| SM0, SM1, SM16 | 2–3 | 2–3 | — |
| SM2 | ~1.5 | 3–4 | seven Go modules on contrib v0.73.0; the .NET bump with lock files |
| SM3 | 2–3 | 1–1.5 | no gRPC span and meter wrappers |
| SM17 | — | 2.5–3.5 | new (r4: +0.5, opt-in order, `ReadFrom` copy) |
| SM4 | 1.5 | 2 | `net.peer.*`, `rpc.user_agent` |
| SM5 | 1 | 1 | — |
| SM6 | 2–3 | 2–3 | — |
| SM7 | 2–3 | 3.5–4.5 | DSN rules, MySQL in compose and CI (r4: +1, error-only spans, test module) |
| SM8 | 3–4 | 4–5 | per-driver table, async, both call orders |
| SM9 | 1 | 1 | — |
| SM14 | 2 | 2 | — |
| SM15 | 3–5 | 3–5 | — |
| SM11 | 3–4 | 3–4 | — |
| SM10, SM12, SM13 | 2–3 | 3–4 | more soak, docs and CHANGELOG rows |
| **Total** | **26–35** | **≈ 33–44** | |

*Corrected 2026-12-07: r2's total said "≈ 25–32" plus 2–3; its rows add up to
24–32 plus 2–3.*

## Owner questions (SM-R) — all answered

*Updated 2026-12-07 (r4.1):* no question is open. Each entry keeps the reason the
recommendation gave.

| State | Questions |
|---|---|
| Decided by the owner, 2026-12-07 | Q1, Q2, Q4, Q11, Q12, Q13, Q14 |
| The spec's recommendation, adopted by the owner, 2026-12-07 | Q3, Q6, Q7, Q10 |
| Answered by ADR-018 | Q8 (R6: core 1.21.x), Q9 (R9: an upstream scope name that cannot be changed is documented) |
| Adopted from the recommendation under the owner's delegation, 2026-12-07 | Q5; also the remaining detail of Q8 (1.21.0, not the 1.22 release candidate) |


- **Q1** (SV-D3) **decided by the owner, 2026-12-07: yes.** Python and Node.js gRPC
  keep the 0.2.x keys by default next to the v1.45 keys (semconv transition plan; 0.2.x queries keep
  working; `rpc` removes them).
- **Q2** (SV-D4) **decided by the owner, 2026-12-07: yes.** AWS keeps
  `messaging.system` by default next to `messaging.system.name` (the same rule; departure from the
  messaging SHOULD limited to an addition).
- **Q3** (SV-D5) **the recommendation, adopted by the owner, 2026-12-07:** the
  pool-metric gaps are accepted (no `db.namespace`; the pre-stable
  families of Go redisotel and MySqlConnector kept whole, incl.
  `connections.max`; mysql2 none), documented, with the promotion trigger.
- **Q4** (SV-D6) **decided by the owner, 2026-12-07: accepted.** RPC buckets follow
  upstream: with v0.73.0, 41 boundaries in Go, about 2.6 times the series per RPC
  histogram (the gRPC recommendation; a view can reduce it), with the series count
  checked in A66.
- **Q5** *(adopted from the recommendation under the owner's delegation,
  2026-12-07: yes)* (SV-D7) Go A43: span duration as the value? *Recommend yes* (the
  difference is XSAM attribute work, unmeasured; the exemplar fix is the goal).
- **Q6** (SM6) **the recommendation, adopted by the owner, 2026-12-07:** the .NET
  MySqlConnector floor stays 2.6.x; test 2.6 and 3.0, normalize `error.type` to the MySQL error number in both.
- **Q7** (SV-D8) **the recommendation, adopted by the owner, 2026-12-07:** Python
  drops dbapi's `db.client.response.returned_rows` and reports MariaDB as `mysql` (no other language emits
  the metric; drivers cannot tell MariaDB).
- **Q8** *(answered by ADR-018 R6, "1.21.x"; 1.21.0 adopted from the
  recommendation under the owner's delegation, 2026-12-07)* (SM2) .NET core: *recommend 1.21.0* (stable; 1.22.0-rc.1 is a release
  candidate).
- **Q9** *(answered by ADR-018 R9 as amended 2026-12-05: documented)* (SV-D11) .NET driver and contrib source names: *recommend documented
  exceptions* (re-creating activities changes sampling and parenting; large).
- **Q10** (SV-D12) **the recommendation, adopted by the owner, 2026-12-07.** Go: per-attempt spans under `ErrBadConn` retries,
  `ErrSkip` spans of drivers other than MySQL, and MySQL's rare skips with
  interpolation on (SV-D7 a3) are accepted as gaps for
  0.3.0 (a `*sql.DB` wrapper is large), promotion trigger below.
- **Q11** (SV-D7, SV-D8) **approved personally by the owner, 2026-12-07, for tests
  only, never shipped** (`steering/licensing-clean-room.md` requires the owner's yes).
  Test-only drivers: mysqlclient (GPL-2.0), psycopg and
  psycopg2 (LGPL) in the Python test image, and `go-sql-driver/mysql` (MPL-2.0)
  in the separate test module `go/ext/otelsql/mysqltest`. Nothing is shipped and no
  consumer inherits a version (r3 had the Go driver in `ext/otelsql/go.mod`).
- **Q12** (SV-D13) **decided by the owner, 2026-12-07: keep the old values.** Python
  `system.memory.state` keeps upstream's deprecated values and the gap is recorded (a view cannot compute `available`;
  re-recording memory metrics is out of proportion), renames via views.
- **Q13** (SV-D1) Go contrib v0.73.0: **decided by the owner, 2026-12-07: bump all
  of Go contrib**, `otelhttp` and `runtime` included, not only `otelgrpc` and
  `otelaws` (the reviewer's recommendation). Consequences: SV-D1 item 3, SV-D3,
  SV-D4, SV-D6, SV-D14, SV-D15, B18–B26. The r2 gRPC span wrapper is the reversal.
- **Q14** (SV-D14) **decided by the owner, 2026-12-07: Go server `url.query`:
  redact every value** (as .NET), not only the ten contract names (as Python and
  Node.js). Cost: query values are not searchable in Go.

## Owner questions from SM15 (answered by the owner, 2026-12-09)

The SM15 measurement (design SV-D12, "Measured 2026-12-09") found these gaps; no
planned action covered them. *Answered 2026-12-09:* the rulings follow each entry;
applied in design SV-D12 r14.1.

- **Q15** (SV-D12, Go redisotel) Dial and handshake spans: the first command of a
  new connection exports `connect` and the handshake (`HELLO`, `CLIENT`, `CLIENT`)
  next to its own span; Redis 7.4 refuses one optional `CLIENT` command, an ERROR
  span without a record in a successful call; a refused server with `MaxRetries: 1`
  gives ten ERROR `connect` spans and the failed command. The command's span and
  record already carry a dial failure (`call.go` `isOwnWork`). Options: (a) keep
  (document, as now); (b) export the dial and handshake spans only when the command
  fails; (c) never export them (the command reports the failure).
  **Answered 2026-12-09: (b)**, keyed on the helper's tracer, buffer bounded (16 per client). B81.
  *Round 3 (2026-12-10, review M1/M2):* applied to the handshake only, held by its command. A dial
  runs in go-redis's own goroutine with `context.Background()` and may serve another waiting
  command (`internal/pool/pool.go` `queuedNewConn`, v9.23.0), so it belongs to no command and is
  exported as before. **Answered 2026-12-10 (owner):** dials are exported always; the handshake
  follows (b), held by its own command. Per-client holding is rejected.
- **Q16** (SV-D12, Node.js ioredis) ioredis traces its own `connect`, `HELLO`,
  `CLIENT`, `CLIENT`, `INFO` on every (re)connect, and one `connect` per reconnect
  attempt while the server is down (seven in a 2-retry refused run). The command is
  one span. Same options as Q15. node-redis: one `connect` span per explicit
  `client.connect()`, none on reconnect (kept: it is the call's span).
  **Answered 2026-12-09: (b)**, as Q15; an explicit `client.connect()` keeps its span. B82.
- **Q17** (SV-D12, Node.js mysql2) A `pool.query()` whose pool cannot open a
  connection has no span, no record and no point (instrumentation-mysql2 starts no
  span; the failure reaches only the application). Not caused by a suppression, but
  a hidden failure SV12's last rule speaks of. Options: (a) document (done in
  `nodejs/HOW-TO.md`); (b) a helper span or record for a pool connect failure.
  **Answered 2026-12-09: (b)**, a helper ERROR span, one record and one point, sampled or not;
  one span when upstream has one. B83.
- **Q18** (SV-D12, .NET SqlClient) Not measured: no SQL Server in
  `testing/docker-compose.yml` and no SqlClient package in the test project
  (adding either is a dependency decision). SqlClient's configurable retry and a
  failed `Open` (the instrumentation has no open activity) stay unproved.
  **Answered 2026-12-09: documented as a gap** (SV-D12, dotnet README and HOW-TO).
- **Q19** (SV-D12, Node.js pg) The one-failure-one-span rule for a pool connect
  compares the text instrumentation-pg records (its sanitized message: type and
  code): a pool connect failing with the same text as its own `pg.connect` is not
  exported. Accept, or keep both spans (two records for one refused call)?
  **Answered 2026-12-09: accepted.**
- **Q20** (SV-D12, .NET, review M2) Exemplars that the drivers (MySqlConnector pool
  instruments, Npgsql bytes read/written) and the runtime (`dns.lookup.duration`) record
  while a dropped connection open is `Activity.Current` link to a span that is never
  exported. Keeping every open such an exemplar names would keep every MySqlConnector open.
  **Answered by the owner 2026-12-09: accepted as a documented known effect** (no code
  change; SV-D12 r14.1, dotnet README and HOW-TO).

## Promotion triggers (deferred work)

- *(Fired 2026-12-05, promoted by Q13: "Go contrib v0.73.0 released" is now SM2,
  SM3 and SM17.)*
- **otelhttp replaces `OTEL_GO_X_HTTP_METRICS_OPTIN`** (the metrics API gets an
  opt-in parameter): remove the helper's environment write (SV-D14 item 4).
- **otelhttp sets `error.type` on server spans and metrics**: delete the A40
  handler.
- **.NET contrib with #6071 released**: bump; delete SM6's rename.
- **Python/Node.js contrib gRPC writes `rpc.status_code`**: delete the helper
  write; parity cases stay.
- **XSAM releases PR 670**: SV-D7 reversal.
- **instrumentation-mysql2 records the histogram**: delete SM9's instrument.
- **Pool-metric incident**: re-record pool gauges (SV-D5).
- **A Go service hits `ErrBadConn` retry spans or a non-MySQL `ErrSkip` driver in
  an investigation**: `*sql.DB`-level wrapper (Q10).
- **.NET core moves past 1.21** (a newer core declares a newer schema): the .NET
  literal moves with the cross-language literal, or a recorded difference.

## Review r1 dispositions (2026-12-05)

Spec review (ids as in the review) and dev review part A (`S-` ids).

| Finding | Disposition | Where |
|---|---|---|
| X1 / S-H1 BLOCKING MySQL `ErrSkip` | Applied: MySQL `SpanFilter`, `DisableErrSkip: false` + swallow, no point, `OmitConnPrepare`, fake-driver and real-MySQL tests; other drivers' skip span a residual (Q10) | design SV-D7 item 3, SV-D12; SV6; SM7 |
| S-B1 BLOCKING Go gRPC status rename | Applied: context-held `ReadWriteSpan` wrapper overriding `SetAttributes`; owner-gap alternative is the reversal | design SV-D3; SM3 |
| H1 messaging transition misstated | Applied: reframed as a departure from a SHOULD by R10; one rule with RPC | requirements correction 1; SV-D3, SV-D4; Q2 |
| H2 Python/Node.js RPC keys | Applied: `rpc.system.name` always; `rpc` mode drops legacy keys and sets the stable `rpc.method` | SV2; SV-D3; SM4, SM5; parity |
| H3 dbapi unsampled attributes | Applied: keep dbapi's point, rewrite via meter wrapper through `wrap_connect(meter_provider=)` | SV-D8 item 3; SM8 |
| H4 scope rename vs scope-filter | Applied: emitted name; upstream patterns stop matching; cross-spec case owned by scope-filter | SV11; SV-D11; parity table |
| H5 / S-M4 metric paths | Applied: one rule, all helper-controlled metric paths re-scoped | SV-D11; SM14 |
| H6 Go v1.48 effects | Applied: log global move, stdout diff (B15), shutdown tests, MVS line | SV1; SV-D1; SM2 |
| M1 `connections.max` schema map | Applied: conscious departure recorded | SV4; SV-D5; Q3 |
| M2 / S-H2 Python pool names per leg | Applied: feature-detect, both legs, B8 version-dependent | SV4; SV-D5; SM4 |
| M3 parity `rpc` env vs Python HTTP | Applied: `http,rpc`, `http,rpc/dup` | parity table |
| M4 SV10 vs ADR-018 | Applied | SV10; SM1 |
| M5 SM13 list | Applied: B1–B18 | SM13 |
| M6 soak files | Applied | design "Demo, verify, soak"; SM10 |
| M7 unsampled exemplar acceptance | Applied | SV6; SV-D7 item 4 |
| M8 SV12 overreach | Applied | SV12 |
| M9 double-span gaps | Applied: pre-ping, asyncio, two mechanisms | SV-D8 item 4; SM8 |
| M10 .NET no `messaging/dup` | Applied: processor writes the old key | SV-D4; SM6 |
| M11 Node.js pinned versions | Applied: pinned versions cited; no contrib bump in A64 | design "What each language emits" |
| M12 / S-M6 scope schema URLs | Applied: keep upstream's on re-scoped scopes; 1.45.0 on helper-owned | SV11; SV-D11 |
| M13 R10 core-emitted keys | Applied as tasks (owner intent): botocore and .NET AWS legacy keys (SM4, SM6), SV13/SV-D13/SM16 for Python system metrics and an inventory; Go/.NET runtime metrics unchanged (out-of-scope row with evidence) | SV3, SV13; SV-D4, SV-D13 |
| LOW Tempo citation | Applied | design correction 6; "Demo, verify, soak" |
| LOW "microseconds" | Applied: unmeasured | SV-D7 trade-offs |
| LOW demo tests | Applied | SM10 |
| LOW SV11 ruling in ADR-018 | Noted: the coordinator amends ADR-018 | — |
| LOW Go bucket advice in SM7 test | Applied | SV6; SM7 |
| LOW Python already-instrumented | Applied (with S-H5) | SV7; SV-D8 item 2 |
| LOW carry the method | Applied (with S-M9) | SV-D7 item 1 |
| LOW .NET literal tied to core | Applied: promotion trigger | promotion triggers |
| LOW Q order | Applied | open questions |
| S-H3 dbapi drop view keyed on scopes | Superseded: no view; meter wrapper | SV-D8 item 3 |
| S-H4 Node.js contrib api peer range | Applied: A64 bumps no Node.js contrib; noted | design "What each language emits" |
| S-H5 Python auto-enable | Applied: detection, warning, B10 | SV7; SV-D8 item 2 |
| S-H6 Python test infra, licenses | Applied; licenses → Q11 | SV-D8 item 6; SM8 |
| S-M1 .NET core 1.21 details | Applied | SV-D1 item 2; SM2; B18 |
| S-M2 disabled-metrics after rename | Applied | SV4; SV-D5; SM5, SM6 |
| S-M3 Go ext-local code | Applied | SV-D7; SV-D11 |
| S-M5 version source | Applied | SV-D11; SM14 |
| S-M7 Python/Node.js deletion mechanics | Applied | SV-D3; SM4, SM5 |
| S-M8 old-generation metrics in `rpc/dup` | Applied: passed through, B4 note | SV2; SV-D3 |
| S-M9 statement detection | Applied | SV-D7 item 1 |
| S-M10 effort | Applied | "Effort estimate" |
| S-M11 `[OtelHelper]` prefix | Applied | SV7; SV-D8 item 2 |
| LOW Node `-redis`/`-aws` already wrap | Applied | design correction 5; SV-D11 |
| LOW SV-D1 reversal vs `resource.go` test | Applied | SV-D1 reversal |
| LOW Go MVS forces v1.48 | Applied | SV-D1; B18 |
| LOW Node semconv floor | Applied | SM2 |
| LOW Python `messaging/dup` may duplicate other contrib keys | Noted: botocore does not use contrib's messaging mode (r1 research); the helper writes the keys itself; SM4 tests that the token changes no other key | SM4 |
| LOW botocore lower leg `aws_sqs` | Applied: either value accepted | SV3; SV-D4 |
| LOW .NET propagation-only activities | Applied | SV-D12 .NET row |
| Cross X1 (scope-filter protection depends on SM14) | Applied | SV-D11; SM14 |
| Cross X2 shared non-recording helper | Applied | SV-D8 item 4 |
| Cross X3 Python order re-scope then filter | Applied | SV-D11 |
| Found in r2: Collector span-metrics dimensions on renamed keys | Added | design "Collector span-metrics dimensions"; SV10; SM10, SM13 |

## Review round 2 dispositions (2026-12-07)

Findings on r2, 2026-12-05.

| Finding | Disposition | Where |
|---|---|---|
| B1 BLOCKING unsampled method channel | Applied: the method travels in the span name; test with an unsampled remote parent | SV-D7 items 1, 4; SV6; SM7 |
| B2 BLOCKING dbapi code unknown at record time | Defect applied, remedy argued: no deferral; the histogram wrapper reads the exception being raised (`sys.exc_info()`), measured on a copy of dbapi's code shape on four CPython versions, not on contrib itself; deferral is the fallback | SV-D8 item 3; SV7; SM8 |
| H1 contrib v0.73.0 released | Applied, wider than recommended: owner ruling Q13 bumps all of contrib | SV-D1, SV-D2, SV-D3, SV-D4, SV-D6, SV-D14, SV-D15; SV1, SV14, SV15; SM2, SM3, SM17 |
| H2 psycopg factories and targets | Applied: per-driver table; `cursor_factory` and `AsyncConnection` tests | SV-D8 items 2, 4, 6; SV7; SM8 |
| M1 MySQL DSN and `ErrSkip` with interpolation | Applied, plus a net that keeps the point after a wrong prediction | SV-D7 item 3; SV6; Q10 |
| M2 key on the `rpc/dup` metrics | Applied to the reversal text; moot with the bump | SV-D3 reversal |
| M3 two schema URLs under one scope | Applied: 1.45.0 on every owned or rewritten instrument | SV-D11; SV11 |
| M4 .NET bump list and ownership | Applied: SM2 owns it; full list, lock files, `:609`; dependency removed | SV-D1 item 2; SV1; SM2 |
| M5 MySQL for Go tests, MPL-2.0 | Applied | SV-D7 item 5; SM7; Q11 |
| M6 already-instrumented detection | Applied: wrapt proxy origin and the instrumentor flag; both orders tested | SV-D8 item 2; SV7; SM8 |
| M7 `net.peer.*`, `rpc.user_agent` | Applied for Python SERVER spans; argued for Node.js: instrumentation-grpc 0.300.0 writes neither (`instrumentation.ts:498-505`) | SV-D3 table, SV-D13; SV2; SM4 |
| LOW `soakextras.py` citation | Applied | design "Demo, verify, soak"; SV10; SM10 |
| LOW `verify.py:1521` wording | Applied | design "Demo, verify, soak" |
| LOW SV-D3 departs from the RPC SHOULD | Applied | SV-D3 justification |
| LOW otelslog v0.21.1 | Applied | SV-D1 item 3; SM2 |
| LOW D1.c and resource-merge tests on otel v1.48.0 | Applied | SV-D1 item 3; SM2 |
| LOW private `_CONNECTION_ATTRIBUTES` seams | Applied: all private names listed | SV-D8 item 2 |

## Review of r3 (2026-12-07, applied in r4)

| Finding | Disposition | Where |
|---|---|---|
| S1 BLOCKING failed PREPARE invisible | Applied: prepare, rows and connect are error-only spans. Only a failed prepare gives a duration point: a fetch error follows a statement that has its point, and connect never had one (owner ruling R5). `reset_session` stays omitted, with the reason | SV-D7 3c, 4; SV-D9; SV-D12; SV6, SV9, SV12; SM7, SM11, SM15; B14, B16 |
| S2 secrets in the name part | Applied. The `;` / `?` condition is covered by the allowed-character rule; claim reworded | SV-D14 item 3; SV14; SM17 |
| S3 user's upstream variable overridden | Applied, per name; the user's value is read before the helper's first write, so a second `Setup` is right too | SV-D14 item 4; SV14; SM17 |
| S4 implicit 200 on a failed first write | Applied | SV-D14 item 2; SM17 |
| S5 dbapi label set | Applied; the comparison uses an explicit port, since SQLAlchemy reads the port from the URL | SV-D8 item 3; SV7; SM8 |
| S6 missing breaks | Applied: B27–B30; B27's exposure is the first Go line | breaking table; SV10, SV14; SM13 |

Found while applying them: the MySQL test driver in `ext/otelsql/go.mod` would have
raised consumers' driver version, so the tests get their own module. SV-D14 item 3
was checked against A67's current shape: the handler has to be extended, not only
reused.

## Upstream re-check J2 (2026-12-07, applied in r4.2)

| Finding | Disposition | Where |
|---|---|---|
| J2-H1 .NET `traceparent` flags rejected by Go otel ≤ v1.41.0 | Applied; owner: documented upgrade order, no propagator change. Narrowed: only `03` is rejected, `02` is accepted. Widened: newer Go services forward the flag, so an older Go service behind them is hit too | SV-D1 ".NET effects"; B31; SV1, SV10; SM2, SM13 |
| J2-M1 DiagnosticSource floor | Applied; messaging MQ-D24 and MX11 cite `Activity.cs` at v11.0.0 | B18; SM13 |
| J2-M2 other 1.21 effects | Applied | SV-D1 ".NET effects"; B32, B33; SM2 |

**Not verified in r3 and r4** (no build, no container): that the Go modules build and
pass on otel v1.48.0 with contrib v0.73.0, XSAM v0.44.0 and redisotel v9.23.0;
that a mix with contrib v0.72.0 builds (the reversals); the error-only spans and the
MySQL codes against a server; the stdout exporter
output; the exception read of SV-D8 against real contrib; default-port
`server.port` on client metrics in Python, Node.js and .NET; whether the .NET
1.21 instrumentations record RPC metrics.
