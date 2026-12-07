# Semantic conventions v1.45 migration — tasks

**Status**: r2 — not yet re-reviewed (2026-12-05). Spec:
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

| Task | Description | Depends on | Requirement | Status |
|---|---|---|---|---|
| SM-R | Re-review of r2 (`spec-refuter` + `dev`); re-check cited upstream versions and lines on the day; owner answers Q1–Q12 | — | all | ◐ r1 reviewed 2026-12-04 (spec + dev part A), r2 written 2026-12-05 |
| SM0 | `SV` in `tools/trace_matrix.py` `ID_PATTERN` and its tests, `tools/trace-allow.txt` entries for uncited SV ids (removed as tests cite them); same change as SM1 | SM-R | SV10 | ☐ |
| SM1 | Parity: expect keys `resource_schema_url`, `server_span_attrs` / `client_span_attrs` in the README schema and four validators/runners; cases of design "Parity cases" (env `http,rpc` / `http,rpc/dup`); `xfail:SM2`…`xfail:SM6` until each language lands, none left at 0.3.0 final without an owner ruling (SV10); notes moved to v1.45.0; README "Rules the fixture cannot express" | SM0 | SV1, SV2, SV10 | ☐ |
| SM2 | Schema `1.45.0` in four languages (SV-D1). Go: otel v1.48.0, imports `semconv/v1.45.0`, `otel/log/global` → `otel.SetLoggerProvider`/`GetLoggerProvider`, stdout exporter output diff (B15), shutdown tests re-run, full suite incl. ext modules and demo. .NET: with or after core 1.21.0 and contrib set (AWS 1.21.0, SqlClient 1.21.0, StackExchangeRedis 1.21.0-beta.1); C6 test flipped, foreign-schema test kept, comments; release-skill .NET SDK-bump checklist. Node.js lock `@opentelemetry/semantic-conventions` 1.45.0 (floor `^1.44.0` stays). Python caps to include SDK 1.46.x / contrib 0.67b1, lower leg kept, `ci/latest.txt`, `ci/lower.txt` | SM1, .NET core 1.21 bump | SV1 | ☐ |
| SM3 | Go: context-held `statusKeySpan` wrapper in the stats-handler wrapper (SV-D3) with tests (`spanErrorType`, an app `ReadOnlySpan` assertion, `SpanFromContext(ctx).TracerProvider()` unchanged, children parent correctly, non-recording untouched), `errortype.go:259-268` rationale rewritten; otelgrpc meter wrapper renaming the status key (old-generation instruments passed through); `exception_detail_test.go`; AWS keys by the SV-D3/SV-D4 rule (`ext/otelaws/aws.go:72,105,369,374`); citations in `ext/otelsql`, `ext/otelredis` | SM2 | SV2, SV3, SV5 | ☐ |
| SM4 | Python: gRPC wrapper filters start attributes and writes, `rpc.status_code`, `rpc.system.name`, `rpc` / `rpc/dup` rule incl. `rpc.method`; `_exception_detail.py` keys; AWS keys and values, botocore legacy keys mapped (SV-D4); `_attach_engine` feature-detect, both contrib legs tested (SV-D5); citations | SM2 | SV2, SV3, SV4, SV5 | ☐ |
| SM5 | Node.js: `GrpcServerStatusProcessor.onEnding` for every gRPC span (OK and ERROR, CLIENT and SERVER), `rpc.status_code`, `rpc.system.name`, `rpc` rule with key deletion and `rpc.method`; `exception-detail.ts`; AWS keys; pg `.max` → `.limit` in `dbMeterProvider`, disabled-metrics both names; citations | SM2 | SV2, SV3, SV4, SV5 | ☐ |
| SM6 | .NET: processor rename to `rpc.status_code` (+ from `grpc.status_code`); measure the RPC metric source and key, rename or record (B4); `ServerFailures.cs:54,59`; Npgsql view `.limit` + `OTEL_HELPER_DISABLED_METRICS` both names (case); AWS `V1_45_0`, re-measure vs A30, map `http.status_code` / `aws.queue_url`, `messaging.system` by the SV-D3 rule (no upstream dup); MySqlConnector 3.0.x leg next to 2.6.x (`error.type` source, A55 deferral re-checked); citations | SM2 | SV2, SV3, SV4, SV5 | ☐ |
| SM7 | Go A43 + `ErrSkip` (SV-D7): method side channel, outermost span layer recording at `End`, helper histogram, drop XSAM statement points, MySQL `SpanFilter`, `DisableErrSkip: false` with the swallow rule, `OmitConnPrepare`; tests of SV-D7 item 4 (capturing meter, `trace_based` sampled/unsampled, fake `ErrSkip` driver, real MySQL parameterized statement, XSAM-order guard, bucket advice); close A43's Go part in the contract tasks | SM3 | SV6 | ☐ |
| SM8 | Python DB-API (SV-D8): extra; `wrap_connect` per importable driver with tracer and meter wrappers; already-instrumented detection and warning; meter wrapper (re-scope, no `db.operation.name`, `error.type` from the span wrapper's code, no `returned_rows`); double-span spike (contextvar vs connection mark), `pool_pre_ping` and asyncio tests; socket address; test infra (compose `depends_on`, build deps, binary wheels) after Q11 | SM4, Q11 | SV7 | ☐ |
| SM9 | Node.js mysql2 histogram (SV-D10) with tests against real MySQL; README line replaced | SM5 | SV8 | ☐ |
| SM14 | Scope names (SV-D11): re-scope every tracer and meter provider the opt-ins pass (Go ext-local wrappers incl. redisotel `InstrumentMetrics` and XSAM `RegisterDBStatsMetrics`; Python SQLAlchemy pool meter and helper meter; Node.js `db.ts`), upstream schema URL kept, version source per language with a test; scope-keyed rules updated; .NET table per Q9; hand the scope-filter cross-spec case to scope-filter (SFT, after SM14) | SM3–SM6 | SV11 | ☐ |
| SM15 | Span granularity (SV-D12): measure per package (success, failure, forced retry) in Docker; apply planned actions; record evidence; owner rules gaps (Q10); tell A66 that DB span counts per call change before span-family bounds are set | SM3–SM8 | SV12 | ☐ |
| SM16 | Core key inventory (SV-D13): per language, every semconv key and metric the core emits vs v1.45; Python system-metrics views for renamed names, `system.memory.state` per Q12, `process.runtime.cpython.*` reviewed; findings table in design SV-D13 | SM2 | SV13 | ☐ |
| SM10 | Demo: seven app files and four demo test files to `messaging.system.name` (+ old key by default); `verify.py:1521`; fixtures regenerated; `expected.json` `go.b.db_client` → `pass`; soak files `sr10-gaps.json`, `soakextras.py`; A66 handoff (soak Collector span-metrics dimensions `rpc.status_code`, `messaging.system.name`); demo run on `k8s01` with the observability reviewer's score (cells `e.edges`, `e.edge.db` confirm the Tempo version) | SM3–SM7, SM14, SM15 | SV6, SV10 | ☐ |
| SM11 | MySQL probe (SV-D9): `testing/k8s/mysql/` manifests (MySQL by digest), probe images, `verify.py mysql`, `expected.json`; run on `k8s01`; per-language, per-check report here with reviewer scores; owner rules gaps | SM6–SM9, SM14, SM15 | SV9 | ☐ |
| SM12 | Whole-change review: `code-review` on the combined diff, refuter on a clean clone (build, parity, demo verify); `testing/verify.sh`; spec_lint and trace_matrix green | SM10, SM11, SM16 | all | ☐ |
| SM13 | CHANGELOG (Unreleased): B1–B18 under "Breaking — telemetry output changes", the Collector span-metrics dimensions under "Collector / platform prerequisites", ".NET requires OpenTelemetry ≥ 1.21", Go otel v1.48.0 for consumers. Docs **last** (A50 rules): root README env table (`rpc`, `rpc/dup`, `messaging`, `messaging/dup` rows), per-language README/HOW-TO/TESTS (Go `rpc/dup` notes, `go/README.md:117`, `HOW-TO.md:190,851`), package READMEs, `docs/site/library/overview.md` gap rows (pool metrics, RPC buckets, MariaDB as `mysql`, .NET scope names, Go skip spans for other drivers, Python memory states), the scope-name table, AGENTS.md, `tools/regen_index.py` pages | SM12 | SV10 | ☐ |

## Effort estimate (recorded 2026-12-05, dev review r1 S-M10)

Unmeasured until done; dev-days, one developer, review loops included:

| Task | Estimate |
|---|---|
| SM2 | ~1.5 |
| SM3 | 2–3 |
| SM4 | 1.5 |
| SM5 | 1 |
| SM6 | 2–3 |
| SM7 | 2–3 |
| SM8 | 3–4 |
| SM9 | 1 |
| SM14 | 2 |
| SM15 | 3–5 |
| SM11 | 3–4 |
| SM10, SM12, SM13 | 2–3 |
| **Total** | **≈ 25–32** (SM16 and SM0/SM1 not in the reviewer's figure: add ≈ 2–3) |

## Open questions for the owner (SM-R)

Each with the spec's recommendation.

- **Q1** (SV-D3) Python and Node.js gRPC: keep the 0.2.x keys by default next to
  the v1.45 keys? *Recommend yes* (semconv transition plan; 0.2.x queries keep
  working; `rpc` removes them).
- **Q2** (SV-D4) AWS: keep `messaging.system` by default next to
  `messaging.system.name`? *Recommend yes* (the same rule; departure from the
  messaging SHOULD limited to an addition).
- **Q3** (SV-D5) Accept the pool-metric gaps (no `db.namespace`; the pre-stable
  families of Go redisotel and MySqlConnector kept whole, incl.
  `connections.max`; mysql2 none)? *Recommend yes*, documented, with the
  promotion trigger.
- **Q4** (SV-D6) RPC buckets follow upstream? *Recommend yes.*
- **Q5** (SV-D7) Go A43: span duration as the value? *Recommend yes* (the
  difference is XSAM attribute work, unmeasured; the exemplar fix is the goal).
- **Q6** (SM6) .NET MySqlConnector floor: *recommend keep 2.6.x*, test 2.6 and
  3.0, normalize `error.type` to the MySQL error number in both.
- **Q7** (SV-D8) Python: drop dbapi's `db.client.response.returned_rows` and
  report MariaDB as `mysql`? *Recommend yes to both* (no other language emits
  the metric; drivers cannot tell MariaDB).
- **Q8** (SM2) .NET core: *recommend 1.21.0* (stable; 1.22.0-rc.1 is a release
  candidate).
- **Q9** (SV-D11) .NET driver and contrib source names: *recommend documented
  exceptions* (re-creating activities changes sampling and parenting; large).
- **Q10** (SV-D12) Go: per-attempt spans under `ErrBadConn` retries and
  `ErrSkip` spans of drivers other than MySQL: *recommend accept as gaps* for
  0.3.0 (a `*sql.DB` wrapper is large), promotion trigger below.
- **Q11** (SV-D8) Test-only drivers: mysqlclient (GPL-2.0), psycopg and
  psycopg2 (LGPL) in the Python test image only, nothing shipped. *Recommend
  approve* (`steering/licensing-clean-room.md` requires the owner's yes).
- **Q12** (SV-D13) Python `system.memory.state` deprecated values: *recommend
  keep upstream values and record the gap* (a view cannot compute `available`;
  re-recording memory metrics is out of proportion), renames via views.

## Promotion triggers (deferred work)

- **Go contrib v0.73.0 released**: bump; delete SM3's context wrapper and meter
  rename if no-ops; apply the otelhttp breaking changes (span name, opt-in
  metrics env, client `error.type`, `server.address`); CHANGELOG the otelgrpc
  `rpc/old` / `rpc/dup` removal and the bucket change.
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

## Open review findings (2026-12-05, to apply in the next revision)

Draft state: committed so the work is not lost; **not ready to implement**. Remove a
line only with a disposition note.

Round 2 on r2.

- **B1 (BLOCKING), SV-D7 item 1**: the method side channel cannot see unsampled spans: XSAM runs `AttributesGetter` only when recording and passes only the kind at start (utils.go:133-155 @v0.44.0). Carry the method through the span-name formatter. Test: unsampled remote parent gives one point per statement.
- **B2 (BLOCKING), SV-D8 item 3**: dbapi records its metric before the exception reaches the helper (dbapi/__init__.py ~905-910 @0.67b1), so the driver code is unknown at record time. Defer the point to span end in that span's context. Tests: sampled and unsampled failures.
- **H1 (HIGH)**: Go contrib v0.73.0 was released on 2026-12-05 and already renames the gRPC status key, uses the gRPC buckets, drops `rpc/old` and `rpc/dup`, and moves otelaws to `messaging.system.name`; its otelhttp has breaking changes. Every "v0.73 is unreleased" statement is stale. New owner question **Q13**: bump otelgrpc and otelaws (and otelslog v0.21.1) now and keep otelhttp and runtime on v0.72.0 (reviewer's recommendation; the SV-D3 span wrapper becomes the reversal), or stay on v0.72.0. SM2 must prove the mix builds.
- **H2 (HIGH), SV-D8 items 2 and 4**: the wiring drops psycopg2's and psycopg's own integration factories and wrap targets (psycopg2/__init__.py:248-256,330-345; psycopg :207-244). Use a per-driver table; tests with `cursor_factory` and `AsyncConnection`.
- **M1**: MySQL: mirror the driver's `readBool` and DSN split; `ErrSkip` still occurs with interpolation on (connection.go:359,420,424,439). Reword the "no span" claim.
- **M2**: the `rpc/dup` old-generation metrics carry `rpc.response.status_code`, not `rpc.grpc.status_code` (moot with the H1 bump).
- **M3**: one metric name under one scope with two schema URLs can collide in label-based backends. Declare 1.45.0 on every instrument the helper rewrites.
- **M4**: the .NET bump list is incomplete (StaffOps.OtelHelper.csproj:22-31, Tests.csproj:21); the C6 test flip also changes IdentityResourceTests.cs:609. **SM2 owns this bump**: remove "owned by A62" from SV-D1 and the bump from SM2's dependencies; add the demo lock files.
- **M5**: SM7 needs MySQL in compose `go-tests` and CI; Q11 also covers go-sql-driver/mysql (MPL-2.0, test-only).
- **M6**: Python "already instrumented" detection is too weak: detect the wrapt proxy, test both call orders.
- **M7**: the SV13 inventory misses `net.peer.*` and `rpc.user_agent` on Python and Node.js gRPC spans.
- **LOW**: `soakextras.py` citations (the keys are only in `sr10-gaps.json`); verify.py:1521 wording; SV-D3 should say it departs from the RPC SHOULD; otelslog v0.21.1; re-run D1.c and resource-merge tests on otel v1.48.0; list the private `_CONNECTION_ATTRIBUTES` seams.
