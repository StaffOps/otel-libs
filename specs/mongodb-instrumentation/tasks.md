# MongoDB instrumentation — tasks

**Status**: draft **r4.1, 2026-12-05 — not yet re-reviewed** (r4 reviewed
2026-12-04 by `observability` and `spec`; MT1). Spec: [requirements](requirements.md), [design](design.md).
Contract row: A47. Versioning: ADR-017 (Accepted, owner 2026-11-30) as
amended for `0.3.0` by
[ADR-018](../decisions/ADR-018-0.3.0-scope-expansion.md) (owner
2026-12-04). **Ships in `0.3.0`, four languages** (owner ruling R1 of
2026-12-04; the freeze reopened by the contract design D10 correction of
2026-12-04).

> *Amended 2026-12-04 (R1, R9, R10, R14; ADR-018; review findings of
> 2026-12-04):* r3 said "**Nothing here starts before `0.3.0` final**
> (owner ruling 2026-11-30), except MT1 and MT2", and MT0 / MT10 depended
> on "`0.3.0` final". Superseded: the work is part of `0.3.0`, so those
> dependencies are removed. MT9 (.NET) is unparked and split into real
> tasks MT9a–MT9f. MT4 uses the stable `mongo.ErrorCodes` (driver ≥ v2.5.0;
> the "test pinned to the driver minor" and owner Q1 are gone) and takes the
> configured address as a required argument. MT5 / MT6 close their
> configured-address spike before ship, set and assert scope names (MG8)
> and exemplars (MG6); Python sets `db.operation.name`. MT7 asserts Tempo
> metrics-generator node names and adds a .NET probe. MT10 is not a
> `0.3.0` blocker (Go ext tags with `v0.3.0`). New MT11: R14 re-soak
> coverage. Keys pinned to semconv v1.45.0 (R10).

> *Amended 2026-12-05 (r4.1; reviews of r4, 2026-12-04; owner answers
> Q15–Q18 of 2026-12-04; coordinator ruling on MT10):* Q15–Q18 decided, so
> MT4–MT6 are no longer blocked on them. MT3 starts MongoDB as a
> single-member replica set with `enableTestCommands` in a CI step (a
> `services:` container cannot), and gains the cases of design MG-D8. MT4
> adds `Session`, `ChangeStream`, the reflection completeness test, the
> positive-code rule, and removes `WrapClient`. MT5 / MT6 add the bulk patch
> points, inner-span suppression, cleanup-command skips, the version gate,
> signature-agnostic wrappers and a patch-level CI matrix. MT9a / MT9b add
> the .NET classification, `getMore` promotion, span-name rewrite,
> unsampled records and metric attributes from the harvested state. MT7
> asserts the Collector connector's `db.namespace` node with database
> `otelmongo_probe` (r4 asserted Tempo's `server.address` node, which k8s01
> does not run). MT10 becomes a `0.3.0` task (spec H4: r4 deferred it,
> contradicting ADR-018). MT8 / MT11 add dashboard panels (the demo panels
> hard-code `postgresql`). The "per-attempt detail" trigger is closed by
> Q16; the pool-metrics trigger text is corrected (the operation metric now
> includes server selection and checkout).

> *Amended 2026-12-04, later the same day (owner answers Q2, Q11, Q12):*
> one span per **API call**, retries included, in all four languages (Q12):
> MT3, MT4, MT5, MT6, MT9a, MT9b and MT7 rewritten for operation spans (Go
> wrapper types pending design Q15; Python `_retry_internal` and Node.js
> `executeOperation` patches without contrib, design Q18; .NET native
> operation span with command spans dropped). Q2: new MT12, the follow-up
> for a language that ships with the selected node. Q11: scope convention
> decided. MT2 lists the open questions.

> *Corrected 2026-11-30 (review round 1, r2):* MT4 said "wrapper over
> contrib otelmongo v2" (the design chose the helper's own monitor); MT3
> named a `db_client` kind and assumed the core Go parity runner; MT5/MT6
> missed write errors, the Python private-dict record path, the Node.js
> error capture and the CI/tooling changes; MT0 could not add the prefix
> before any test cites it without allow-list entries.
>
> *Corrected 2026-11-30 (review round 2, r3):* MT3 missed the .NET
> accepted-skip list, the four validators and the shared Go status; MT4 the
> experimental `driver.Error.Code` path and `NewMonitor` without a URI; MT5
> the listener order, the exactly-once rule, the cancellation discriminator
> and the coverage gate.

| Task | Description | Depends on | Requirement | Status |
|---|---|---|---|---|
| MT1 | Adversarial review (`spec-refuter` + `observability`) of the spec set and ADR-017 | — | all | ◐ rounds 1 and 2 done 2026-11-30 (r2, r3 written; no blocking or high finding left); r4 written 2026-12-04 and amended the same day for the owner answers Q2, Q11, Q12; r4 reviewed 2026-12-04 (`observability`, `spec`); r4.1 written 2026-12-05 applying every finding; re-review of r4.1 pending |
| MT2 | Owner decisions: ADR-017 questions 1–4 (answered 2026-11-30: (d), Python minor `0.4.0` — superseded by ADR-018 2026-12-04: `0.3.0` —, Go mirrors the core version, `go/**` CI trigger with a release gate); design questions (Q1 withdrawn; Q2, Q11, Q12, Q15–Q18 decided and Q13 answered by the owner 2026-12-04; Q5, Q7, Q8 no longer arise) | MT1 | MG1 | ◐ ADR-017 answered 2026-11-30, ADR-018 and Q2/Q11/Q12/Q15–Q18 2026-12-04; design Q3, Q4, Q6, Q9, Q10, Q14, Q19 open |
| MT0 | Add the `MG` prefix to `tools/trace_matrix.py` `ID_PATTERN` and its tests, in the same change as the first package task (MT4–MT6, MT9b), with `tools/trace-allow.txt` entries for the `MG` ids not yet cited, removed as tests cite them | MT2 | MG7 | ☐ |
| MT3 | Parity: `mongo_command` kind and the cases of design MG-D8 (one span per call, retry with `blockConnection` and one attempt event, getMore siblings with cursor id and links, bulk one span, count names, no cleanup spans, parent untouched, client error type, metric-target option, scope names, exemplars) and the shared operation-name table; Go runner inside `go/ext/otelmongo`, core runner skips the kind, ext runner applies the shared `go` status (duplicated core test helpers); `skip:mongo-extra-needs-sdk-1.44` not used (no contrib); `mongo_command` schema in all four validators; Node.js exemplar assertion as an accepted difference in `parity/README.md`; `PARITY_REQUIRE_MONGO`; MongoDB started by a CI **step** in the Go, Python, Node.js and .NET jobs (`docker run` patch-pinned image, `mongod --replSet rs0 --setParameter enableTestCommands=1`, `rs.initiate()`); `failCommand` failpoints; language statuses `xfail:MT4`, `xfail:MT5`, `xfail:MT6`, `xfail:MT9c` until each passes | MT0 | MG7, MG8 | ☐ |
| MT4 | Go `go/ext/otelmongo` (MG-D3; owner Q15 accepted 2026-12-04): wrapper types `Client`, `Database`, `Collection`, `IndexView`, `SearchIndexView`, `Cursor`, `ChangeStream`, `Session` over driver ≥ v2.5.0, one CLIENT operation span per command-sending method, `Unwrap()`; entry point `Connect(ctx, uri, opts...)` chaining the helper monitor (no `WrapClient`), configured address required (empty / unparsable → error, R8); `Session` `CommitTransaction` / `AbortTransaction` as operation spans, `WithTransaction` as an INTERNAL span without `db.*`; `Cursor.Next` as a `TryNext` loop (one span per `getMore`), `Cursor.All` one span, change-stream resume per MOT; cursor id and span links; **reflection test** comparing each driver type's exported method set with the wrapper's, failing when it grows or shrinks; operation-name table; private context key for the monitor (attempt events, `network.peer.*`, query text only onto the helper span); no spans for `killCursors` / `endSessions`; scope `StaffOps.OtelHelper.Mongo`; server code = first positive code of `mongo.ErrorCodes(err)`, else D15 default; record through `internal/exclog` (package scope); metric with the operation span's context (exemplar tested) and the metric-target option; dark libraries/ODMs documented; CI: ext loops, coverage gate for Go ext, govulncheck, `verify.sh` go-ext list; tests incl. retry recovered, duplicate key on insertOne / insertMany / bulkWrite, getMore, non-retried `closeConnection`, deadline, cancellation, unsampled, transactions; ≥ 90% | MT3 | MG1–MG8 | ☐ |
| MT5 | Python `[mongo]` (not in `all`) + `ext/mongo.py` (MG-D3; owner Q18 accepted 2026-12-04): patch points `_retry_internal` (sync + async) and the bulk `execute` paths (`_Bulk` sync + async, `_ClientBulk`) with inner-span suppression through a private `ContextVar`; `*args, **kwargs` wrappers reading only what they need; runtime version gate in `instrument_mongo()` (outside the tested range or a missing attribute: one diagnostics line, nothing patched); CI on the newest patch of every supported pymongo minor; configured `server.address` from the client (**spike; if it fails, ship with the selected node + MT12**, Q2); `CommandListener` registered by `instrument_mongo()` (a client created earlier: one diagnostics line on its first operation), writing namespace / collection / `network.peer.*` / attempt events / redacted query text only onto the helper span; namespace from the bulk object else first command (server-selection failure: no `db.namespace`, recorded); `db.operation.name` from the first command or the bulk request list; no spans for `killCursors` / `endSessions`; cursor id and span links (cursor id → span context map, bounded); contrib pymongo not used; scope on tracer, meter, record; codes from `OperationFailure.code` / `BulkWriteError.details`; cancellation → Unset; metric inside `trace.use_span(op_span)` (exemplar tested) and the metric-target option; leg decision and coverage (owner Q10); sync and async tests incl. retry recovered, ordered / unordered `insert_many` duplicate key, mixed `bulk_write`, `create_collection(check_exists=True)` (two spans, recorded), getMore, unsampled, cancellation; ≥ 90% | MT3 | MG1–MG8 | ☐ |
| MT6 | Node.js `@staffops/otel-helper-mongo` (MG-D3; owner Q18 accepted 2026-12-04): own `InstrumentationBase` patching `lib/operations/execute_operation.js` and `lib/bulk/common.js` `BulkOperationBase.prototype.execute` (inner-span suppression through a private context key; `KillCursorsOperation`, `EndSessionsOperation` and auto-connect skipped); argument-agnostic patches; runtime version gate at `mongoInstrumentation()` on `mongodb/package.json` (outside the tested range: one diagnostics line, nothing patched); CI on the newest patch of each supported release line; README: bundled drivers not patched; one CLIENT span per operation and per bulk call (several server batches = one span); configured `server.address` from `client.options` (**spike; if it fails, ship with the selected node + MT12**, Q2); spike: command events (`monitorCommands`) in the operation's async context for `network.peer.*`, attempt events and query text, else recorded gaps; cursor id and span links; scope `StaffOps.OtelHelper.Mongo`; codes from `MongoServerError.code` / `MongoBulkWriteError.writeErrors`; record via `internal/db`; cancellation (`AbortError`) → Unset; `db.system` legacy key; metric with its own clock (no exemplars) and the metric-target option; `ci/version.mjs`, `verify-sums`, `check-pack.mjs` counts per ADR-018, package README; tests with `always_off` and traces exporter `none`, retry recovered, ordered `[insert, update, insert]` bulk with a duplicate key (one span, ERROR 11000), large `insertMany` (one span), getMore; ≥ 90% | MT3 | MG1–MG8 | ☐ |
| MT9a | .NET core changes (R1, MG-D7): `DbSpanRules.IsDbSource` gains `MongoDB.Driver`; processor rules: classification by tags (command / operation / transaction), command spans' `Recorded` flag cleared and harvested into the per-operation state (code and exception reset at each command start), attempt events, caller-driven `getMore` promoted, other orphan commands dropped, operation span display name and attributes fixed, transaction pseudo span without `db.system.name`; record from the harvested state for every failed operation incl. forced flags-`00` activities; `DbOperationDuration` records operation and promoted spans only, on meter `StaffOps.OtelHelper.Mongo`, per-source attribute set, attributes from the harvested state (tested in both listener orders), A60 exemplar context kept; `DbExceptionLog` category per package and a path from harvested strings (Q14); tests | MT2 | MG2, MG4–MG6, MG8 | ☐ |
| MT9b | .NET `StaffOps.OtelHelper.Mongo` (MG-D7): `AddSource("MongoDB.Driver")` with `MongoDB.Driver` ≥ 3.7, scope `MongoDB.Driver` documented (owner Q17); `MongoClientSettings` extension (configured address, command-event subscriber via `ClusterConfigurator`, query-text option, metric-target option); spikes: operation ↔ client link, write-error code from the succeeded reply, SRV host after `FromConnectionString`, CSOT exception type (if the address link fails: selected node + MT12, Q2); `error.type` from the code or `exception.type`; cancellation → Unset; tests incl. retry recovered (one attempt event), duplicate key, single-type and mixed `bulkWrite` names, caller-driven getMore promoted, `killCursors` / `endSessions` dropped, transaction, unsampled failure record, exemplar span id = operation span, no exported command span, display name `find {collection}`; ≥ 90% | MT9a, MT3 | MG1–MG8 | ☐ |
| MT9c | .NET parity: the `mongo_command` kind in the .NET parity driver and harness, status `xfail:MT9c` until it passes (must pass for `dotnet/v0.3.0`) | MT9b | MG7 | ☐ |
| MT9d | .NET CI and release: the MongoDB step (single-member replica set, `enableTestCommands`) in the .NET job, `PARITY_REQUIRE_MONGO`, the new package in `publish-dotnet-release`'s package list and count (ADR-018), release skill | MT9b | MG1 | ☐ |
| MT9e | .NET k8s01 probe for MT7 (find, retried find, cursor batches, duplicate key, failpoint error, cancelled find, timeout, sensitive command, a transaction, a change stream; one database edge per call into the `otelmongo_probe` node, no command-span edge, no node from the transaction span) | MT9b | MG7 | ☐ |
| MT9f | .NET docs: `dotnet/README.md`, `HOW-TO.md`, `TESTS.md`, package README (scope, "do not add the `MongoDB.Driver` source"), known-gaps rows; part of MT8 | MT9e | MG7, MG8 | ☐ |
| MT7 | k8s01 validation (`dev-otel-libs`): a single-member replica set (`enableTestCommands`) and a three-member replica set, database `otelmongo_probe` (distinct from every demo database name), probe per language incl. .NET (MT9e) (find, retried find via failpoint, cursor with several batches, a change stream left idle, a transaction, duplicate-key insert and bulk, failpoint error, cancelled find, `maxTimeMS` timeout, sensitive command); assertions of design MG-D8: Tempo span shape and scope, one CLIENT span per call with attempt events; the gateway Collector connector's `traces_service_graph_request_total{connection_type="database", server="otelmongo_probe"}` +1 per call from both replica-set legs into one node; expired edges from the .NET transaction span stated; Python server-selection-failure span's node recorded; `getMore` count while idle reported; histogram one point per call, exemplar → operation span; Loki via `db_system_name != ""`, Loki → Tempo for a kept trace; Tempo metrics-generator naming not asserted (k8s01 runs none); observability reviewer scores per language; report in this spec | MT4, MT5, MT6, MT9e | MG7, MG8 | ☐ |
| MT11 | R14 coverage: MongoDB in the combined four-language re-soak where `specs/soak-simulation/` places it (demo MongoDB leg or an owner-accepted gap recorded there); demo dashboard panels for `db_system_name="mongodb"` (or loosened selectors) and `getMore` grouping if the leg exists; expected expired edges from .NET transaction spans stated | MT7 | MG7 | ☐ |
| MT12 | Follow-up for owner ruling Q2: for each language that shipped with the selected node in `server.address` (Python, Node.js or .NET spike failed), build the configured-address mechanism, remove the gap rows, CHANGELOG note (Tempo node names change); not created if every spike succeeds | MT5, MT6, MT9b | MG2 | ☐ conditional |
| MT8 | Docs (last, with A50 / A13): root README matrix and scope names (`StaffOps.OtelHelper.<Package>`, .NET spans `MongoDB.Driver`), `CONSUMING.md`, per-language README/HOW-TO/TESTS, package READMEs (scope names, Go wrapper types and dark libraries/ODMs, Python clients created before `instrument_mongo()`, Node.js bundling, version gates, Loki → Tempo limits for unsampled or tail-dropped traces, attempt events, `getMore` noise from idle change streams, `runCommand` names), MkDocs library pages, dashboard panels for MongoDB in `00-start.json`, `04-db-errors.json`, `05-exemplars.json` (they hard-code `postgresql`), known-gaps rows (Node.js no exemplars, Node.js command-event gaps if MT6's spike fails, Python no `db.namespace` on server-selection failures, .NET no getMore link, `create_collection` two spans, .NET span scope, any Q2 gap), CHANGELOG incl. a migration note for users of contrib pymongo / instrumentation-mongodb (different spans, scope, names); release skill and `ci.yml` per ADR-017 / ADR-018 | MT7, MT9f | MG7, MG8 | ☐ |
| MT10 | CI: add `go/**` tags to the `ci.yml` push trigger (today `v*`, `dotnet/v*`, `nodejs/v*`, `ci.yml:8`) with a release gate on a `go/ext/*` or `go/v*` tag — the Go and Go-ext tests, the ext coverage gate and the core-compatibility step for the tagged module, `PARITY_RELEASE` for the Go statuses — and update the release skill (ADR-017 owner ruling 4). **A `0.3.0` task** (r4.1, 2026-12-05; spec H4): Go `go/ext/otelmongo` tags with `v0.3.0`, and the trigger and gate land before final, as ADR-018's Consequences say (r4 had deferred it) | MT2 | MG1 | ☐ |

## Promotion triggers (deferred work)

- **Connection-pool metrics:** an incident where pool exhaustion or server
  selection time could not be told apart (the operation metric includes
  them since r4 — r3's "excludes them" corrected 2026-12-05 — but does not
  separate them, MG-D6), or upstream instrumentations emit `db.client.connection.*` with
  stable keys.
- **Native driver tracing:** the Go, Python or Node.js driver implements
  MongoDB's OpenTelemetry specification (MOT; none does on 2026-12-04) →
  subscribe it and fix its output instead of the wrapper / patch (MG-D3
  reversal).
- **.NET operation span:** the driver's operation span gains `error.type`,
  the configured `server.address`, ADR-014-compatible errors or an option
  to omit command spans → shrink the processor (MG-D7).
- **Per-attempt detail:** closed 2026-12-05 by owner Q16 (attempt events,
  MG-D2).
- **awaitData `getMore` noise:** idle tailable cursors / change streams make
  the `getMore` spans a cost or a dashboard problem → an option to skip
  spans (not the metric) for awaitData `getMore` (MG-D2).
- **Metric cardinality:** collection- or database-per-tenant schemas →
  the metric-target option's default reconsidered (MG-D6).
- **`comment` context propagation:** semconv's MongoDB "Context propagation"
  leaves Development, or a consumer needs server-side trace correlation.

## Open review findings (2026-12-05, to apply in the next revision)

Draft state: committed so the work is not lost; **not ready to implement**. Remove a
line only with a disposition note.

Round 2 on r4.1.

- **B1 (BLOCKING)**: the `db.operation.batch.size` rule cannot be built at the chosen patch points: `insert_many` and `bulk_write` look the same there (pymongo 4.20.2 collection.py:783,967; Node.js 7.10.0 collection.ts:331-334; .NET native span `insert`). Direction (coordinator, following the owner's "official" ruling; owner to confirm): keep the semconv rule, flag the public `insert_many` / `insertMany` in Python and Node.js, .NET a recorded gap; define the .NET count source for a mixed bulk.
- **H1 (HIGH)**: Node.js client-level `MongoClient.bulkWrite` is not covered (`ClientBulkWriteExecutor.execute`, executor.ts:82-146). Add a third patch point with suppression, a test and a parity sub-case.
- **M1**: Python server-selection failures: state the full span shape (name, keys, metric attributes); resolve the `_Op` fallback contradiction between MG-D2 and MG-D3; make the parity deadline fire after the command starts.
- **M2**: Go cursors and change streams: `TryNext` may send no command (batch_cursor.go:269-271). Start spans from the monitor's Started event, backdated; "no command, no span"; define resume.
- **M3**: define "one request type" as the .NET model types (UpdateOne + UpdateMany is `bulkWrite`); parity row.
- **M4**: client-bulk error codes: lowest-index write error, then write concern, then top-level cause. Go's `ClientBulkWriteException.ErrorCodes` iterates a map (errors.go:806-820). Node.js: unwrap driver errors inside `MongoBulkWriteError`.
- **M5**: .NET: the operation span never has `db.mongodb.cursor_id`. Harvest it from the reply; take the `getMore` id from the request; classify at OnStart and keep the sampler's decision for orphan `getMore`s.
- **M6**: .NET: the change-stream resume `aggregate` is dropped (ChangeStreamCursor.cs:261-275), and native names need a map to command names. Add `watch` → `aggregate`.
- **M7**: Go `GridFSBucket` and `ClientEncryption` emit no spans: document or wrap; the reflection test should also check returned types.
- **LOW**: method counts swapped (Client 12, Collection 25, Session 13); pymongo `create_collection` citations (:614, :628); the stale `w:0` example; the Node.js multi-batch bulk is one span; drop "0 when empty"; transaction parents differ per language; attempt events only for attempts that sent a command; `retry_one_span` needs a non-state-change error code; MG7 scope exception for .NET; MT7 reads the gateway's `database_name_attributes` first; Node.js `autoConnect` time falls outside the bulk span; MT5/MT6/MT9a/MT9b items for the above.
- **Reviewer on the open questions**: Q3 defer; Q4 accept, matcher in an internal package; Q6 leave unset; Q9 `db.system` only; Q10 install pymongo on every leg; Q14 package scope; Q19 `otelhelper.db.attempt_failed`.
