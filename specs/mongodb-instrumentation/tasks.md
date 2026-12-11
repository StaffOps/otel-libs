# MongoDB instrumentation — tasks

**Status**: r4.6 — reviewed, owner questions answered 2026-12-07 — ready for implementation
(r4.1 reviewed 2026-12-05, r4.2, r4.3 and r4.4 on 2026-12-07; dispositions at the end
of this file; MT1). Spec: [requirements](requirements.md), [design](design.md).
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

> *Amended 2026-12-07 (r4.6; owner):* MT11 is the MongoDB demo leg, in the same
> change as the messaging leg (design MG-D10; ownership table in messaging MQ-D25).

> *Amended 2026-12-07 (r4.5; owner answers; confirmation finding C1):* MT1 and
> MT2 are done. The query-text option leaves MT4, MT5, MT6 and MT9b and becomes a
> promotion trigger (Q3). The attempt event is `otelhelper.db.attempt_failed`
> (Q19). MT9a and MT9b gain the C1 test; MT9f documents the record scope (Q14).

> *Corrected 2026-12-07 (r4.2; review round 2 of r4.1):* MT3 missed the
> client-bulk, request-type and change-stream-resume cases; MT4 built cursor
> spans on `TryNext`; MT5 / MT6 missed the `insert_many` / `insertMany` flag
> (Q20), and MT6 the client-bulk and commit / abort patch points; MT9a / MT9b
> missed the cursor-id sources, the resume `aggregate`, the name map, the
> batch count and the commit outcome; MT7 did not read the connector's
> `database_name_attributes`.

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

> *Status 2026-12-10 (MT0, MT3):* both implemented on the work branch, review open.
> MT0 landed with MT3, not with the first package task: its allow-list entries cover
> MG1–MG9 until tests cite them. MT3's CI step could not be written into `ci.yml`
> (unrelated work held there): it exists as a patch for the owner, so MT3 stays ◐
> until it is applied and the cases skip, not run, in CI meanwhile. MT4 inherits
> the internal-package move of Q4 (design MG-D8 note of 2026-12-10). MT9d's MongoDB
> step and `PARITY_REQUIRE_MONGO` for the .NET job are in the same patch, so MT9d
> keeps only its release part.

| Task | Description | Depends on | Requirement | Status |
|---|---|---|---|---|
| MT1 | Adversarial review (`spec-refuter` + `observability`) of the spec set and ADR-017 | — | all | ✅ 2026-12-07: rounds 1 and 2 done 2026-11-30 (r2, r3 written; no blocking or high finding left); r4 written 2026-12-04 and amended the same day for the owner answers Q2, Q11, Q12; r4 reviewed 2026-12-04 (`observability`, `spec`); r4.1 written 2026-12-05 applying every finding and reviewed (round 2); r4.2 written and confirmation-reviewed 2026-12-07 (MEDIUM only); r4.3 applies it and was reviewed the same day (1 blocking, 2 high, MG-D7); r4.4 applies that and was confirmed the same day with one finding (C1), applied in r4.5 as the coordinator worded it |
| MT2 | Owner decisions: ADR-017 questions 1–4 (answered 2026-11-30: (d), Python minor `0.4.0` — superseded by ADR-018 2026-12-04: `0.3.0` —, Go mirrors the core version, `go/**` CI trigger with a release gate); design questions (Q1 withdrawn; Q2, Q11, Q12, Q15–Q18 decided and Q13 answered by the owner 2026-12-04; Q5, Q7, Q8 no longer arise) | MT1 | MG1 | ✅ 2026-12-07: ADR-017 answered 2026-11-30, ADR-018 and Q2/Q11/Q12/Q15–Q18 2026-12-04; Q18 extension accepted by the owner, Q4 and Q10 adopted under the owner's delegation 2026-12-07; design Q3, Q6, Q9, Q14, Q19 and Q20 decided by the owner 2026-12-07 |
| MT0 | Add the `MG` prefix to `tools/trace_matrix.py` `ID_PATTERN` and its tests, in the same change as the first package task (MT4–MT6, MT9b), with `tools/trace-allow.txt` entries for the `MG` ids not yet cited, removed as tests cite them | MT2 | MG7 | ✅ 2026-12-10 (review open): `MG` in `ID_PATTERN` (`tools/trace_matrix.py`), tests in the new `tools/tests/test_trace_matrix_mg.py` (fake ids MG91…, so the file cites no real requirement), `tools/trace-allow.txt` lists MG1–MG9 (owner tasks MT4–MT6, MT9a–MT9c, MT11). Landed with MT3 instead of the first package task (coordinator, 2026-12-10) |
| MT3 | Parity: `mongo_command` kind and the cases of design MG-D8 (one span per call, retry with `blockConnection` and one attempt event, getMore siblings with cursor id and links, bulk one span, bulk names and size, client bulk, change-stream resume, count names, no cleanup spans, parent untouched, client error type, metric-target option, scope names, exemplars) and the shared operation-name table; Go runner inside `go/ext/otelmongo`, core runner skips the kind, ext runner applies the shared `go` status (core test helpers from an internal non-test package, Q4); `skip:mongo-extra-needs-sdk-1.44` not used (no contrib); `mongo_command` schema in all four validators; Node.js exemplar assertion as an accepted difference in `parity/README.md`; `PARITY_REQUIRE_MONGO`; MongoDB started by a CI **step** in the Go, Python, Node.js and .NET jobs (`docker run` patch-pinned image, `mongod --replSet rs0 --setParameter enableTestCommands=1`, `rs.initiate()`); `failCommand` failpoints (retry case: code 6, not a state change); the per-language expectations of the MG-D8 table, with `parity/README.md` rows; language statuses `xfail:MT4`, `xfail:MT5`, `xfail:MT6`, `xfail:MT9c` until each passes | MT0 | MG7, MG8 | ◐ 2026-12-10 (review open): kind, 35 cases (fixture 435 → 470), four validators with schema tests, `PARITY_MONGO_URI` / `PARITY_REQUIRE_MONGO` gate, serial runs, seven accepted-difference statuses with `parity/README.md`, D-JS14 and D-NET15 rows, placeholder drivers answering a setup error naming MT4 / MT5 / MT6 / MT9c (Go: core runner validates and skips; the ext runner and the Q4 internal package go to MT4). Open: the CI step, written as a patch (`ci.yml` held unrelated work) |
| MT4 | Go `go/ext/otelmongo` (MG-D3; owner Q15 accepted 2026-12-04): wrapper types `Client`, `Database`, `Collection`, `IndexView`, `SearchIndexView`, `Cursor`, `ChangeStream`, `Session` over driver ≥ v2.5.0, one CLIENT operation span per command-sending method, `Unwrap()`; entry point `Connect(ctx, uri, opts...)` chaining the helper monitor (no `WrapClient`), configured address required (empty / unparsable → error, R8); `Session` `CommitTransaction` / `AbortTransaction` as operation spans, `WithTransaction` as an INTERNAL span without `db.*`; cursor and change-stream spans created by the command monitor from `Started`, backdated (one span per `getMore`, no command no span, `Cursor.All` one span, resume as MG-D3 defines); `ErrNoDocuments` not a failure; GridFS and `ClientEncryption` documented as dark; cursor id and span links; **reflection test** comparing each driver type's exported method set with the wrapper's, failing when it grows or shrinks, and checking returned driver types against an allow-list; operation-name table; private context key for the monitor (attempt events, `network.peer.*` only onto the helper span); no spans for `killCursors` / `endSessions`; scope `StaffOps.OtelHelper.Mongo`; server code = for bulk exceptions the MG-D5 order read by field, else the first positive code of `mongo.ErrorCodes(err)`, else D15 default; record through `internal/exclog` (package scope); metric with the operation span's context (exemplar tested) and the metric-target option; dark libraries/ODMs documented; CI: ext loops, coverage gate for Go ext, govulncheck, `verify.sh` go-ext list; tests incl. retry recovered, duplicate key on insertOne / insertMany / bulkWrite, getMore, non-retried `closeConnection`, deadline, cancellation, unsampled, transactions; ≥ 90% | MT3 | MG1–MG8 | ✅ *Closed 2026-12-10:* CI green at 485bcea (Go 1.26 and 1.27, ext/otelmongo coverage 92.1%, all 34 Go mongo_command cases pass against the CI replica set); independent review (one BLOCKING compile error, two MEDIUM, five LOW) fixed in 6b26a07; the `watch` operation-name expectation corrected for every language (dated, parity/README.md). Earlier status: ◐ 2026-12-10 (review open; written without a toolchain, owner rule of 2026-12-10: GitHub CI is the first compile and the first run): module `go/ext/otelmongo` (driver pinned v2.10.2), the eight wrapper types with `Unwrap()` and the reflection test, `Connect(ctx, uri, opts...)` with driver options through `WithClientOptions` (design MG-D3 note of 2026-12-10), the monitor (private key, attempt events, `network.peer.*`), cursor / change-stream / commit spans from the monitor, `WithTransaction` INTERNAL span, MG-D5 code order, records under the package scope through `exclog.WithScope` (a new, additive core option), the metric in the span's context and `WithoutMetricTarget`; the Q4 move into `go/internal/paritytest` with its own tests; the ext runner `TestMongoParity`; the 34 Go `xfail:MT4` statuses flipped to `pass`; docs in `go/README.md`, `go/HOW-TO.md`, `go/TESTS.md` and `parity/README.md`; `testing/verify.sh`. Open: the CI change (ext loop, coverage gate, govulncheck, check-core) written as a patch because `ci.yml` held unrelated work; `check-core.sh otelmongo` fails until the core is tagged with `internal/paritytest` and `exclog.WithScope` |
| MT5 | Python `[mongo]` (not in `all`) + `ext/mongo.py` (MG-D3; owner Q18 accepted 2026-12-04): patch points `_retry_internal` (sync + async) and the bulk `execute` paths (`_Bulk` sync + async, `_ClientBulk`) with inner-span suppression through a private `ContextVar`; `insert_many` flag, sync + async (Q20); request types from the queued statements (MG-D2); `*args, **kwargs` wrappers reading only what they need; runtime version gate in `instrument_mongo()` (outside the tested range or a missing attribute: one diagnostics line, nothing patched); CI on the newest patch of every supported pymongo minor; configured `server.address` from the client (**spike; if it fails, ship with the selected node + MT12**, Q2); `CommandListener` registered by `instrument_mongo()` (a client created earlier: one diagnostics line on its first operation), writing namespace / collection / `network.peer.*` / attempt events only onto the helper span; namespace from the bulk object else first command (server-selection failure: the reduced shape of MG-D2, tested); `db.operation.name` from the first command or the bulk request list, the mapped `_Op` label only when no command was sent; swallowed `abortTransaction` errors → Unset; no spans for `killCursors` / `endSessions`; cursor id and span links (cursor id → span context map, bounded); contrib pymongo not used; scope on tracer, meter, record; codes from `OperationFailure.code` / `BulkWriteError.details` / `ClientBulkWriteException` (MG-D5 order); cancellation → Unset; metric inside `trace.use_span(op_span)` (exemplar tested) and the metric-target option; pymongo on every leg, `ext/mongo.py` in the coverage gate (Q10, adopted); sync and async tests incl. retry recovered, ordered / unordered `insert_many` duplicate key, mixed `bulk_write`, `create_collection(check_exists=True)` (two spans, recorded), getMore, unsampled, cancellation; ≥ 90% | MT3 | MG1–MG8 | ✅ *Closed 2026-12-10:* CI green at 5b5593a on every Python leg (3.10/3.11/3.13, lower and latest) and the per-minor pymongo loop (4.17-4.20); all 34 Python mongo_command cases pass; independent review (one BLOCKING, two HIGH, two MEDIUM, five LOW) and the CI findings fixed in 66cd21d and 5b5593a; owner ruling: pymongo 4.17+. Earlier status: ◐ 2026-12-10 (review open; written without a toolchain, owner rule of 2026-12-10: GitHub CI is the first run): `[mongo]` = `pymongo>=4.17,<4.21` (floor raised from 4.13 after CI, design MG-D3 note (p) of 2026-12-10), not in `all`; `python/staffops_otel_helper/ext/mongo.py` with both patch points (sync + async), the `insert_many` flag, the listener, the version gate (minors 4.17–4.20, design MG-D3 notes of 2026-12-10) and every rule of this row; **Q2 spike succeeded** (configured seeds and SRV name read from the client, no MT12 for Python); records under the package scope through the child logger `staffops_otel_helper.failure.mongo` (core: `_failure.emit_exception_record` `logger=`, `HelperLogHandler` and the stdout fallback map it to `StaffOps.OtelHelper.Mongo`); the parity runner `kind_mongo_command` and the 34 Python `xfail:MT5` statuses flipped to `pass`; tests `test_mt5_mongo_unit.py` (no server) and `test_mt5_mongo_server.py` (replica set), sync and async; pymongo on every leg through `ci/test-drivers.txt`, floor in `ci/lower.txt`, newest patches in `ci/pymongo-minors.txt`; docs in `python/README.md`, `HOW-TO.md`, `TESTS.md`, `parity/README.md`. Review of 82c14f9 (2026-12-10) and its CI: fixed (listener check, record text without documents, commit / abort naming, exhaust per version, `NotPrimaryError` code, recursion guard and schema URL, copied contexts, sensitive stacks, CSFLE gap documented, floor 4.17); the loop timeout is a patch (`mt5-ci.patch2`) |
| MT6 | Node.js `@staffops/otel-helper-mongo` (MG-D3; owner Q18 accepted 2026-12-04): own `InstrumentationBase` patching `lib/operations/execute_operation.js` and `lib/bulk/common.js` `BulkOperationBase.prototype.execute`, `lib/operations/client_bulk_write/executor.js` `ClientBulkWriteExecutor.prototype.execute` and `lib/sessions.js` commit / abort, plus the `insertMany` flag (Q20) (inner-span suppression through a private context key; `KillCursorsOperation`, `EndSessionsOperation` and auto-connect skipped); argument-agnostic patches; runtime version gate at `mongoInstrumentation()` on `mongodb/package.json` (outside the tested range: one diagnostics line, nothing patched); CI on the newest patch of each supported release line; README: bundled drivers not patched; one CLIENT span per operation and per bulk call (several server batches = one span); configured `server.address` from `client.options` (**spike; if it fails, ship with the selected node + MT12**, Q2); spike: command events (`monitorCommands`) in the operation's async context for `network.peer.*` and attempt events, else recorded gaps; cursor id and span links; scope `StaffOps.OtelHelper.Mongo`; codes from `MongoServerError.code` / `MongoBulkWriteError.writeErrors` / `MongoClientBulkWriteError` (MG-D5 order), driver errors unwrapped from `errorResponse`; auto-connect before a bulk documented as a gap; record via `internal/db`; cancellation (`AbortError`) → Unset; `db.system` legacy key; metric with its own clock (no exemplars) and the metric-target option; `ci/version.mjs`, `verify-sums`, `check-pack.mjs` counts per ADR-018, package README; tests with `always_off` and traces exporter `none`, retry recovered, ordered `[insert, update, insert]` bulk with a duplicate key (one span, ERROR 11000), large `insertMany` (one span), client `bulkWrite` (one span, no `getMore` span), retried commit (one span), network error inside a bulk, getMore; ≥ 90% | MT3 | MG1–MG8 | ✅ *Closed 2026-12-11:* CI green at 878f97a on every Node.js leg (22.15.0/22/24/26) and the per-minor `node-mongo` matrix (mongodb 7.0.0–7.10.0); all 33 Node.js mongo_command cases pass. Independent review and CI findings fixed in c9f0ae7 (owner ruling: wrap `Connection.prototype.command`, leave `monitorCommands` alone), 2037b55 (the `exports` shadow: nothing was patched), aa7dd47 (a patch failure is contained, never reaches `require()`), c577e89 (parity runner: an empty first change-stream batch through `cursor.batchSize`; a client deadline through `socketTimeoutMS` on mongodb 7.8+, where `timeoutMS` has no effect) and 878f97a (version tool test counts seven packages); CHANGELOG entry in a7ff9e2/3a4de20. Earlier status: ◐ 2026-12-10 (review open; nothing run: the owner's no-toolchain rule, GitHub CI is the first execution): `nodejs/packages/otel-helper-mongo` (patch points 1–4, the `insertMany` flag, span-less `withTransaction` and `connect` wrappers, on the core `internal/contrib` registry; core: `MONGO_SCOPE`, `internal/db` `framedStack` / `emitScopedFailureRecord`); tested range mongodb 7.0–7.10 (design MG-D3 note (a) of this date; 6.x left out, owner may widen); Q2 spike succeeded (`client.options`, no MT12 for Node.js); command-event spike works by the source (parity `mongo.find_network_peer` and `mongo.retry_attempt_event` pass); *2026-12-10, owner ruling on the review of a7ff9e2 (H1):* no `monitorCommands` on application clients, the commands come from a patched `Connection.prototype.command` (design MG-D3 note (c)); review fixes M1 (workspace Dockerfiles), M2 (`ci/api-range-install.sh`), M4 (`node-mongo` matrix job, patch for the owner), L1–L5 applied; the 33 Node.js `xfail:MT6` statuses flipped to `pass`; parity driver `kindMongoCommand`; tests `helpers`, `patches` (fakes), `instrumentation`, `server` (real replica set), `package`, `esm`; `ci/version.mjs` seven packages, `ci/mongodb-minors.txt`; the lockfile edited by hand from the registry's integrity hashes; the `ci.yml` part (the minors loop, `MONGO_TEST_REQUIRE`, timeouts) is a patch for the owner (`ci.yml` held unrelated work). Open: CI, review, the CHANGELOG entry |
| MT9a | .NET core changes (R1, MG-D7): `DbSpanRules.IsDbSource` gains `MongoDB.Driver`; processor rules: start step (classification by tags, state, subscriber values) and stop step idempotent, shared by the processor and the duration listener, state on the activity (command / operation / transaction; orphan or not), `Recorded` flag cleared on every command span except promoted orphans, whose sampler decision is kept, and command spans harvested into the per-operation state as one error entry per command (r4.4: a retry replaces only its own command's entry; start-step order decide, attempt event, new entry; retry by the `txnNumber` of `CommandStartedEvent.Command`; the error of a retried command as the driver throws it; the final error selected by what the driver recorded on the operation span), attempt events, cursor id harvested from the reply, orphan `getMore` and resume `aggregate` promoted, other orphan commands dropped, operation span display name and attributes fixed, native-name map with a completeness test, commit outcome and write-concern record from the state, abort Unset, transaction pseudo span without `db.system.name`; record from the harvested state for every failed operation incl. forced flags-`00` activities; `DbOperationDuration` records operation and promoted spans only, on meter `StaffOps.OtelHelper.Mongo`, per-source attribute set, attributes from the harvested state (tested in both listener orders), A60 exemplar context kept; recorder leased for the source `MongoDB.Driver` when the meter `StaffOps.OtelHelper.Mongo` is in `AdditionalMeters`, by a mapping separate from `DbMetricViews.Drivers`; `MongoDB.Driver` added to the warn-only constants of scope-filter SF-D6.d (with SFT7, whichever lands second), with a test that a matching pattern warns and the source stays subscribed; `DbExceptionLog` category per package and a path from harvested strings (Q14); tests incl. `always_off` in **both listener orders**: a failed `find` (exactly one record) and a `getMore` (its metric point has the collection), and a stale subscriber value not used; the C1 test (r4.5): no subscriber values, a first `insert` that fails with a retryable code, a second that succeeds at command level, the bulk exception on the operation span → `error.type` = the exception type, no `db.response.status_code` | MT2 | MG2, MG4–MG6, MG8 | ✅ *Closed 2026-12-11:* CI green at 6efa62d on both .NET legs (2834 tests, the `MongoServerTests` against the CI replica set included); core changes in 98afb16; review (one HIGH, seven MEDIUM, five LOW) and CI findings fixed in f77565c, 6eaf933 and 6efa62d. CHANGELOG entry in 98afb16, updated in f77565c |
| MT9b | .NET `StaffOps.OtelHelper.Mongo` (MG-D7): `AddSource("MongoDB.Driver")` with `MongoDB.Driver` ≥ 3.9 (range `[3.9.0,4.0.0)`, owner ruling 2026-12-11; was ≥ 3.7), scope `MongoDB.Driver` documented (owner Q17); meter `StaffOps.OtelHelper.Mongo` added to `AdditionalMeters`; `MongoClientSettings` extension (configured address, command-event subscriber via `ClusterConfigurator`, metric-target option); the subscriber also gives `txnNumber` and the transaction flag, the replies' write and write-concern errors, the error labels, the `getMore` cursor id and collection from the request, the `runCommand` name and the batch count (Q20); spikes: operation ↔ client link, write-error code from the succeeded reply, SRV host after `FromConnectionString`, CSOT exception type (if the address link fails: selected node + MT12, Q2); `error.type` from the code or `exception.type`; cancellation → Unset; tests incl. retry recovered (one attempt event), duplicate key, single-type and mixed `bulkWrite` names, caller-driven getMore promoted (and not exported when the sampler drops it), change-stream resume, client `bulkWrite` codes (also with a result-cursor `getMore`), unordered `[insert duplicate, update]` (11000), the same inside a transaction and with a failpoint on the update (code, type and message of the caught exception), the other error-rule tests of MG-D7 (r4.4), the C1 case against the replica set with a client that does not use the extension (r4.5), failed commit, commit with a write-concern error (record from the reply) and the same recovered by a retry (Unset, no record), `killCursors` / `endSessions` dropped, transaction, unsampled failure record, exemplar span id = operation span, no exported command span, display name `find {collection}`; ≥ 90% | MT9a, MT3 | MG1–MG8 | ✅ *Closed 2026-12-11:* CI green at 6efa62d on both .NET legs (2834 tests, the `MongoServerTests` against the CI replica set included); package `StaffOps.OtelHelper.Mongo` in 98afb16; review fixes and owner rulings of 2026-12-11 (rules gated on `AddOtelHelperMongo()`, batch size on failed bulks, floor `MongoDB.Driver` 3.9.0 for GHSA-pggp-6c3x-2xmx / GHSA-6c8g-7p36-r338, pre-3.8 paths removed) in f77565c; spikes answered from the driver source (design MG-D7 notes of 2026-12-11). CHANGELOG entry in 98afb16, updated in f77565c |
| MT9c | .NET parity: the `mongo_command` kind in the .NET parity driver and harness, status `xfail:MT9c` until it passes (must pass for `dotnet/v0.3.0`) | MT9b | MG7 | ✅ *Closed 2026-12-11:* CI green at 75d6648 on both .NET legs, against the CI replica set: the driver's `mongo_command` kind (`dotnet/StaffOps.OtelHelper.ParityDriver/MongoCommand.cs`), the 29 `xfail:MT9c` cases and `mongo.client_bulk_error_batch_size` (owner ruling 2026-12-11) pass; five recorded .NET skips stay (design MG-D8, MG-D7). Package fix in the same commit: a failed sensitive command's record has an empty body and `exception.message` (MG3/MG5). Runner workarounds (socket timeout for `client_timeout_ms`, batch size 0 by reflection) in design MG-D7 note of 2026-12-11 |
| MT13 | npm first publish of `@staffops/otel-helper-mongo` (added 2026-12-10, MT6 review M3): before the next `nodejs/v*` publish the owner bootstraps the new name — publish `0.0.0-bootstrap.0` by hand (`--tag bootstrap`), deprecate it, configure the trusted publisher (`StaffOps/otel-libs`, `ci.yml`, environment `nodejs-release`, "Allow npm publish"), lock publishing (2FA, no tokens), check with `npm trust list`; the release skill's bootstrap section and package list name the seventh package. Without it the CI publish of the new name fails (npm accepts a trusted publisher only for a package that exists) | MT6 | MG1 | ☐ owner |
| MT9d | .NET CI and release: the MongoDB step (single-member replica set, `enableTestCommands`) in the .NET job, `PARITY_REQUIRE_MONGO`, the new package in `publish-dotnet-release`'s package list and count (ADR-018), release skill | MT9b | MG1 | ✅ *Closed 2026-12-11:* CI green at 7d8069d (example-image jobs re-run after a Docker Hub timeout). The MongoDB step was already in the .NET job (`PARITY_MONGO_URI`, `PARITY_REQUIRE_MONGO=1`, the `.github/actions/mongo` replica set); 9aee45c adds `StaffOps.OtelHelper.Mongo` to every pack / publish loop and count (six packages), the second .NET leg on MongoDB.Driver 3.14.1 (`MongoDriverVersion`, first leg the 3.9.0 floor), `Directory.Build.targets` and the release skill; the 3.14.1 leg found a test-only difference (a socket path host is rejected), fixed in 7d8069d |
| MT9e | .NET k8s01 probe for MT7 (find, retried find, cursor batches, duplicate key, failpoint error, cancelled find, timeout, sensitive command, a transaction, a change stream; one database edge per call into the `otelmongo_probe` node, no command-span edge, no node from the transaction span) | MT9b | MG7 | ☐ |
| MT9f | .NET docs: `dotnet/README.md`, `HOW-TO.md`, `TESTS.md`, package README (scope, "do not add the `MongoDB.Driver` source"), the Loki query for the MongoDB record scope (Q14), known-gaps rows; part of MT8 | MT9e | MG7, MG8 | ☐ |
| MT7 | k8s01 validation (`dev-otel-libs`): a single-member replica set (`enableTestCommands`) and a three-member replica set, database `otelmongo_probe` (distinct from every demo database name), probe per language incl. .NET (MT9e) (find, retried find via failpoint, cursor with several batches, a change stream left idle, a transaction, duplicate-key insert and bulk, failpoint error, cancelled find, `maxTimeMS` timeout, sensitive command); the gateway connector's `database_name_attributes` read first; assertions of design MG-D8: Tempo span shape and scope, one CLIENT span per call with attempt events; the gateway Collector connector's `traces_service_graph_request_total{connection_type="database", server="otelmongo_probe"}` +1 per call (calls on `admin` on node `admin`) from both replica-set legs into one node; expired edges from the .NET transaction span stated; Python server-selection-failure span's node recorded; `getMore` count while idle reported; histogram one point per call, exemplar → operation span; Loki via `db_system_name != ""`, Loki → Tempo for a kept trace; Tempo metrics-generator naming not asserted (k8s01 runs none); observability reviewer scores per language; report in this spec | MT4, MT5, MT6, MT9e | MG7, MG8 | ☐ |
| MT11 | Demo leg (design MG-D10; owner 2026-12-07), in the same change as messaging MX19: the upsert and the find in the Go, Python, Node.js and .NET demo backends, best effort under one bound; client close in the shutdown order; unit tests (success, timeout, server down: the order still succeeds); demo dashboard panels for `db_system_name="mongodb"` (or loosened selectors). The pod is MX18's, the images MX19's, the checks MX20's and MX21's. `getMore` grouping and the expired edges of .NET transaction spans do not arise: the leg has neither. Done when the four backends write and read on k8s01 and orders succeed while `demo-mongo` is deleted once | MT7, messaging MX18 | MG9 | ☐ |
| MT12 | Follow-up for owner ruling Q2: for each language that shipped with the selected node in `server.address` (Python, Node.js or .NET spike failed), build the configured-address mechanism, remove the gap rows, CHANGELOG note (Tempo node names change); not created if every spike succeeds | MT5, MT6, MT9b | MG2 | ✅ *Not created (2026-12-11):* every Q2 spike succeeded, so no language ships the selected node in `server.address`: Go reads the connection string (MT4), Python the client's configured seeds and SRV name (MT5), Node.js the client options (MT6), .NET `MongoClientSettings.Servers` with the SRV name kept (MT9b, design MG-D7 note of 2026-12-11) |
| MT8 | Docs (last, with A50 / A13): root README matrix and scope names (`StaffOps.OtelHelper.<Package>`, .NET spans `MongoDB.Driver`), `CONSUMING.md`, per-language README/HOW-TO/TESTS, package READMEs (scope names, Go wrapper types and dark libraries/ODMs, Python clients created before `instrument_mongo()`, Node.js bundling, version gates, Loki → Tempo limits for unsampled or tail-dropped traces, attempt events, `getMore` noise from idle change streams, `runCommand` names), MkDocs library pages, dashboard panels for MongoDB in `00-start.json`, `04-db-errors.json`, `05-exemplars.json` (they hard-code `postgresql`), known-gaps rows (Node.js no exemplars, Node.js command-event gaps if MT6's spike fails, Node.js auto-connect before a bulk, Python reduced span when no command is sent, Go and .NET GridFS and Go `ClientEncryption` without spans, transaction parents per language, .NET batch size, sensitive-command code and promoted-span start, .NET no getMore link, `create_collection` two spans, .NET span scope, any Q2 gap), CHANGELOG incl. a migration note for users of contrib pymongo / instrumentation-mongodb (different spans, scope, names); release skill and `ci.yml` per ADR-017 / ADR-018 | MT7, MT9f | MG7, MG8 | ☐ |
| MT10 | CI: add `go/**` tags to the `ci.yml` push trigger (today `v*`, `dotnet/v*`, `nodejs/v*`, `ci.yml:8`) with a release gate on a `go/ext/*` or `go/v*` tag — the Go and Go-ext tests, the ext coverage gate and the core-compatibility step for the tagged module, `PARITY_RELEASE` for the Go statuses — and update the release skill (ADR-017 owner ruling 4). **A `0.3.0` task** (r4.1, 2026-12-05; spec H4): Go `go/ext/otelmongo` tags with `v0.3.0`, and the trigger and gate land before final, as ADR-018's Consequences say (r4 had deferred it) | MT2 | MG1 | ✅ *Closed 2026-12-11:* the gate in 3dd07cb (trigger, `PARITY_RELEASE` and the ext core-compatibility rule were already in c56725b, design MG-D1 note of 2026-12-11), CI green there; first measured ext coverage (Go 1.26.x): otelaws 99.2 %, otelmongo 97.8 %, otelredis 97.2 %, otelsql 97.5 %. A real `go/*` tag run is first seen at the 0.3.0 release |

## Promotion triggers (deferred work)

- **Query text** (deferred 2026-12-07, owner Q3): a consumer cannot tell a slow or
  failing MongoDB operation from others on the same collection without its shape
  → add the redacted, off-by-default option of design MG-D4's reversal action in
  the four languages, with its own parity case.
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
- **GridFS / client encryption:** a consumer uses Go or .NET GridFS, or Go
  `ClientEncryption`, and needs its spans → wrap those types (Go) or promote
  their orphan commands (.NET) (MG-D3, MG-D7).
- **awaitData `getMore` noise:** idle tailable cursors / change streams make
  the `getMore` spans a cost or a dashboard problem → an option to skip
  spans (not the metric) for awaitData `getMore` (MG-D2).
- **Metric cardinality:** collection- or database-per-tenant schemas →
  the metric-target option's default reconsidered (MG-D6).
- **`comment` context propagation:** semconv's MongoDB "Context propagation"
  leaves Development, or a consumer needs server-side trace correlation.

## Disposition of review round 2 (findings on r4.1, 2026-12-05; applied in r4.2, 2026-12-07)

Upstream facts read at pymongo 4.20.2, Node.js driver v7.10.0,
mongo-go-driver v2.10.1 and mongo-csharp-driver v3.14.1; nothing was run.

| Finding | Disposition | Where |
|---|---|---|
| B1 batch size | Applied; decided by the owner on 2026-12-07 (Q20): semconv rule kept, public `insert_many` / `insertMany` flagged, .NET counted from command events. The .NET gap is narrower than the finding on names (only a bulk of inserts) and wider on failures (no count on a failed bulk) | MG-D2, MG2 |
| H1 Node.js client bulk | Applied: third patch point, suppression, parity case `mongo.client_bulk` | MG-D3, MG-D8 |
| M1 Python server selection | Applied: full span shape; `_Op` label only when no command was sent; parity deadline fires after the command starts | MG-D2, MG-D8 |
| M2 Go cursors | Applied: spans from the monitor's `Started`, backdated; no command, no span; resume defined. The `TryNext` loop is dropped | MG-D3 |
| M3 one request type | Applied: the six .NET model types; parity rows | MG-D2, MG-D8 |
| M4 bulk error codes | Applied: lowest index, write concern, top-level cause; Node.js unwraps `errorResponse`. .NET difference recorded for unordered multi-batch bulks | MG-D5, MG-D7 |
| M5 .NET cursor id, sampler | Applied: id from the reply, `getMore` id from the request, class fixed at `OnStart`, sampler decision kept | MG-D7 |
| M6 .NET resume, names | Applied: orphan `aggregate` promoted, native-name map, `watch` → `aggregate` | MG-D2, MG-D7 |
| M7 Go GridFS, encryption | Applied as documented gaps, not wrapped; the reflection test checks returned types. .NET GridFS has the same gap | MG-D3 |
| LOW (all) | Applied: counts, citations, `w:0` example, multi-batch bulk, "0 when empty", transaction parents, attempt events, failpoint code 6, MG7 scope, MT7 connector setting, `autoConnect` gap, task rows | all three files |
| Open questions | Recorded as reviewer recommendations; decided by the owner on 2026-12-07 | design "Owner questions" |

Confirmation review of r4.2 (2026-12-07, applied in r4.3):

| Finding | Disposition | Where |
|---|---|---|
| M-1 `OnStart` skipped for unsampled calls | Applied; the stop step is made idempotent too, and a matching database is also required | MG-D7 items 0, 1; MT9a |
| M-2 error state reset loses write errors | Applied; a bulk inside a transaction is an added case (every command shares one `txnNumber`) | MG-D2, MG-D7 items 1, 2, 5; MG-D8; MT9b |
| M-3 warn-only constant, recorder lease | Applied, with a meter → source mapping; consequence recorded: no unsampled record while the recorder is not leased | MG-D7 items 6, 7; MG5; MT9a, MT9b |

M-4 concerns the messaging spec.

Review of r4.3 (2026-12-07, applied in r4.4):

| Finding | Disposition | Where |
|---|---|---|
| M1 BLOCKING retry rule reads a tag that is not there | Applied. Added to the proposed rule: a command that got **no reply** (network error) can also be followed by its retry, not only `ok: 0` and `ok: 1` with a write-concern error | MG-D2; MG-D7 items 0, 1; MT9a, MT9b |
| M2 HIGH one bucket for kept errors | Applied: one entry per command | MG-D7 item 1; MT9a |
| M3 HIGH error order when the exception is not a bulk one | Applied, with one change: "no `exception.*` tags → the last command's error" is wrong for a retried read (the driver throws the first attempt's) and for a write retry labelled `NoWritesPerformed`; the entry's error follows the driver | MG-D7 items 1, 2; MT9a, MT9b |

Confirmation of r4.4 (2026-12-07, applied in r4.5):

| Finding | Disposition | Where |
|---|---|---|
| C1 error table, row 1: a client without the settings extension can report the code of a recovered attempt | Applied: row split; a command error only for a client bulk, from the last command's entry | MG-D7 item 1 and its tests; MT9a, MT9b |

Also corrected in r4.4: a collection bulk keeps only the last write-concern error in
.NET, so that one is reported. Nothing was run; the tests compare with the
exception the test catches.

Found while checking, beyond the findings of round 2: a retried Node.js commit or abort
was two spans (patch point 4); .NET commit spans never get a status from the
driver; `abortTransaction` errors are swallowed by every driver; Go
`ErrNoDocuments` is not a failure; .NET sensitive commands lose the server
code; calls on `admin` land on another service-graph node in MT7.
