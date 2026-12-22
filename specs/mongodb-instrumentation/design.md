# MongoDB instrumentation — design

**Status**: r4.6 — reviewed, owner questions answered 2026-12-07 — ready for implementation.
r4.5 records the last owner answers (Q3, Q6, Q9, Q14, Q19, Q20) and applies C1, the
one finding of the confirmation of r4.4. r4.4 applied the
review of r4.3 (one blocking, two high, all in MG-D7). r4.2
had a confirmation review (4 MEDIUM across three specs, nothing higher); r4.3
applies the three that touch this one. r4.1
(2026-12-05) was reviewed (round 2: 1 blocking, 1 high, 7 medium); r4.2
disposes of every finding (table in [tasks.md](tasks.md)). r4.1 applied the
two reviews of r4 and recorded the owner answers Q15–Q18 of 2026-12-04. r3/r3.1 had review rounds 1 and 2
(`spec-refuter`, `observability`) and a spot check, 2026-11-30.
Requirements: [requirements.md](requirements.md). Tasks:
[tasks.md](tasks.md). Contract row: A47 (task A61 in ADR-018). Ships in
`0.3.0` in the four languages (owner ruling R1 of 2026-12-04,
[ADR-018](../decisions/ADR-018-0.3.0-scope-expansion.md), the freeze
reopened by the contract design D10 correction of 2026-12-04).

> *Amended 2026-12-07 (r4.6; owner answer on MT11):* MG-D10 is new, the MongoDB
> demo leg. It was "a demo leg or an owner-accepted gap" until then.

> *Corrected 2026-12-07 (r4.5; confirmation of r4.4, finding C1; owner
> answers of the same day). What changed:*
> 1. *MG-D7 item 1, error table, row 1 applied "write error, write-concern
>    error, command error" over all entries. Without the settings extension a
>    recovered attempt stays a separate entry, so its command error could be
>    reported for a bulk that failed for another reason, against MG4 and the
>    "client without the settings extension" bullet. The row is split, and a
>    command error is used only for a client bulk, from the last command.*
> 2. *Q3: the query-text option is deferred to after `0.3.0`: MG-D4 rewritten;
>    MG-D3, MG-D7 item 8 and MG-D8 follow.*
> 3. *Q19: the attempt event is `otelhelper.db.attempt_failed`. Q6, Q9, Q14
>    and Q20 confirm what the spec already said.*

> *Corrected 2026-12-07 (r4.2; review round 2 of r4.1, each point read in
> the driver source at the pinned tags). What r4.1 got wrong:*
> 1. *`db.operation.batch.size` could not be computed at the chosen patch
>    points: `insert_many` / `insertMany` and a bulk of inserts look the same
>    there. Public-method flag in Python and Node.js, a recorded .NET gap,
>    a defined .NET count source (MG-D2; recommended, owner Q20).*
> 2. *Node.js `MongoClient.bulkWrite` was not covered, and a retried Node.js
>    commit or abort gave two spans: more patch points (MG-D3).*
> 3. *Go cursors: a `TryNext` may send no command, and a `TryNext` loop skips
>    a check `Next` makes: spans now come from the command monitor (MG-D3).*
> 4. *Error codes of bulk errors were order-dependent (MG-D5).*
> 5. *.NET: cursor id source, sampler decision of `getMore`, the dropped
>    change-stream resume, the name map, failed commits (MG-D7).*
> 6. *The Python server-selection-failure span was not specified and the
>    `_Op` label was both forbidden and used (MG-D2).*
> 7. *Go GridFS and client encryption emit nothing (MG-D3, recorded).*
> 8. *MG-D8 gains a table of what each language passes per case.*

> *Amended 2026-12-05 (r4.1; reviews of r4 by `observability` and `spec`,
> 2026-12-04; owner answers Q15–Q18 of 2026-12-04):*
> 1. *k8s01's service graph is the Collector `servicegraph` connector,
>    whose database node is `db.namespace`, not Tempo's `server.address`
>    order: MG-D2 justification, MG-D8 / MT7 assertions and the backend
>    section corrected; the probe uses database `otelmongo_probe`.*
> 2. *Bulk writes raise outside the Python and Node.js choke points: a
>    second, bulk patch point with inner-span suppression (MG-D3, MG-D5).*
> 3. *Go: `mongo.ErrorCodes` returns `[0]` for client errors (the first
>    positive code now); wrapper set gains `Session`, counts `ChangeStream`, a
>    reflection completeness test; `WrapClient` removed (MG-D3).*
> 4. *.NET: span-name rewrite, tag-based classification, caller-driven
>    `getMore` promoted, cleanup commands dropped, unsampled records,
>    metric attributes from the harvested state, per-command reset (MG-D7).*
> 5. *Attempt events (Q16), cursor id + links, cleanup commands skipped,
>    one-span exceptions listed, operation-name table, batch size only for
>    `bulkWrite`, private context key, `server.address` exceptions listed
>    (MG-D2).*
> 6. *CI MongoDB as a single-member replica set started by a step with
>    `enableTestCommands`; new parity cases; dashboards need MongoDB panels
>    (MG-D8).*
> 7. *Python safeguards: signature-agnostic wrapper, runtime version gate,
>    patch-level CI; Node.js the same (MG-D3).*
> 8. *MT10 is a `0.3.0` task (spec H4; MG-D1).*

> *Amended 2026-12-04 (r4; owner rulings R1, R9, R10, R14; ADR-018; review
> findings of 2026-12-04, each checked that day against upstream):*
> 1. *Release: "code after `0.3.0` final (owner ruling 2026-11-30)" is
>    superseded — all four packages ship in `0.3.0` (R1, ADR-018, contract
>    D10 correction of 2026-12-04). MG-D1 updated; .NET is no longer parked
>    (MG-D7 rewritten).*
> 2. *Semconv: pinned to **v1.45.0** keys and schema URL (R10). r3 adopted
>    the v1.45 `server.address` value rule on v1.43 keys; that mix is gone.
>    Reference table re-cited at v1.45.0 (SC45). The MongoDB page and span
>    are still Development (SC45/mongodb.md:7,27).*
> 3. *Go server code: r3 used `errors.As(err, &driver.Error{})` from the
>    experimental `x/mongo/driver` package with a test pinned to the driver
>    minor (old Q1). The driver has a stable `mongo.ErrorCodes(err) []int`
>    since v2.5.0 (`mongo/errors.go:966` at v2.10.1): MG-D5 uses it, the
>    module requires ≥ v2.5.0, no `x/mongo/driver` import, Q1 withdrawn.*
> 4. *Tempo names a database node `peer.service` → `server.address` →
>    `network.peer.address:port` → database name (Tempo v3.1.1
>    `servicegraphs.go:345-395`). r3 let Go `NewMonitor` without
>    `WithServerAddress` emit no `server.address`, and Python fall back to
>    the selected node, which split the node per replica-set member; and
>    MG-D8 claimed one service-graph node per `db.namespace`, which is
>    wrong whenever `server.address` is set. MG-D2 and MG-D8 fixed.*
> 5. *Python contrib sets **no** `db.operation.name`; the upstream table said
>    "stable keys: yes from 0.65b0" without that exception. The helper sets
>    it in `request_hook` (MG-D2).*
> 6. *New: MG-D9 (scope names, R9); MG-D6 exemplars; MG-D7 .NET design
>    on the driver's command events; MG-D8 .NET parity runner, CI service and
>    k8s01 probe.*
> 7. *Citations refreshed: Node.js instrumentation-mongodb latest is
>    **0.79.1** (0.77.0 stays the release on the core's `~0.300`
>    instrumentation line); pymongo contrib **0.66b3** is the newest under
>    the repo's SDK caps (0.67b0 needs SDK 1.46).*
> 8. *Out of scope now names semconv's `comment` context propagation and
>    the community .NET package (requirements).*

> *Amended 2026-12-04, later the same day (owner answers Q2, Q11, Q12):*
> 1. *Q12: the database span covers the **whole API call, retries
>    included** (SC45/db/database-spans.md:448-454) in all four languages;
>    command-level spans are no longer the primary span. MG-D2, MG-D3,
>    MG-D5, MG-D6, MG-D7 and MG-D8 are rewritten; per-language feasibility
>    is in MG-D3 (Go needs wrapper types: open question Q15; Python and
>    Node.js patch one private driver function each and drop contrib: Q18;
>    .NET uses the native operation span and drops the command spans).*
> 2. *Q2: configured address everywhere; a failed Python or Node.js spike
>    ships with the selected node as a recorded gap plus task MT12.*
> 3. *Q11: `StaffOps.OtelHelper.<Package>` is the scope convention for every
>    opt-in package (MG-D9).*
> 4. *r4's first draft said the .NET native source sets no
>    `db.operation.name`: true of the command span only; the operation span
>    sets it (CS/MongoTelemetry.cs:160-166).*
> 5. *New reference: MongoDB's driver OpenTelemetry specification (MOT).
>    No Go, Python or Node.js driver implements it on 2026-12-04 (no
>    OpenTelemetry dependency in mongo-go-driver v2.10.1 `go.mod`, pymongo
>    4.20.2, Node.js driver v7.10.0 `package.json`).*

> *Corrected 2026-11-30 (spot check of r3, r3.1):* r3 claimed the Go
> `go.mod` bound caps the driver minor (a require is only a minimum); the
> `driver.Error` citation pointed at the wrong lines; Python's metric would
> have had per-node series until MT5 (now omits `server.*`). ADR-017 is now
> Accepted (owner 2026-11-30): MG-D1 updated.
>
> *Corrected 2026-11-30 (review round 2, r3). What r2 got wrong:*
> 1. *Python `_span_dict` key order was reversed, and the listener order
>    was missing: contrib pops the span before ending it, so the helper's
>    listener must be registered before contrib's (MG-D3, MG-D5).*
> 2. *Go: `driver.Error` has no `ErrorCodes()` method, only an exported
>    `Code int32` field in the experimental `x/mongo/driver` package (MG-D5).*
> 3. *MG6 put `network.peer.*` on the metric, contradicting MG-D2's reason for
>    the configured address; it stays on spans only.*
> 4. *Python cancellation: no discriminator named, and contrib's `error.type`
>    was not dropped; `KeyboardInterrupt` / `SystemExit` missing (MG-D5).*
> 5. *Parity runners: the .NET accepted skips, every validator's kind schema,
>    and the shared Go status were not handled (MG-D8).*
> 6. *Python coverage gate with an untested `ext/mongo.py` on legs without
>    the extra (MG-D8, ADR-017).*
> 7. *Go `server.address` when `NewMonitor` gets no URI was unspecified.*
> 8. *Smaller: name fallback `{op} {server.address:server.port}`; the metric
>    rule cited as "recommended" (database-metrics.md:61); "repo-consistent"
>    legacy keys was wrong — SQL emits more legacy keys, so `db.system`-only
>    is a deliberate MongoDB choice; sensitive commands write no record
>    message (MG5).*

> *Corrected 2026-11-30 (review round 1, r2). What r1 got wrong:*
> 1. *A duplicate key is not a failed command: a reply `{ok: 1, writeErrors}`
>    produces a **succeeded** event (MongoDB command monitoring spec), and no
>    upstream marks it ERROR. MG-D5 now covers write errors per language.*
> 2. *Python: the correlated record cannot get contrib's span from a plain
>    listener (contrib keeps it in a private dict; `failed_hook` runs only for
>    recording spans; the listener's failure has no exception and no
>    traceback). MG-D5 specifies the two paths.*
> 3. *Query text: Python contrib always sets `db.statement`/`db.query.text` to
>    the command name when `capture_statement` is off, and Node.js's
>    redacting serializer runs by default. r1's table and MG-D4 said "off".*
> 4. *Python: the span cannot be renamed "at start" (contrib starts it without
>    attributes); contrib sets `error.type=codeName` before `failed_hook`.*
> 5. *Node.js: the core's `dbTracerProvider` cannot see the error object; a
>    capture of the driver error is needed (MG-D5).*
> 6. *Parity (MG-D8) could not run as designed: the Go parity runner lives in
>    the core module, .NET needs a status, the Python lower leg pins contrib
>    0.63b0, and `PARITY_RELEASE` checks fixture statuses, not runtime skips.*
> 7. *`server.address` / `server.port`: semconv v1.45.0 (2026-11-02) defines
>    them as the configured address; r1 used the selected node (MG-D2).*
> 8. *The scope table and the A47 note named contrib otelmongo v2 as the Go
>    upstream while MG-D3 chose the helper's own monitor.*
> 9. *Smaller ones: `error.type` defaults now point to the D15 table; query
>    text parity asserts properties; sensitive commands; listener and monitor
>    chaining; span-name fallback; metric timing sources; cancellation in
>    pymongo; the Go server-code extraction risk; getMore collection rule;
>    backend impact; legacy keys = `db.system` only; "about 200 lines" and
>    two non-existent steering citations removed.*


Upstream facts were read on 2026-11-30 at the tag or commit in each link and
re-checked on 2026-12-04 where r4 changed them; review round 3 re-checks
them. Abbreviations:

- **SC45** = `https://raw.githubusercontent.com/open-telemetry/semantic-conventions/v1.45.0/docs`
  (`db/mongodb.md`, `db/database-spans.md`, `db/database-metrics.md`,
  `general/recording-errors.md`, `non-normative/db-migration.md`; line numbers
  read 2026-12-04). The helpers move from v1.43 to v1.45 everywhere in
  `0.3.0` (R10, a separate task); r3 cited **SC43** (v1.43.0), kept only in
  the dated notes above.
- **MS** = `https://raw.githubusercontent.com/mongodb/specifications/master/source/command-logging-and-monitoring/command-logging-and-monitoring.md`
- **GOV2** = `https://raw.githubusercontent.com/open-telemetry/opentelemetry-go-contrib/049bbbff335b296fc511be8a070f50fe7dbba0e7/instrumentation/go.mongodb.org/mongo-driver/v2/mongo/otelmongo`
- **GOV1** = `https://raw.githubusercontent.com/open-telemetry/opentelemetry-go-contrib/0c76f6137a2ceea80984d55e3de165924d823f71/instrumentation/go.mongodb.org/mongo-driver/mongo/otelmongo` (v0.72.0)
- **GOD** = `https://raw.githubusercontent.com/mongodb/mongo-go-driver/v2.10.1` (`mongo.ErrorCodes` at `mongo/errors.go:966`, stable API since v2.5.0)
- **PY** = `https://raw.githubusercontent.com/open-telemetry/opentelemetry-python-contrib/v0.66b2/instrumentation/opentelemetry-instrumentation-pymongo/src/opentelemetry/instrumentation/pymongo`
  (lines read at 0.66b2; **0.66b3** is the newest release under the repo's
  SDK caps, 0.67b0 needs SDK 1.46 — MT5 re-checks every PY line at the
  newest allowed release)
- **PYM** = `https://raw.githubusercontent.com/mongodb/mongo-python-driver/4.20.2/pymongo`
- **NODE** = `https://raw.githubusercontent.com/open-telemetry/opentelemetry-js-contrib/instrumentation-mongodb-v0.78.0/packages/instrumentation-mongodb`
  (lines read at 0.78.0; latest is **0.79.1**; the release on the core's
  `@opentelemetry/instrumentation ~0.300.0` line is **0.77.0** — MT6
  re-checks every NODE line at 0.77.0)
- **CS** = `https://raw.githubusercontent.com/mongodb/mongo-csharp-driver/v3.14.1/src/MongoDB.Driver`
  (3.14.1 latest on 2026-12-04; native `ActivitySource` since 3.7.0)
- **SGC** = OpenTelemetry Collector contrib v0.165.0
  `connector/servicegraphconnector/connector.go` (the k8s01 gateway's
  service-graph source; database node from `db.namespace`, :57,122-123,274-277,295-298)
- **TEMPO** = Grafana Tempo v3.1.1 metrics-generator service-graphs
  processor, `servicegraphs.go:345-395` (database node name order)

- **MOT** = `https://raw.githubusercontent.com/mongodb/specifications/4597fe9d19640643419df4c216403787a31f81e4/source/open-telemetry/open-telemetry.md`
  (MongoDB's driver OpenTelemetry specification, Status Accepted, last
  change 2026-11-27: an operation span per public API call, command spans
  nested under it, operation names, `getMore` rules; read 2026-12-04)
- **NDRV** = `https://raw.githubusercontent.com/mongodb/node-mongodb-native/v7.10.0/src`
  (Node.js driver, latest on 2026-12-04; no OpenTelemetry dependency in
  its `package.json`)
- PYM above also serves `synchronous/mongo_client.py` and
  `asynchronous/mongo_client.py` (4.20.2: no OpenTelemetry code;
  `pymongo/_telemetry.py` is logging and command-monitoring plumbing)
## Semantic conventions for MongoDB (reference)

| Item | Rule | Source |
|---|---|---|
| Stability | page and MongoDB span **Development**; the attributes used are Stable | SC45/db/mongodb.md:7,27,41-49 |
| Span | kind SHOULD be CLIENT; `db.system.name` MUST be `mongodb` | SC45/db/mongodb.md:33,43,54 |
| Span name | `{db.query.summary}` if any, else `{db.operation.name} {target}`, target = collection > stored procedure > namespace > `server.address[:server.port]`; else `{target}`; else `{db.system.name}`. Example `findAndModify products` | SC45/db/database-spans.md:52-80; SC45/db/mongodb.md:115-126 |
| `db.collection.name`, `db.operation.name` | Required; operation = the command name | SC45/db/mongodb.md:41-42 |
| `db.namespace` | Cond. Required if available: database name | SC45/db/mongodb.md:44 |
| `db.response.status_code` | Cond. Required on failure with a code: the code as a string; every MongoDB error code SHOULD be an error | SC45/db/mongodb.md:45,56,58 |
| `error.type` | Cond. Required iff failed: SHOULD match `db.response.status_code`, else the canonical exception name; instrumentations SHOULD document how it is populated | SC45/db/mongodb.md:46,60-62 |
| `server.address` | Recommended: the address in the **client configuration**, not the selected server, unchanged when the client discovers other servers; seed lists comma-joined (at most five), `mongodb+srv://host` for DNS SRV; never credentials; omitted if no safe stable value; the contacted server goes to `network.peer.*` | SC45/db/mongodb.md:49,91-99; SC45/db/database-spans.md:82-152 |
| `server.port` | Cond. Required: only for a single configured endpoint with a non-default port; with several endpoints the ports go into `server.address` | SC45/db/mongodb.md:47,64,66; SC45/db/database-spans.md:121-128 |
| At creation | collection, namespace, operation, system, `server.*` SHOULD be set at span creation | SC45/db/mongodb.md:101-109 |
| `db.query.text`, `db.query.summary` | not in the MongoDB table; the example leaves text unset. General: text collected by default only if sanitized (literals → `?`); summary SHOULD be set when readily available, generated for higher-level APIs | SC45/db/mongodb.md:125; SC45/db/database-spans.md:303,462-469,483-515 |
| Span duration | a DB span SHOULD cover the API call as the caller sees it, retries included — **the rule this spec follows** (owner ruling Q12, 2026-12-04) | SC45/db/database-spans.md:448-454 |
| Status | Unset on success (MUST); on error ERROR + `error.type`, description = exception message (SHOULD); exceptions SHOULD be recorded as log records | SC45/general/recording-errors.md:42-58,84-93 |
| `db.client.operation.duration` | Histogram, `s`, Stable, "recommended", buckets `[0.001,…,10]`, value SHOULD equal the span duration; `network.peer.*` Recommended "if applicable" | SC45/db/database-metrics.md:57-65,74,80-95; the migration guide calls it required (SC45/non-normative/db-migration.md:141-145) |
| `db.client.connection.*` | Development | SC45/db/database-metrics.md:250,442-457 |
| Migration | `database/dup` emits old and stable keys | SC45/non-normative/db-migration.md:22 |
| Context propagation | via the `comment` field, Development, SHOULD NOT be on by default — out of scope | SC45/db/mongodb.md:128-196 |
| Driver spec | an operation span per public API call, started before server selection; one span per caller-driven `getMore` batch, a sibling of the cursor-creating span; command spans nested under the operation span; operation name = the command name (`findOneAndDelete` → `findAndModify`); operation `error.type` only when the operation itself fails | MOT:140-147,163-190,192-203,280-285 |
| Command events | a reply with `ok: 1` and `writeErrors` / `writeConcernError` MUST produce a **succeeded** event; sensitive commands (`authenticate`, `saslStart`, `saslContinue`, `getnonce`, `createUser`, `updateUser`, `copydbgetnonce`, `copydbsaslstart`, `copydb`, `hello`/legacy hello with `speculativeAuthenticate`) have command and reply redacted | MS:74-76,131-166 |

## Upstream instrumentations (reference)

| | Go contrib v2 | Python pymongo 0.66b2 | Node.js instrumentation-mongodb | .NET MongoDB.Driver 3.14.1 (native) |
|---|---|---|---|---|
| Release | **no tag**: pseudo-version, `excluded-modules` (`versions.yaml:101-110` at 049bbbff); driver-v1 module tagged v0.72.0 | 0.63b0–0.66b3, one per SDK minor (PyPI); 0.67b0 needs SDK 1.46 | 0.79.1 latest; 0.77.0 on `instrumentation ~0.300` | native since 3.7.0 (CSHARP-3124) |
| Driver range | mongo-driver v2.10.1 (`go 1.25`) | `pymongo >= 3.1, < 5.0` (PY/package.py:5) | `mongodb >=3.3.0 <8` (NODE/src/instrumentation.ts:110-126) | 3.7+ (the package requires 3.9+, owner ruling 2026-12-11) |
| **Granularity** | command (`event.CommandMonitor`) | **command**: a `monitoring.CommandListener` (PY/__init__.py:119,314) | **command**: patches the wire protocol (v3) and `cmap/connection.js` (v4+) (NODE/src/instrumentation.ts:116-155) | **operation span + child command span**, both CLIENT (CS/MongoTelemetry.cs:67-94,139-178) |
| Driver hook for an operation span | **none**: `event` has only command, pool and server monitors, and command events carry no operation id (GOD/event/monitoring.go:18-91,114,181) | none public; private choke point `MongoClient._retry_internal` (server selection and retries; `operation` name; PYM/synchronous/mongo_client.py:2063, PYM/asynchronous/mongo_client.py:2069); command events carry an `operation_id` stable across retries (:1945,2090) | none public; internal choke point `executeOperation(client, operation, timeoutContext)` (NDRV/operations/execute_operation.ts:65-68) runs server selection and retries (:218-260, :375) | native operation span (above) |
| Scope | contrib's | `opentelemetry.instrumentation.pymongo` | `@opentelemetry/instrumentation-mongodb` | `MongoDB.Driver` (CS/MongoTelemetry.cs:63-65) |
| Stable keys | yes, semconv v1.45 (GOV2/mongo.go:20-21,41-56) | from **0.65b0** via the opt-in variable (contrib CHANGELOG.md:202-204), but **no `db.operation.name`** (checked 2026-12-04) | stable only since 0.74.0; variable ignored (NODE/CHANGELOG.md:71-77) | operation span: `db.system.name`, `db.operation.name`, `db.namespace`, `db.collection.name` + non-semconv `db.operation.summary` (CS/MongoTelemetry.cs:160-176); command span: non-semconv `db.command.name`, `db.query.summary`, `db.mongodb.*`, no `db.operation.name` (:79-111) |
| Server | `network.peer.address/port`, no `server.*` | `server.*` / `net.peer.*` from the connection (selected node) (PY/__init__.py:171-181) | `server.*` from the connection (NODE/src/instrumentation.ts:937-946) | operation span: none; command span: `server.address` = the selected node |
| Span name | `<collection>.<command>` (GOV2/config.go:37-44) | `<database>.<command>`, started **without attributes** (PY/__init__.py:143-182,187) | `<op> <collection>` (NODE/src/instrumentation.ts:975-981) | operation: `{op} {db}.{collection}`-style summary; command: bare command name (CS/MongoTelemetry.cs:94,162) |
| Query text | off; when on, unsanitized (GOV2/mongo.go:159-164) | **always**: the command name when `capture_statement` is off, the raw document when on (PY/__init__.py:144,161-165,239-249) | **always**, default serializer replaces every value with `?`; `enhancedDatabaseReporting` = raw (NODE/src/instrumentation.ts:950-1004) | off (`TracingOptions.QueryTextMaxLength=0`); on = unredacted, command span only |
| Failure | `SetStatus(Error, err.Error())`, no event (GOV2/mongo.go:152-154) | `Status(ERROR, errmsg)`, `error.type=codeName` before `failed_hook` (PY/__init__.py:216-238) | `setStatus(ERROR, error.message)` only (NODE/src/instrumentation.ts:1052-1056) | `exception.type/message/stacktrace` **as span attributes** (breaks ADR-014), Error status, **no `error.type`**; a server-coded command failure is recorded on the command span (with `db.response.status_code`) and the operation span gets only Error (CS/MongoTelemetry.cs:186-223); cancellation recorded as Error; Ok on command success (:135) |
| Metrics | `db.client.operation.duration`, `error.type` = Go error type, no collection (GOV2/mongo.go:81-124,190-192) | none | `db.client.connection.count` (NODE/src/instrumentation.ts:73-91) | none |
| Other | — | listener copied into a client at construction (PYM/monitoring.py:1418-1427) | `requireParentSpan` default true (NODE/src/instrumentation.ts:55-57) | `TracingOptions.Disabled` (default false: on when a listener subscribes); command events through `ClusterConfigurator.Subscribe`; `transaction` pseudo span with only `db.system.name` (:181-184) |

No upstream gives an operation-level span with MG2–MG8 behavior; only .NET
has an operation span at all. Each language needs a helper layer (MG-D3).

## MG-D1 — Versioning and release of the opt-in packages → [ADR-017](../decisions/ADR-017-ship-new-opt-ins-in-the-next-minor.md)

Delegated to ADR-017 (**Accepted**, owner 2026-11-30): option (d), as
amended for `0.3.0` by [ADR-018](../decisions/ADR-018-0.3.0-scope-expansion.md)
(owner 2026-12-04).

> *Amended 2026-12-04 (ADR-018, R1):* every MongoDB package ships in
> `0.3.0`. Go `go/ext/otelmongo` is tagged with the joint `v0.3.0` core
> release (it mirrors the core version, ADR-017 ruling 3), so the existing
> `v*` trigger runs its tests and the Go parity gate, and task MT10 (the
> `go/**` trigger) is not a `0.3.0` blocker. Python `[mongo]` ships in
> `0.3.0`, not `0.4.0` (ADR-017 ruling 2 superseded for this package).
> Node.js `-mongo` and .NET `StaffOps.OtelHelper.Mongo` join their lockstep
> sets at `0.3.0`; the exact tarball / package counts the release tooling
> checks follow ADR-018, which also adds the Kafka and RabbitMQ packages.
>
> *Amended 2026-12-05 (r4.1; spec review H4, coordinator ruling):* the
> line above that made MT10 "not a `0.3.0` blocker" contradicted ADR-018's
> Consequences (MT10 lands before `0.3.0` final). MT10 is now a `0.3.0`
> task: Go `go/ext/otelmongo` tags with `v0.3.0`, and the `go/**` trigger
> and its release gate land before final (ADR-018 is aligned by the
> coordinator).
>
> *Note 2026-12-11 (MT10):* the MT10 row's "today it fires on `v*`,
> `dotnet/v*`, `nodejs/v*` (`ci.yml:8`)" was stale when MT10 started: commit
> c56725b (semconv v1.45) had already added `go/v*` and `go/ext/*/v*` to the
> push trigger, set `PARITY_RELEASE` in `go-test` on `refs/tags/go/`, and made
> the core-compatibility step blocking for every ext module on a `go/ext/*`
> tag. MT10 therefore adds the rest of the gate in `go-test`: a step that
> checks the tag (v0/v1 SemVer, module listed in `GO_EXT_RELEASED`, `go.mod`
> module path, an ext module's required core equal to its tag version, ADR-017
> ruling 3); a coverage profile for every released ext module, with the 90 %
> gate blocking for `otelmongo` always and for the tagged module on its tag
> (the others warn); and the core-compatibility check blocking for the tagged
> module only (the others informational, blocking still on `v*`). The release
> skill gains the "Go release gate" rule. parity/README.md is updated.

ADR-017's Consequences list the CI, `verify.sh`, release-skill and Node.js
tooling changes; the .NET ones (release job package list, CI MongoDB
service) are in task MT9d (r4 cited "MT9", split into MT9a–MT9f on
2026-12-04; corrected 2026-12-05).

## MG-D2 — One span shape: one CLIENT span per API call

> *Amended 2026-12-04 (owner answers Q2, Q12):* r4 as first written made
> one CLIENT span per **command** and recorded the deviation from SC45's
> duration rule as owner Q12. The owner ruled the official semconv v1.45
> way: the database span covers the **whole API call, retries included**
> (SC45/db/database-spans.md:448-454), in all four languages; command-level
> spans are dropped as the primary span. Q2 is decided: the configured
> address everywhere, with a recorded-gap fallback (below).

> *Amended 2026-12-05 (r4.1; reviews of r4, 2026-12-04: observability
> B1, M1–M4, M8, L1, L4; spec M1–M3, H3, H6; owner answers Q15–Q18 of
> 2026-12-04):* r4 justified `server.address` by Tempo's node order and
> asserted it on k8s01, but k8s01's service graph comes from the gateway
> Collector's `servicegraph` connector, which names a database node from
> `db.namespace` (SGC:57,122-123,274-277,295-298; `testing/k8s/README.md:35-39`).
> The justification is now semconv (plus Tempo where its metrics-generator
> runs). r4 set `db.operation.batch.size` on `insertMany` (not a batch per
> SC45/db/mongodb.md:75-78), mapped `estimatedDocumentCount` to itself
> (SC45 says the command name, `count`), took Python's operation name from
> pymongo's `operation` argument (not the command name: `count_documents`
> passes `count` and sends `aggregate`), left the one-span exceptions,
> getMore-to-cursor correlation, internal cleanup commands and the
> `server.address` omission cases unstated, and let the command
> monitor / listener write onto whatever span was current. All fixed
> below; Q16 (attempt events) is decided.

> *Corrected 2026-12-07 (r4.2; review round 2: B1, M1, M2, M3, M6, LOW):*
> r4.1 asked for a batch size the patch points cannot compute; set `0` for an
> empty bulk, which every driver refuses before sending anything (pymongo
> `synchronous/bulk.py` `execute`; NDRV/bulk/common.ts:1200-1202 and
> NDRV/operations/client_bulk_write/executor.ts:44-46; GOD/mongo/collection.go:201;
> CS/MongoCollectionImpl.cs `BulkWrite`); left "one request type" undefined;
> built Go's `Next` as a `TryNext` loop; listed the one-span Node.js
> multi-batch bulk among the exceptions to one span; used a Python `w:0` bulk
> as the example of a command outside an operation (the bulk patch point owns
> that call); and cited the wrong `create_collection` lines.

**Choice.**

- **Granularity**: one CLIENT span per public API call (an *operation*),
  started before server selection and ended when the call returns or
  raises, so retries, server selection, pool checkout and
  (de)serialization are inside it (SC45/db/database-spans.md:448-454;
  MOT:140-147). No command-level CLIENT span is emitted in any language
  (owner Q16, 2026-12-04).
- **Cursors** (MOT:163-190): a caller-driven `getMore` batch is its own
  operation span `getMore {collection}`, a sibling of the cursor-creating
  span under the caller's current span. A public call that iterates
  internally (Go `Cursor.All`) is one span with its `getMore` commands
  inside; iterating a cursor in Python or Node.js (`list(cursor)`,
  `toArray()` included) is caller-driven at the driver level: one span per
  batch (recorded).
  **No command, no span**: an iteration that is served from the buffered
  batch, or finds the cursor exhausted, emits nothing. Go `Cursor.Next` calls
  the driver's `Next`, and each `getMore` it sends is one span, also when the
  server returns empty batches (MG-D3); a tailable / awaitData cursor
  and a change stream therefore produce about one span per await period
  (`maxAwaitTimeMS`) while idle — documented; dashboards group or exclude
  `db_operation_name="getMore"` (MT8). A change-stream resume after a failed
  `getMore` ends that span with its error (ERROR, one record, also when the
  resume succeeds and the caller sees no error); the `aggregate` and
  `getMore` that re-establish the stream are new spans (MOT:184-190), and
  later `getMore` spans link to the resumed `aggregate`. **Correlation**:
  the cursor-creating span and every `getMore` span carry
  `db.mongodb.cursor_id` (MOT's attribute, non-semconv, spans only, never
  on the metric; omitted when 0, MOT:252-258), and in Go, Python and
  Node.js each `getMore` span has a span link to the cursor-creating span
  (.NET cannot: an activity's links are fixed at creation and the promoted
  span is the driver's, MG-D7 — recorded).
- **No span for internal cleanup**: `killCursors` and `endSessions` (and
  Node.js auto-connect handshakes) get no operation span in any language;
  their command events are ignored (MOT:184-190 treats `killCursors` as
  cleanup).
- **Recorded one-span exceptions** (more than one span for one public
  call): Python `create_collection(check_exists=True)` sends
  `listCollections` then `create` through two choke-point calls → two
  spans (PYM/synchronous/database.py:614,628); a .NET promoted `getMore` or
  resume `aggregate` that the driver retries on server overload → one span
  per attempt (MG-D7). A bulk call split into several server batches is
  **one** span in every language.
- **Transactions**: `commitTransaction` / `abortTransaction` are operation
  spans (namespace `admin`, no collection) when a command is sent. The
  **parent** of the operations inside a transaction differs per language
  (recorded): Go `WithTransaction` an INTERNAL helper span, .NET the driver's
  `transaction` span, Python, Node.js and Go's `StartTransaction` the
  caller's span. Every driver swallows `abortTransaction` errors
  (PYM/synchronous/client_session.py `abort_transaction`,
  NDRV/sessions.ts:632, GOD/mongo/session.go:303,
  CS/Core/Bindings/CoreSession.cs:162-170), so an abort span whose error the
  caller does not get is Unset, without a record.
- **Operation name** (`db.operation.name`) = the command name the call
  sends (SC45/db/mongodb.md:42), computed from the request in every
  language or read from the first command, never from a driver-internal
  label — except Python's fallback when no command was sent (below). Shared
  table in the parity fixture (MG-D8):

  | API call | `db.operation.name` |
  |---|---|
  | `find`, `findOne` | `find` |
  | `insertOne`, `insertMany` | `insert` |
  | `updateOne`/`updateMany`/`replaceOne` | `update` |
  | `deleteOne`/`deleteMany` | `delete` |
  | `findOneAndUpdate`/`Replace`/`Delete` | `findAndModify` |
  | `countDocuments` | `aggregate` |
  | `estimatedDocumentCount` | `count` (MOT lists `estimatedDocumentCount`: recorded deviation, SC45 wins) |
  | `watch` (collection, database, client), and a change-stream resume | `aggregate` |
  | `distinct`, `aggregate`, `createIndexes`, `dropIndexes`, `listIndexes`, `listCollections`, `listDatabases` | the command name |
  | create collection, create view / drop collection / rename collection | `create` / `drop` / `renameCollection` |
  | collection `bulkWrite` with one request type | `insert` / `update` / `delete` (.NET's native rule, CS/MongoCollectionImpl.cs `CreateBulkWriteOperation`) |
  | collection `bulkWrite` with mixed types; client `bulkWrite` | `bulkWrite` |
  | `commitTransaction`, `abortTransaction` | the command name |
  | `runCommand` | the command's first key (documented: cardinality bounded by the commands the application runs) |
  | caller-driven cursor batch | `getMore` |

  **"One request type"** means the six model types of .NET's native rule:
  `InsertOne`, `UpdateOne`, `UpdateMany`, `ReplaceOne`, `DeleteOne`,
  `DeleteMany`. `[UpdateOne, UpdateMany]` and `[UpdateOne, ReplaceOne]` are
  mixed → `bulkWrite`; `[ReplaceOne, ReplaceOne]` → `update`. Go reads the
  model types. Python and Node.js read the queued statements: `multi` and
  `limit` separate One from Many, and a first key starting with `$` (or a
  pipeline array) separates update from replace, which both drivers validate
  when the request is queued (PYM/bulk_shared.py:192-273;
  NDRV/bulk/common.ts:1086-1148).
  A client `bulkWrite` carries `db.namespace=admin` and no collection, as
  MOT's `db.namespace` section and .NET's native span do, so its name is
  `bulkWrite admin` (recorded deviation from SC45's shared-collection note).
- **Name** (SC45/db/database-spans.md:52-80): `{op} {collection}` →
  `{op} {namespace}` → `{op} {server.address[:server.port]}` → `{op}`;
  `mongodb` only without an operation.
- **Stable keys** (v1.45.0): `db.system.name`, `db.namespace`,
  `db.collection.name`, `db.operation.name`; `db.operation.batch.size` per
  the next bullet. Set at span start (Go, Node.js, .NET: the call gives them
  before server selection). **Python**: namespace and collection from the
  bulk argument when present, else from the first command event (after start:
  recorded deviation from SC45/db/mongodb.md:101-109).
- **`db.operation.batch.size` (owner Q20, 2026-12-07: follow semconv)**: the
  number of submitted requests, only for a collection or client `bulkWrite`
  with two or more, whatever its `db.operation.name`; never for
  `insertMany` / `updateMany` / `deleteMany` (one operation with several
  documents, SC45/db/mongodb.md:68-89). An empty bulk is refused by the
  driver before any command: no span, so SC45's `0` never occurs. Sources:
  - **Go**: the wrapper method knows the call.
  - **Python, Node.js**: at the bulk patch point an `insert_many` /
    `insertMany` is a bulk of inserts (PYM/synchronous/collection.py:783,967
    both call `_Bulk.execute(…, _Op.INSERT)`; NDRV/collection.ts `insertMany`
    calls `this.bulkWrite`). So the public `Collection.insert_many`,
    `AsyncCollection.insert_many` and `Collection.prototype.insertMany` are
    wrapped only to set a private context flag the bulk patch point reads
    (no span of their own).
  - **.NET**: `InsertMany` also becomes a native `insert`
    (`MongoCollectionBase.cs:490-522`), so an `insert` operation **never**
    carries the attribute: recorded gap for a `BulkWrite` of inserts only.
    For the other names the count is the number of entries of `documents`,
    `updates`, `deletes` (client bulk: `ops`) summed over the operation's
    command-started events, a retried command counted once. These are the
    requests **sent**, and an ordered bulk stops at its first error, so the
    attribute is set only when the operation succeeds: a failed .NET bulk
    has none (recorded gap). It needs the package's event subscriber
    (MG-D7).
- **Python call that sends no command** (server selection or pool checkout
  fails; not a bulk, whose object gives everything): the span has
  `db.system.name` (and `db.system` by the opt-in rule),
  `db.operation.name`, `server.address` / `server.port`, `error.type` = the
  D15 name (`pymongo.errors.ServerSelectionTimeoutError`), status ERROR, and
  **no** `db.namespace`, `db.collection.name`, `network.peer.*`,
  `db.response.status_code` or cursor id; its name is
  `{op} {server.address[:server.port]}`; the metric point has the same
  attributes; the record is written. `db.operation.name` comes from
  pymongo's `operation` argument, the **only** use of that label, mapped
  `rename` → `renameCollection`, `dropSearchIndexes` → `dropSearchIndex`,
  `listSearchIndexes` → `aggregate`; `count_documents` passes `count`
  (PYM/synchronous/collection.py:2156) and so reads `count` here, not
  `aggregate`. Recorded gaps (on the connector such a span lands in no
  `db.namespace` node; MT7 states what it shows).
- **Private context key** (spec H3): each wrapper / patch puts its
  operation span under a private key (Go `context.WithValue(opKey{}, …)`,
  Python a module `ContextVar`, Node.js a private context key). The
  command monitor / listener writes only onto that span; a command outside
  any helper operation (Go `Unwrap()` use, a `killCursors` in any language)
  touches no span. Tested: the parent
  application span's attributes are unchanged.
- **Attempt events (owner Q16, 2026-12-04)**: for every attempt that
  failed and was followed by a retry, the operation span gets one span
  event `otelhelper.db.attempt_failed` (owner Q19, 2026-12-07) with
  `error.type`, `db.response.status_code` (when the server sent a code) and
  the attempt's `network.peer.address` / `network.peer.port` — **no
  message, no stack** (ADR-014-safe). On by default. The final attempt's
  failure is the span status, not an event. Only an attempt that **sent a
  command** gives an event: one that failed in server selection or pool
  checkout has no command event and leaves none (recorded). In a bulk, a
  command after a failed one is a retry only when it has the same command
  name and both commands carry the same `txnNumber` (two absent numbers are
  **not** equal, r4.4); otherwise it is the next batch. The number is read from
  the command document of the started event. Inside a
  transaction every command has the same `txnNumber`, so there a bulk's next
  write command always counts as the next batch (commit and abort are still
  recognized as retries). An attempt whose reply is `ok: 1` with a
  write-concern error is a succeeded command event and gives no attempt event
  (recorded). Sources: Go monitor `Failed`,
  Python listener `failed`, .NET harvested command spans plus the subscriber's
  `txnNumber` (MG-D7), Node.js command
  events if MT6's spike works (else a recorded gap).
- **Server** (SC45/db/database-spans.md:82-152): `server.address` = the
  configured address (seed endpoints sorted, comma-joined, at most five,
  ports inside when several endpoints and any non-default port;
  `mongodb+srv://host` for SRV; no credentials, no query string),
  `server.port` only for a single configured endpoint on a non-default
  port. `network.peer.address` / `network.peer.port` = the server of the
  last attempt, spans only. **Present on every span except** (observability
  M8): a .NET call with no command and more than one registered client, and
  a .NET client not configured through the extension (MG-D7 item 4), each
  with one diagnostics line; and any language shipping under the Q2
  fallback (selected node instead).
  *Corrected 2026-12-11 (MT7, k8s01 run mt7a, owner ruling):* the value is
  the **topology address** of the server the driver selected for the last
  attempt: the host and port of its server description (the replica-set
  member or seed name), for example `m.probe-mongo-rs3` / `27018`, **never
  the socket's remote IP**. The attempt events carry the same form. Go,
  Python and .NET already did so. Node.js read `Connection.address`, which
  is the socket's `remoteAddress:remotePort` (mongodb 7.x
  `lib/cmap/connection.js` `streamIdentifier`), while its own fallback read
  the host, so one service could mix both forms. It now reads the driver
  operation's `server.description.address`, which `executeOperation` sets
  before each attempt (7.0.0 `lib/operations/execute_operation.js:208`,
  7.10.0 `:214`); an attempt without one gives no `network.peer.*`. This
  departs on purpose from the registry wording "IP address or UNIX domain
  socket name" (SC45/registry/attributes/network.md:32): the member name is
  MongoDB's own member identity and the value the four languages and a
  backend query (`network.peer.address="<member>"`) share. The parity cases
  `mongo.find_network_peer` and `mongo.retry_attempt_event` assert one host
  (no brackets, port, list or path) and a port in 1–65535; the CI replica
  set's member is `127.0.0.1`, so there the topology and socket forms
  coincide, and the k8s01 MongoDB check (`testing/k8s/mongoprobe.py`)
  asserts the member host on every operation span and attempt event.
  Sources per language:
  - **Go**: `otelmongo.Connect(ctx, uri, opts...)` (MG-D3); an empty or
    unparsable URI fails fast (contract R8).
  - **Python**: the client the wrapped method runs on (seed list, SRV
    host; private attributes, pinned; MT5 spike).
  - **Node.js**: the `MongoClient` given to `executeOperation` /
    owning the bulk (`client.options`, MT6 spike).
  - **.NET**: the `MongoClientSettings` extension (MG-D7).
  **Backends**: SC45 defines the value; Grafana Tempo's metrics-generator
  names a database node from `server.address` before
  `network.peer.address:port` and the database name (TEMPO:345-395), so
  where it runs the node is one per client configuration. The OpenTelemetry
  Collector `servicegraph` connector — what k8s01 runs — names the database
  node from **`db.namespace`** (SGC:57,122-123,274-277,295-298), so there
  every client and cluster using the same database name shares one node.
- **Configured-address fallback (owner ruling Q2, 2026-12-04)**: if the
  Python, Node.js or .NET mechanism cannot read the configured address,
  that language **still ships** with the last attempt's server in
  `server.address`, as a recorded gap (`docs/site/library/overview.md`
  "Known emitted-telemetry gaps", the package README) plus follow-up task
  MT12. The language is not held.
- **Legacy keys**: `db.system=mongodb` only, by the contract rule "Database
  semconv opt-in" (present unless the variable holds `database` without
  `database/dup`). No other legacy MongoDB key in any language. A
  **deliberate MongoDB choice, not the repo's SQL rule** (Go `ext/otelsql`
  also emits `db.name`, `go/ext/otelsql/sql.go:126-129`; Python SQL emits
  the full set in dup mode, contract design D1 row "Database semconv
  opt-in", L-f). Confirmed by the owner (Q9, 2026-12-07).
- **No `db.query.summary`** (owner Q6, 2026-12-07; SC45 says SHOULD when readily
  available: a recorded departure). .NET's
  non-semconv `db.operation.summary` is dropped (MG-D7).
- **Parity scope**: identical for server-coded failures; client-side
  `error.type` values follow each language's D15 default (recorded).

**Justification.** Owner ruling Q12: SC45's duration rule, and the metric's
"value SHOULD be the same as the span duration"
(SC45/db/database-metrics.md:63). One span per call gives one database edge
per call on both the connector and Tempo. MongoDB's driver specification
models the same operation span (MOT:140-147). The configured address is
what SC45 defines. Attempt events keep the early signal of a sick member
(observability M7) without a second CLIENT span.

**Trade-offs.** No upstream in Go, Python or Node.js has an operation span
(MG-D3). Idle tailable cursors and change streams emit a span per await
period. On the connector the database node is per database name, not per
client.

**When it would be wrong.** Semconv makes the MongoDB span Stable at the
command level; or the getMore noise outweighs its value (promotion trigger
in tasks.md: an option to skip awaitData `getMore` spans).

**Reversal action.** Back to command-level spans (r4 as first written,
2026-12-04): Go monitor spans, Python and Node.js command spans, .NET
command spans kept and operation spans dropped; the `error.type`,
span-name and operation-name rules then apply per command (spec LOW);
CHANGELOG migration note (span count and durations change). For the
address: move the selected node into `server.address` and drop
`network.peer.*`. For attempt events: stop emitting them (additive, no
query depends on them).

**Alternatives.** Command-level spans: rejected by Q12. Both levels as
CLIENT spans: rejected (two database edges per call). Command child spans
for attempt detail: rejected by Q16 (span events instead). Selected node
in `server.address` by default: rejected (SC45, Q2). The full legacy key set
in dup mode, as Python SQL: rejected by Q9. `db.operation.batch.size` on
`insertMany` (against SC45/db/mongodb.md:68-89) or nowhere: rejected by Q20. Cursor id only, no
link: rejected where a link is possible (a link is navigable in Tempo).

## MG-D3 — How each language gets the operation span

> *Amended 2026-12-04 (owner answer Q12):* r4 as first written used
> command-level upstreams (Go monitor, Python and Node.js contrib, .NET
> command events). An operation span needs a different base in each
> language; this decision is rewritten. Per-language feasibility is stated
> with evidence; Go is an open question (Q15).

> *Amended 2026-12-05 (r4.1; owner answers Q15 and Q18 of 2026-12-04;
> reviews of r4: observability B2, M4, M5, spec B1, H6, M5, M6, M9):*
> Q15 (Go wrapper types) and Q18 (Python / Node.js patches, contrib
> dropped) are **accepted**, with safeguards. r4 said Python and Node.js
> patch "one function each": false — bulk writes raise their errors
> **outside** the single choke point (pymongo 4.20.2
> `synchronous/bulk.py:309-319`; Node.js v7.10.0 `bulk/common.ts:555-625,1231-1249`,
> `collection.ts:320-411`), and Node.js runs one `executeOperation` per
> server batch, so a bulk call gave several spans and a span-less error.
> Each now has a second, bulk patch point with inner-span suppression. Go's
> set gains `Session` and counts `ChangeStream` (9 methods); r4's
> `WrapClient(client, uri)` could not attach the command monitor (it is
> set when the client is built) and is removed; "about 50 methods" was not
> counted (now unmeasured).

> *Corrected 2026-12-07 (r4.2; review round 2: H1, M2, M7, LOW; and one
> defect found while checking them):* r4.1 swapped the `Client` and
> `Collection` method counts; missed Node.js `MongoClient.bulkWrite`, whose
> executor runs one `executeOperation` per batch plus `getMore`s and raises
> its error outside them (NDRV/operations/client_bulk_write/executor.ts:82-146);
> missed that Node.js `commitTransaction` / `abortTransaction` call
> `executeOperation` a second time to retry (NDRV/sessions.ts:500,524,608,621),
> so a retried commit was two spans; and started Go cursor spans before
> knowing whether a command is sent (GOD/x/mongo/driver/batch_cursor.go:269-276).
> Q18's safeguards apply to the added patch points.

**Choice.**

- **Go — wrapper types (accepted, owner Q15, 2026-12-04).** The v2 driver
  has no operation-level hook (GOD/event/monitoring.go:18-91,114,181;
  concrete `*mongo.*` structs), so `go/ext/otelmongo` mirrors the driver's
  API: `Client`, `Database`, `Collection`, `IndexView`, `SearchIndexView`,
  `Cursor`, `ChangeStream`, `Session` (counted at v2.10.1, exported
  methods: 12, 14, 25, 7, 5, 11, 9, 13; how many send commands:
  unmeasured). Each command-sending method starts the operation span, calls
  the driver, ends the span; cursor iteration is the exception (below).
  - **Entry point**: `otelmongo.Connect(ctx, uri, opts...)` builds the
    driver client with the helper's `event.CommandMonitor` chained in front
    of any monitor in `opts` (`WithNext` semantics; `SetMonitor` replaces)
    and returns the wrapper `*otelmongo.Client`. There is **no**
    `WrapClient` for a client built elsewhere (spec M5: the monitor could
    not be attached; `network.peer.*` and attempt events would be silently
    missing).
  - **Session**: `StartSession` / `UseSession` / `WithTransaction` return
    or pass a wrapper `Session` whose `CommitTransaction` and
    `AbortTransaction` are operation spans (MOT:578-580); `WithTransaction`
    creates an **INTERNAL** span without `db.*` keys (so no database edge)
    that parents the callback's operation spans; the callback receives a
    context carrying the wrapper session.
  - **Cursor and ChangeStream iteration**: the wrapper calls the driver's
    own `Next` / `TryNext` / `All` with a private iteration state in the
    context, and the **command monitor** creates the spans. A `TryNext` loop
    in place of `Next` is not used: it would skip the driver's
    `MaxAwaitTime` check (GOD/mongo/cursor.go:242).
    - `Started` of a `getMore` (or a resume `aggregate`) starts a CLIENT span
      under the caller's span, **backdated** (`trace.WithTimestamp`) to the
      start of the iteration call, or to the end of the previous command in
      the same call, so checkout time is inside it. No `Started`, no span.
    - `Succeeded` ends it. `Failed` leaves it pending: the same command
      again (a `getMore` with the same cursor id, an `aggregate` after an
      `aggregate`) is a retry → attempt event; an `aggregate` after a failed
      `getMore` is a **resume** → the `getMore` span ends with its error at
      its failure time and a new span starts; the call returning ends it
      with the returned error. `killCursors` is ignored.
    - `All` is one span, created at its first `Started` and backdated to the
      call; a result that fits the first batch gives none.
    - An iteration that needed a batch (empty buffer, non-zero cursor id) and
      returns a new error without any `Started` (checkout failure, expired
      context) gives one `getMore` span with that error, so the failure is
      not lost.
    - The metric point and the record follow the span.
  - **`mongo.ErrNoDocuments`** (`FindOne`, `FindOneAnd*`) is an empty result,
    not a failure: Unset, no record. The other drivers return null / None.
  - **Completeness test** (owner Q15): a reflection test lists the exported
    methods of each driver type (`reflect.TypeOf(&mongo.Collection{})` …)
    against the wrapper's method set and **fails when the driver's set
    grows** (or shrinks), naming the method; run on every Go CI job, so a
    driver bump cannot add an uninstrumented method silently. It also checks
    **returned types**: a wrapper method may not return a driver type that
    can send commands (`Client`, `Database`, `Collection`, `Cursor`, …)
    outside an explicit allow-list: `Unwrap()` and `Database.GridFSBucket`.
  - **Not instrumented (recorded gap)**: `GridFSBucket` (14 methods; returned
    by `Database.GridFSBucket`, GOD/mongo/database.go:1004) and
    `ClientEncryption` (13; built from a driver client,
    GOD/mongo/client_encryption.go:35, so it needs `Unwrap()`) emit no spans
    in Go. .NET GridFS is dark too: its bucket runs the driver's operations
    without an operation span (CS/GridFS/GridFSBucket.cs:87-94), so MG-D7
    drops their commands except `getMore` and any `aggregate`. Python and
    Node.js GridFS is expected to go through the patched paths, one span per
    inner operation (unverified: their GridFS source was not read; MT5 / MT6
    check it). Documented rather
    than wrapped: no consumer has asked for it; promotion trigger in
    tasks.md.
  - **`Unwrap()`** returns the driver value, uninstrumented (documented).
  - **Consumers that go dark** (owner Q15): libraries, ODMs and helpers that
    take or return `*mongo.Client` / `*mongo.Collection` (or build their own
    client) bypass the wrappers and emit nothing; documented in the package
    README and the known-gaps page.
  - *Amended 2026-12-10 (task MT4, as built):* (a) `Connect(ctx, uri,
    opts ...otelmongo.Option)`: the driver's client options come through
    `WithClientOptions(...)` (Go has one variadic type per call; the
    instrumentation options `WithTracerProvider`, `WithMeterProvider`,
    `WithoutMetricTarget` share the list), applied after `uri`; the helper's
    monitor calls the application's monitor of the merged options. (b) The
    commits and aborts that `WithTransaction` and `EndSession` send are spans
    the monitor creates (as cursor batches), under the INTERNAL span; inside
    `WithTransaction` they start when sent, not backdated. A commit after the
    callback ran again is counted as a retry of the failed commit (attempt
    event), a recorded approximation. (c) Explicit `CommitTransaction` /
    `AbortTransaction` also create their span at the first command, so a
    transaction that sent nothing has none; a call that fails before any
    command (no transaction started) still has one ERROR span. (d) The metric
    carries no legacy `db.system` (MG6 lists its attributes; spans keep it).
    *Amended later on 2026-12-10 (MT4 review):* (e) the span of an iteration
    that sent no command is made only for a failure (checkout error,
    deadline), not for the caller's cancellation, which is no failure (MG4,
    MG-D5 item 5); (f) a `getMore` after a failed one is a retry only with
    the same cursor id; (g) an `abortTransaction` span left open when the
    call ends (inside `WithTransaction`) ends Unset whatever the call
    returns; (h) a driver call that panics ends its span ERROR, writes the
    record (the panic's type only) and the point, then panics again.
  - Cost: consumers change their own `*mongo.*` types to the wrappers (an
    API change in their code); a driver method added upstream needs a
    wrapper release (the reflection test makes it a CI failure, not a
    silent gap). Driver ≥ v2.5.0; only `go.opentelemetry.io/otel` and the
    driver's public packages.
- **Python — two patch points on pymongo, contrib not used (accepted,
  owner Q18, 2026-12-04)**, plus the span-less `insert_many` flag of MG-D2
  (r4.2, sync and async; accepted with Q20, 2026-12-07).
  1. `MongoClient._retry_internal` and `AsyncMongoClient._retry_internal`
     (PYM/synchronous/mongo_client.py:2063, PYM/asynchronous/mongo_client.py:2069):
     every retryable read, write and cursor batch, server selection and
     retries inside.
  2. The bulk paths, which raise outside it: `_Bulk.execute` (sync and
     async) and `_ClientBulk.execute` (pymongo `synchronous/bulk.py`,
     `client_bulk.py` and the async twins) own the span for `insert_many`,
     `bulk_write` and client `bulk_write`; while a helper operation span is
     active (the private `ContextVar`, MG-D2), patch point 1 starts no span.
  **Safeguards** (owner Q18): the wrappers take `*args, **kwargs` and read
  only what they need (`session`, `operation` as the fallback name of a call
  that sent no command, MG-D2, the bulk
  object) by name or position checked at patch time, because the signature
  changed in 4.8 (`operation`, `operation_id`), 4.17 (`is_run_command`,
  `is_aggregate_write`) and the **patch** release 4.20.1 (`conn_mgr`) (spec
  H6); `instrument_mongo()` checks the installed pymongo version against the
  tested range — **outside it: one diagnostics line, nothing patched, the
  application unaffected**; a missing attribute behaves the same; CI runs
  the newest patch of every supported minor (MT5). `db.operation.name`
  comes from the first command event or the bulk request list (MG-D2
  table), and from pymongo's `operation` label only when no command was sent
  (MG-D2). The helper's
  `CommandListener` is registered by `instrument_mongo()`; pymongo copies
  listeners into a client at construction (PYM/monitoring.py:1418-1427), so
  a client created before `instrument_mongo()` has no listener: detected on
  its first operation (the client's listener list lacks the helper's), one
  diagnostics line, documented (spec M9). Namespace before server
  selection: MG-D2 (from the bulk object, else a recorded gap).
  *Amended 2026-12-10 (task MT5, as built; read at pymongo 4.13.0, 4.13.2, 4.14.1, 4.15.5, 4.16.0,
  4.17.0, 4.18.3, 4.19.0, 4.20.0 and 4.20.2, nothing run):* (a) **tested range**: minors 4.13–4.20
  (`pymongo>=4.13,<4.21`; 4.13 is the first whose `AsyncMongoClient` is out of beta — 4.12.1
  `asynchronous/mongo_client.py:197` "currently in beta"; 4.19 and 4.20 need Python ≥ 3.11, so the 3.10 leg
  stops at 4.18). Over that range `_retry_internal(self, func, session, bulk, operation, …)` keeps its first
  four parameters (the later ones are added at the end; `_retry_with_session` passes them by keyword,
  `_retryable_read` and the commit / abort path by position), `_Bulk` / `_AsyncBulk` / `_ClientBulk` /
  `_AsyncClientBulk` `.execute` keep their signatures, `_Bulk.ops` holds `(op_type, document)` with
  `multi` / `limit` and `_ClientBulk.ops` `(kind, document)`, and `abort_transaction` swallows
  `(OperationFailure, ConnectionFailure)`. (b) **Q2 spike succeeded**: the configured address is read from the
  client every patch point reaches (`self`, `bulk.collection.database.client`, `bulk.client`):
  `_resolve_srv_info["is_srv"]` / `["fqdn"]` for SRV, else `_resolve_srv_info["seeds"]` (`_seeds`), both set in
  `__init__` before any DNS lookup in every version above; pymongo lower-cases host names when it parses them
  (`uri_parser_shared.parse_host`), so Python reports `DB.example.com` as `db.example.com` where Go keeps the
  case (recorded). No MT12 for Python. (c) **Records under the package scope** (Q14): the record channel is
  the child logger `staffops_otel_helper.failure.mongo`; the helper's `HelperLogHandler` exports its records
  under `StaffOps.OtelHelper.Mongo` with the helper's version, and the stdout fallback writes that name in its
  `logger` field (`_scope.RECORD_LOGGERS`). (d) **First command**: handshake and authentication commands
  (`hello`, `isMaster`, `saslStart`, `saslContinue`, `authenticate`, `getnonce`) and `killCursors` /
  `endSessions` never name an operation unless the call itself is that command; `db.collection.name` only for
  collection commands (a `createUser` value is a user name). (e) **getMore links** are added when the
  `getMore` command starts (`Span.add_link`, API ≥ 1.23), from a map of up to 4096 open cursors keyed by
  server and cursor id. (f) The listener check of spec M9 reports once per process, not once per client.
  (g) A second `instrument_mongo()` replaces the options; options `tracer_provider` / `meter_provider` were
  added (Go has `WithTracerProvider` / `WithMeterProvider`). (h) Exhaust cursors read later batches without a
  command: such a batch is a `getMore` span without the command facts (recorded). (i) GridFS (`gridfs`
  4.20.2) calls only collection methods: one span per inner operation, through the patched paths.
  *Corrected 2026-12-10 (MT5 review):* (h) was wrong. Later exhaust batches are read over the pinned
  connection: pymongo 4.13 to 4.20.0 do it in `_run_operation`'s `if operation.conn_mgr:` branch, outside
  `_retry_internal`, so those batches have **no span**; from 4.20.1 `_run_operation` passes `conn_mgr` to
  `_retryable_read` (no `conn_mgr` branch left), so each batch is a `getMore` span with the command facts
  (pymongo publishes a started event for a `moreToCome` read too: 4.13.0 `server.py:186-200`, 4.20.2
  `command_runner.py:166-176`); recorded, tested per version. (j) pymongo 4.13 and 4.14 call
  `_retry_internal(…, operation=_Op.ABORT)` for commit and abort alike (4.13.0 `client_session.py:858`), so
  `ClientSession._finish_transaction_with_retry(self, command_name)` (sync and async, same signature in 4.13–4.20)
  is wrapped to name the span; only an abort is treated as swallowed. (k) Record text: server messages only
  (`errmsg`; bulk errors `batch op errors occurred: ` + the lowest-index write error's, else the write-concern
  error's), never `str(exc)`, whose `, full error: {details}` carries documents (`op`, `errInfo`); the stack's
  message line is that text, and a sensitive command's stack has no source lines. (l) `NotPrimaryError` (an
  `AutoReconnect`) keeps the server reply in `details`: its code is `db.response.status_code`, as Go's
  `mongo.ErrorCodes`. (m) The listener is process-wide: commands pymongo's internal clients send inside an
  application call (client-side encryption: key vault, mongocryptd) count as that call's commands (recorded gap).
  (n) An operation is marked done when it ends: a context copied during the call (a task it created) neither
  suppresses later spans nor receives command facts. (o) `_EventListeners.event_listeners` is a method in
  4.13–4.20 (`monitoring.py:1494` / `:1476`): the listener check calls it. (p) **Floor raised to 4.17** (MT5 CI
  on pymongo 4.13.0, 2026-12-10: `create_collection` gave only the `listCollections` span and `db.command` none):
  up to 4.16.0, `Collection._create`, `create_indexes`, `drop_indexes`, the search-index methods, `rename`,
  `Database.command` / `cursor_command`, `drop_collection` and `MongoClient.drop_database` check out a
  connection directly (`_conn_for_writes` / `_conn_for_reads`; 4.16.0 `collection.py:656,2240,2490,3120`,
  `database.py:934,1022,1250`, `mongo_client.py:2431`), outside `_retry_internal`, so those calls had no span;
  4.17.0 routes all of them through it (no such call left outside `mongo_client.py`'s own retry, cleanup and
  bulk paths). The range of (a) is therefore minors 4.17–4.20 (`pymongo>=4.17,<4.21`); the commit / abort label
  of (j) no longer occurs in the range, and the wrapper stays so the name never depends on the label.
- **Node.js — patches on the driver, contrib not used (accepted, Q18; r4.2
  adds points 3 and 4, accepted by the owner 2026-12-07, and the `insertMany`
  flag, accepted with Q20 the same day).** The helper's own `InstrumentationBase` (official
  `@opentelemetry/instrumentation`) patches, with
  `InstrumentationNodeModuleFile`:
  1. `mongodb/lib/operations/execute_operation.js` `executeOperation(client,
     operation, timeoutContext)` (NDRV/operations/execute_operation.ts:65-68;
     server selection and retries :218-260,375), skipping
     `KillCursorsOperation`, `EndSessionsOperation` and auto-connect
     (observability M5);
  2. `mongodb/lib/bulk/common.js` `BulkOperationBase.prototype.execute`,
     which owns the span for `insertMany`, `bulkWrite` and their batches and
     raises the bulk error (NDRV/bulk/common.ts:555-625,1231-1249;
     NDRV/collection.ts:320-411);
  3. `mongodb/lib/operations/client_bulk_write/executor.js`
     `ClientBulkWriteExecutor.prototype.execute`, which owns the span of
     `MongoClient.bulkWrite`: its batches, their result-cursor `getMore`s and
     the error it builds at the end
     (NDRV/operations/client_bulk_write/executor.ts:82-146);
  4. `mongodb/lib/sessions.js` `ClientSession.prototype.commitTransaction` and
     `abortTransaction`, which own the span over both `executeOperation`
     calls of a retry; the span is created at the first inner
     `executeOperation`, so an empty transaction gives none.
  While 2, 3 or 4 is active, patch point 1 starts no span (private context
  key). `Collection.prototype.insertMany` is wrapped only to set the flag of
  MG-D2. **Recorded gap**: on a client that is not connected
  yet, `Collection.bulkWrite` / `insertMany` auto-connect **before** patch
  point 2 (NDRV/collection.ts `bulkWrite`), so the connect time is outside
  the span, and a failed connect raises without a span. Single operations
  connect inside patch point 1.
  **Safeguards**: at `mongoInstrumentation()` the installed
  `mongodb/package.json` version is checked against the tested range —
  outside it: one diagnostics line, nothing patched (spec M6); the
  patches are argument-agnostic (`...args`, reading `client` and
  `operation` by position, checked); CI runs the newest patch of each
  supported major/minor; the README states that bundled applications
  (the driver inlined by a bundler) are not patched (CommonJS file
  patching; ESM applications importing the CommonJS driver are covered —
  spec review, checked). `network.peer.*` and attempt events
  need command events in the operation's async context (`monitorCommands`,
  MT6 spike), else recorded gaps.
  *Amended 2026-12-10 (task MT6, as built; read at mongodb 6.10.0 to 6.22.0 and the newest patch of
  every 7.x minor, 7.0.0 to 7.10.0, nothing run):* (a) **tested range**: minors 7.0–7.10. The patch points
  have the same shape in all of them (`exports.executeOperation = executeOperation`, every caller reading
  `execute_operation_1.executeOperation` at call time; `BulkOperationBase.prototype.execute` with the
  public `batches` getter; `ClientBulkWriteExecutor.prototype.execute`; `ClientSession.prototype`
  `commitTransaction` / `abortTransaction` / `withTransaction`; `Collection.prototype.insertMany` calling
  `this.bulkWrite`; `MongoClient.prototype.connect`). 6.x is left out: before 6.19 `executeOperation`
  does not keep the attempt's server on the operation (`operation.server = server` first in 6.19.0
  `lib/operations/execute_operation.js`), and 6.19–6.22 would add four CI legs for a line in
  maintenance (owner choice to widen). The gate is in each file patch (`supportedVersions: ['*']`, the
  version checked by the patch: one diagnostics line, nothing patched) and at `mongoInstrumentation()`
  when the app's `mongodb/package.json` resolves; a pre-release is outside the range. (b) **Q2 spike
  succeeded**: the configured address is read from `client.options`, which `new MongoClient()` parses
  before any connection (`lib/mongo_client.js`): `srvHost` first (the driver later overwrites
  `options.hosts` with the resolved members), else the seed list `options.hosts` (`HostAddress`, host
  lower-cased by the driver, as Python; Go keeps the case). No MT12 for Node.js. (c) **Commands of an operation**
  (*superseded the same day by the owner ruling below*: the first build turned `monitorCommands` on and
  listened to the command events). As built after the ruling: the package patches
  `Connection.prototype.command(ns, cmd, options, responseType)`, async in every 7.x release (7.0.0
  `lib/cmap/connection.js:341`, 7.10.0 `:346`), which each attempt awaits (`lib/sdam/server.js:208,227`),
  so it runs in the operation's async context under the private key. It reads `this.address`
  (`network.peer.*`), the command's first key, `cmd.txnNumber` (the bulk retry rule), the thrown error
  (attempt events) and, for a cursor command only, the reply's cursor id (`CursorResponse.id`, which the
  cursor reads too; a plain reply's `cursor.id`). Handshake, authentication and cleanup commands are
  filtered by name. `CryptoConnection.prototype.command` calls `super.command`, so an encrypted command is
  seen once. `network.peer.*` falls back to `operation.server`. (*Corrected 2026-12-11, MG-D2:* `this.address`
  is the socket IP; `network.peer.*` now comes from the attempt's `operation.server.description.address`
  for the command and the fallback alike.) The parity cases
  `mongo.find_network_peer` and `mongo.retry_attempt_event` are `pass`.
  *Owner ruling 2026-12-10 (review of a7ff9e2, HIGH H1):* **never turn command monitoring on** for
  application clients. With `monitorCommands` on, mongodb 7.x deserializes every reply a second time to
  build the event (`lib/cmap/connection.js:323-330`): double CPU and memory per batch, up to 16 MiB; it
  also overrode an explicit `false` and stayed on after shutdown. The `connect` wrapper and the listeners
  are removed; the patched files are `execute_operation.js`, `bulk/common.js`,
  `client_bulk_write/executor.js`, `sessions.js`, `collection.js` and `cmap/connection.js`. (d) **Names and keys at span start** from the operation:
  `commandName` (the driver's own contract: "must match the first key of the command object sent to the
  server", `src/operations/operation.ts`), `runCommand` → the first key of `operation.command`,
  `db.namespace` = `operation.ns.db`, the collection from the operation's fields for collection commands
  only; a call whose operation does not name its collection (`create`) takes it from its first command
  event (the span renamed, as Python). A `getMore` gets its cursor id and its link at start
  (`operation.cursorId`); the creating span's cursor id comes from its reply (command event) or from the
  call's result (`CursorResponse.id`); the link map is keyed by the cursor id, bounded at 4096. Cursor ids
  above 2^53 lose precision as span attributes (JavaScript numbers), the link keeps the exact id
  (recorded). (e) **Commit and abort** are named by the patched method, never by a label; their span starts
  at the first inner `executeOperation`; a call that fails before any command gets one ERROR span (Go rule
  (c)); an abort the driver swallows is Unset, and any abort inside `withTransaction` (a span-less wrapper
  sets a private key) is Unset whatever it returns (Go rule (g)). (f) **Records** under the package scope:
  the core's DB channel takes the logger name (`emitScopedFailureRecord`, logger and scope
  `StaffOps.OtelHelper.Mongo`; the OTel logger has no scope version, a recorded difference from Python),
  the text from server messages only (the lowest-index write error's `errmsg`, then the write-concern
  error's, then a client bulk's `cause`; never `errInfo`, `keyValue` or documents), through the core's
  credential masking; a sensitive command's record has no text and its stack header is the type only
  (Node.js stacks carry no source lines). (g) **Unwrapping**: a `MongoBulkWriteError` whose
  `errorResponse` is an `Error` is read as that error (type, code, cancellation, text, stack). A driver
  error that carries a server reply keeps its code (`code`, else `errorResponse.code`); only errors named
  `Mongo*` give codes (a `DOMException`'s own `code` never counts). (h) An operation is marked done when
  it ends: a context copied during the call neither suppresses later spans nor receives command facts.
  (i) The duration histogram is created in `_updateMetricInstruments` (no exemplars, MG6); the metric
  carries no legacy `db.system` (as Go and Python). (j) `setup()` refuses contrib
  `@opentelemetry/instrumentation-mongodb` next to the package (its name is in `coveredInstrumentations`).
  (k) GridFS (7.10.0 `lib/gridfs/index.js`, `upload.js`, `download.js`) calls only collection methods
  (`insertOne`, `find`, `deleteMany`, `createIndex`, `listIndexes`, `drop`): one span per inner operation,
  through the patched paths.
  *Corrected 2026-12-11 (MT6 CI on aa7dd47):* (l) mongodb 7.x drops a `batchSize` of 0 from an aggregate
  (`src/operations/aggregate.ts:133`, `if (options.batchSize && …)`), so the Node.js runner of
  `change_stream_resume` passes it as the aggregate's `cursor: {batchSize: 0}` option (sent as is, `:132`, and
  kept on resume); with `batchSize: 0` the first batch held the change and no `getMore` was sent (one span instead
  of four). (m) From mongodb 7.8 `timeoutMS` (CSOT) has no effect (the driver's `mongodb.d.ts`, 32
  "`timeoutMS` has no effect" deprecations; cursors clear it, `lib/cursor/abstract_cursor.js:49-50`), so the
  Node.js client-side deadline of `client_timeout_ms` is the client's `socketTimeoutMS` on 7.8+
  (`MongoNetworkTimeoutError`, a failure) and `timeoutMS` on 7.0–7.7 (`MongoOperationTimeoutError`); the package
  itself was right (a timeout is ERROR), the call simply did not time out.
- **.NET — the native operation span** (MG-D7; scope `MongoDB.Driver`
  documented, owner Q17).

**Justification.** Owner rulings Q12, Q15, Q18. Go has no hook and no
monkeypatching; Python and Node.js are patchable, and the choke point plus
the few callers that run it several times or raise outside it (bulk, and in
Node.js client bulk, commit and abort) cover every operation with less
surface than wrapping each public method. Keeping contrib would add a CLIENT span per command (two database
edges per call). .NET's driver already models the operation span.

**Trade-offs.** Go's consumer-facing API cost and dark libraries/ODMs.
Python and Node.js depend on private/internal driver functions (pinned,
version-gated, signature-agnostic, patch-level CI). The helper owns span
creation in three languages. Contrib users migrating see different spans
(CHANGELOG migration note, MT8; observability L6).

**When it would be wrong.** A driver ships native tracing per MOT (Go,
Python, Node.js have none on 2026-12-04): then the helper subscribes it and
fixes its output as for .NET.

**Reversal action.** Per language, switch to the driver's native tracing
when it exists (subscribe and fix, as MG-D7); or back to command-level
upstreams (MG-D2 reversal, with the error-type and name rules per command).

**Alternatives.** Go: grouping command events into operations — rejected
(no operation id, no end event). Go `WrapClient` — rejected (no monitor).
Python / Node.js: wrapping every public method — rejected (larger, sync +
async twice, misses internal paths); one choke point only — rejected (bulk
errors outside it, spec B1); contrib kept with re-scoped command spans —
rejected (double edges). Community .NET package: rejected (principle 1).

## MG-D4 — No query text in 0.3.0

> *Amended 2026-12-07 (r4.5; owner answer Q3):* r4.4 also had an option that
> recorded the first command document with every scalar replaced by `?`. The
> owner deferred it to after `0.3.0`; its design is the reversal action below
> and its promotion trigger is in tasks.md.

**Choice.** **No** `db.query.text` and no `db.statement` on the
operation span, in every language, and no option to add them (Go, Python,
Node.js create the span and set none; .NET keeps the driver's
`QueryTextMaxLength = 0`, whose non-zero value would record unredacted text
on command spans). Never on the metric. **Sensitive commands** (MS:131-166)
get no failure detail either, in all four languages. The parity case
`mongo.find_attributes` asserts that both keys are absent.

**Justification.** The MongoDB example leaves text unset
(SC45/db/mongodb.md:125); SC45 allows sanitized text by default
(SC45/db/database-spans.md:462-469) but A25/ADR-014 keep values out of
spans; a MongoDB document can be large and nested.

**Trade-offs.** Less detail when debugging: the span says which operation and
collection, not which filter.

**When it would be wrong.** A slow or failing operation cannot be told from
others on the same collection without its shape.

**Reversal action.** Add the deferred option (additive, off by default): the
first command document of the operation, every scalar replaced by `?`, keys
and nesting kept, without `lsid`, `$db`, `$clusterTime` and `signature`, cut
at a fixed limit (2 KiB was proposed), never for a sensitive command. Source:
the command-started event (Go monitor, Python listener, Node.js
`monitorCommands` if MT6's spike works, .NET the settings extension's
subscriber).

**Alternatives.** The option in `0.3.0`: deferred by the owner (Q3). Upstream
defaults: rejected (raw text on opt-in). Redacted text by default: rejected.

## MG-D5 — Failure: ERROR without description, numeric code, cancellation

> *Amended 2026-12-04 (owner answer Q12):* the failure is now the
> **operation's**: an error raised to the caller. A failed attempt that a
> retry recovers is not a failure of the span (MOT:280-285). Write errors
> (duplicate key) are raised by the API call in all four drivers, so the
> succeeded-reply parsing of r3 is no longer needed on the span path.
>
> *Corrected 2026-12-05 (r4.1; reviews of r4: observability B2, H1; spec
> B1):* "raised by the API call" held, but in Python and Node.js bulk errors
> are raised **outside** the r4 choke point (MG-D3 now adds the bulk patch
> points that own those spans). Go's `mongo.ErrorCodes` returns `[0]` for a
> client-side error (driver `mongo/errors.go:90-105,441-443`), which r4
> would have written as code `0`. The trade-off "a recovered attempt leaves
> no trace" is closed by the attempt events (owner Q16, MG-D2).
>
> *Corrected 2026-12-07 (r4.2; review round 2, M4):* "the first write
> error's code" was not stable: Go's `ClientBulkWriteException.ErrorCodes`
> iterates a map and puts the top-level error first
> (GOD/mongo/errors.go:806-820), and an unordered Node.js bulk appends errors
> in batch order, not request order. One order now applies everywhere.

**Choice.**

1. **What is a failure**: the API call raises / returns an error to the
   caller — a server command error, a write error or write-concern error
   raised by an insert/update/delete/bulk call (duplicate key on
   `insertOne`, `insertMany`, `bulkWrite`), a client-side error (network,
   server selection, timeout). Unacknowledged writes (`w: 0`) report
   nothing: recorded.
2. **Span**: status ERROR, **empty description**; `db.response.status_code`
   = the server code as a decimal string (`11000`) — for a bulk / write
   error, collection or client level: the write error with the **lowest
   request index**, then the first write-concern error, then the top-level
   cause;
   `error.type` = the same string; without a server code, `error.type` =
   the D15 default of the language (contract design D15 table: Go
   `semconv.ErrorType`/`%T`, Python `_db_status._qualified`, Node.js
   `name`/`constructor.name`, .NET `GetType().FullName`, D-NET17), else
   `_OTHER`. A value the application set is kept. SC45 asks the
   description to carry the exception message
   (SC45/general/recording-errors.md:57-58); the helper's A25 rule leaves
   it empty because server text quotes values.
3. **Record** (ADR-014): one ERROR record in the operation span's context,
   body = the message, `exception.type`, `exception.message`,
   `exception.stacktrace` where the language has one, `db.system.name`,
   `db.response.status_code`, `error.type`, through the helper's DB channel
   (Go `internal/exclog`, Python `_failure.emit_exception_record`, Node.js
   core `internal/db` `exceptionRecords`, .NET `DbExceptionLog`) under the
   package scope (MG-D9), so the demo Loki selectors on
   `db_system_name != ""` find it. The wrapper that ends the span writes
   the record, so it is written exactly once, sampled or not. A
   duplicate-key message quotes the key value: it moves to the log, as
   ADR-014 accepts. A record of an unsampled call carries ids of a trace
   the backend does not keep: Loki → Tempo does not resolve for it
   (recorded, MG5).
4. **Per language** (code extraction from the raised error):
   - **Go**: the first code **> 0** of `mongo.ErrorCodes(err)` (driver
     ≥ v2.5.0, GOD/mongo/errors.go:966; covers command, write and
     bulk-write errors); no `x/mongo/driver` import; **an empty slice or
     only zeros** (a client-side error returns `[0]`,
     GOD/mongo/errors.go:90-105,441-443) → D15 default, no
     `db.response.status_code`. Tested with a non-retried `closeConnection`
     failpoint and a context deadline.
     *Corrected 2026-12-11 (MT7, k8s01 run mt7a, finding M2):* the D15 default
     is taken of the **cause**, not of the driver's generic wrapper, as
     SC45/db/mongodb.md note [5] asks ("if the original exception is wrapped
     into a generic one, the original exception SHOULD be preferred"). The
     driver wraps every client-side failure in a code-less `mongo.CommandError`
     around its internal `driver.Error` (`mongo.wrapErrors`), so the run's Go
     timeout reported `go.mongodb.org/mongo-driver/v2/mongo.CommandError`,
     the same type as a server error. Rule (`failureCause`): a chain holding
     `context.DeadlineExceeded` (the driver's `transformNetworkError` wraps it
     when a read or write hits the caller's deadline) reports
     `context.deadlineExceededError`; otherwise the code-less
     `mongo.LabeledError` links that wrap another error are skipped down to
     the first other error (a closed connection:
     `go.mongodb.org/mongo-driver/v2/x/mongo/driver/topology.ConnectionError`);
     a chain of labeled errors only keeps the outer type. Still no
     `x/mongo/driver` import. The span's `exception` event and the record get
     the same type. Python and Node.js need no change: pymongo and the Node.js
     driver raise their specific client-side classes (`NetworkTimeout`,
     `AutoReconnect`, `ServerSelectionTimeoutError`; `MongoNetworkError`,
     `MongoNetworkTimeoutError`, `MongoOperationTimeoutError`) without a generic
     wrapper, and Node.js already unwraps `MongoBulkWriteError`. `BulkWriteException` and
     `ClientBulkWriteException` are read **before** `ErrorCodes`, by field:
     the lowest `Index` / map key of `WriteErrors`, then
     `WriteConcernError(s)`, then the client bulk's top-level `WriteError`. The error is a Go `error`, so
     `internal/exclog` records it as is (r3's synthesized write error, Q7,
     is no longer needed).
   - **Python**: `OperationFailure.code`; for `BulkWriteError` (whose own
     `code` is the generic 65) the first `details["writeErrors"][i]["code"]`
     (pymongo sorts them by index before raising, PYM/bulk_shared.py:132),
     then `details["writeConcernErrors"]`; `ClientBulkWriteException` (also
     65) the same through `write_errors` (sorted,
     PYM/_client_bulk_shared.py:78) and `write_concern_errors`, then `error`,
     which is an exception or a reply document: its `code`, else the D15 name
     of that inner exception; the stack trace is the raised
     exception's (r3's "no stack for driver-level failures" gap is gone).
   - **Node.js**: `MongoServerError.code`; for `MongoBulkWriteError` the
     `writeErrors` entry with the lowest `index`, then the write-concern
     error's code. The driver also wraps **any** error of a batch in a
     `MongoBulkWriteError` (NDRV/bulk/common.ts:608-614); the original is
     `errorResponse` (NDRV/error.ts:244). When that is an `Error`, the rules
     here, cancellation included, apply to it, so a network error in a bulk
     reads `MongoNetworkError`, not `MongoBulkWriteError`. For
     `MongoClientBulkWriteError` the lowest key of the `writeErrors` map,
     then `writeConcernErrors[0]`, then `cause`. Only a positive numeric code
     counts.
   - **.NET**: MG-D7.
   - Python and Node.js bulk calls: the bulk patch point (MG-D3) owns the
     span and sees the raised `BulkWriteError` / `MongoBulkWriteError`.
5. **Cancellation**: caller cancellation (Go `context.Canceled`, Node.js
   `AbortError` from the caller's `signal`, Python `asyncio.CancelledError`
   and, on the sync client, `KeyboardInterrupt` / `SystemExit`, which D15
   counts as cancellation; .NET `OperationCanceledException` that is not a
   driver timeout) → span Unset, no record, metric without `error.type`. A
   timeout (code 50 `MaxTimeMSExpired`, context deadline, CSOT) is a
   failure. The wrapper sees the raised exception itself, so no event-text
   discriminator is needed (r3's `errmsg` check for Python is gone).

**Justification.** semconv (SC45/db/mongodb.md:45-62); MOT:280-285
(operation `error.type` only when the operation fails); A25 (server text
quotes values); D15 cancellation rule; numeric codes are bounded.

**Trade-offs.** A failed attempt recovered by a retry shows only as an
attempt event (MG-D2, Q16), not as a status; `11000` is less readable than
`DuplicateKey`.

**When it would be wrong.** semconv moves `error.type` to the code name.

**Reversal action.** Switch the mapping to `codeName` in the four wrappers,
with a migration note.

**Alternatives.** Command-level failures (r3/r4 first draft): rejected by
Q12. Go `driver.Error.Code` from the experimental `x/mongo/driver`:
rejected, a stable API exists.

## MG-D6 — `db.client.operation.duration` recorded by the helper, with exemplars

**Choice.** Every language records the histogram once per **operation**,
equal to the operation span's duration (SC45/db/database-metrics.md:63),
on the helper's MeterProvider and a meter named with the package scope
(MG-D9), sampled or not, with the semconv buckets and MG6 attributes
(`OTEL_HELPER_DISABLED_METRICS` can drop it). Timing: the wrapper's own
clock around the call (Go, Python, Node.js); .NET the operation activity's
duration through the core's `DbOperationDuration` (MG-D7). Retries, server
selection and pool checkout are inside the value; a caller-driven `getMore`
batch is its own observation. Node.js upstream's
`db.client.connection.count` is not emitted (contrib unused, Q18 accepted
2026-12-04; Q5 no longer arises). Tests run with the `always_off` sampler and the traces
exporter `none`.

**Exemplars** (MG6; the default `trace_based` filter takes an exemplar only
from a sampled span in the context of the measurement):

- **Go**: record with the context returned by the wrapper's `tracer.Start`
  (holds the operation span).
- **Python**: record inside `with trace.use_span(op_span,
  end_on_exit=False):` (the helper's own span).
- **Node.js**: none — `@opentelemetry/sdk-metrics` exports no exemplar
  support (`nodejs/README.md:221,403`). Recorded gap.
- **.NET**: the A60 mechanism of `DbOperationDuration`
  (`dotnet/StaffOps.OtelHelper/Metrics/DbOperationDuration.cs:49-56`) on
  the operation activity: the point is recorded in an execution context
  where the operation activity is current.

Tests assert, with `always_on` and `trace_based`, that the exemplar's span
id is the operation span's id; with `always_off`, that none is attached.

> *Amended 2026-12-05 (r4.1; observability review L3, L4, L5):* an
> exemplar (and a record's Loki → Tempo link) resolves only when the trace
> survives the gateway's tail sampling — documented. A metric option drops
> `db.collection.name` and `db.namespace` from the metric only (Go
> `WithoutMetricTarget()`, Python `metric_target=False`, Node.js
> `metricTarget: false`, .NET `MetricTarget = false`; names fixed in the
> package tasks), tested in every language; spans keep them. .NET's SQL
> duration omits `db.operation.name` while the Mongo one carries it
> (`DbOperationDuration` gets a per-source attribute set, MG-D7): recorded.

**Justification.** Stable metric, recommended (SC45/db/database-metrics.md:61;
the migration guide calls it required, SC45/non-normative/db-migration.md:141-145);
no upstream emits it per operation with the right attributes; gateway span
metrics see only sampled spans.

**Trade-offs.** More series per (database, collection, operation, server,
code); Node.js metric points cannot jump to traces; retries are not
counted separately.

**When it would be wrong.** Collection- or database-per-tenant schemas
make `db.collection.name` or `db.namespace` unbounded: the metric option
above drops them (cardinality promotion trigger in tasks.md).

**Reversal action.** Stop recording or drop the attribute, CHANGELOG note;
for exemplars, record in the caller's context.

**Alternatives.** Span metrics only (sampling bias): rejected. One point per
command: rejected by Q12 (metric value = span duration).

## MG-D7 — .NET: `StaffOps.OtelHelper.Mongo` on the native operation span

> *Amended 2026-12-04 (owner ruling R1, ADR-018):* r3 parked .NET and
> sketched a processor over the native source.
>
> *Amended 2026-12-04 (owner answer Q12, later the same day):* r4 as first
> written made the helper's own command-level span from command events and
> rejected the native source (old Q13). With the operation span as the
> primary span, the native **operation** span is the right base — .NET has
> no other operation-level hook — so the decision is reversed. Old Q13 is
> answered by Q12. r4's first draft also said the native source sets no
> `db.operation.name`: wrong for the operation span, which sets it
> (CS/MongoTelemetry.cs:160-166); only the command span lacks it.

**Facts** (native `ActivitySource` `MongoDB.Driver`, ≥ 3.7, created when a
listener subscribes and `TracingOptions.Disabled` is false, the default;
CS = 3.14.1):

- per call an **operation span** (CLIENT, name `{op} …`, tags
  `db.system.name`, `db.operation.name`, `db.namespace`,
  `db.collection.name`, non-semconv `db.operation.summary`; no `server.*`;
  CS/MongoTelemetry.cs:139-178) and under it one **command span** per
  attempt (CLIENT, bare command name, non-semconv `db.command.name`,
  `db.query.summary`, `db.mongodb.*`, `server.address` = the selected
  node; :67-111);
- a `transaction` pseudo span with only `db.system.name` (:181-184);
- failures: a server-coded command failure goes on the command span
  (`exception.*` attributes, `db.response.status_code`) and the operation
  span gets only status Error; other failures put `exception.type`,
  `exception.message`, `exception.stacktrace` **as attributes** on the
  operation span (breaks ADR-014); **no `error.type`** anywhere;
  cancellation is recorded as an Error; command success sets Ok
  (:135,186-223);
- the scope is `MongoDB.Driver`, fixed at activity creation.

> *Amended 2026-12-05 (r4.1; owner answer Q17 of 2026-12-04; reviews of
> r4: observability H2–H5, L2; spec B2, H1, H2, M7):* Q17 decided: the
> native operation span keeps the scope `MongoDB.Driver`, **documented**,
> no mirror activity; the helper fixes its name, attributes and errors. r4
> missed: the native span name is `{op} {db}.{collection}`
> (`MongoTelemetry.cs:276-287`), not the MG-D2 name; driver-internal command
> spans (`killCursors`, `endSessions`) and a caller-driven `getMore` have
> **no** operation parent (`CommandEventHelper.cs:83-84,735-756`;
> `AsyncCursor.cs:237-238,437-441`), so "drop every command span" lost every
> `getMore`; command spans were classified by parentage only (a transaction
> parent broke it); an unsampled failure got no ADR-014 record (the core
> writes it only for recorded activities, `SanitizingProcessor.cs:130-137`);
> the metric could read tags before the processor filled them
> (`DbOperationDuration.cs:10-20`); the harvested status code was not reset
> per command. Rules below. The r4 text of items 1–9 is kept in substance;
> changed items say so.

> *Corrected 2026-12-07 (r4.2; review round 2: B1, M4, M5, M6; and two facts
> found while checking them):* r4.1 kept a `db.mongodb.cursor_id` that the
> operation span never has (only the command span gets it, from the reply:
> CS/MongoTelemetry.cs:130-133, omitted when 0, so a last `getMore` has
> none); cleared the `Recorded` flag of every command span and "restored" it
> on a promoted `getMore`, which would export a call the sampler had dropped;
> dropped the change-stream resume `aggregate`, which runs without an
> operation span (CS/Core/Operations/ChangeStreamCursor.cs:261-275); and gave
> `estimatedDocumentCount` → `count` as a name the driver gets wrong (it
> already says `count`). Also missed: `commitTransaction` /
> `abortTransaction` operation spans get **no** status or exception from the
> driver (CS/Core/Bindings/CoreSession.cs:520-545), and a sensitive command
> has no command span and a redacted reply.

> *Corrected 2026-12-07 (r4.3; confirmation review M-1, M-2, M-3):* r4.2 did
> the start work in the processor's `OnStart`, which the SDK skips for an
> activity that does not have `IsAllDataRequested` yet (OpenTelemetry .NET
> core-1.21.0 `TracerProviderSdk.cs:190,309`). For an unsampled call only the
> helper's duration listener sets that flag, so with the SDK's listener first
> `OnStart` never ran while `OnEnd` did. r4.2 also reset the operation's error
> state at each command, losing the write errors of an earlier batch (an
> unordered bulk continues: CS/Core/Operations/BulkMixedWriteOperation.cs:339-355,405-408),
> and did not say what starts the duration recorder for MongoDB.

> *Corrected 2026-12-07 (r4.4; review of r4.3: M1 blocking, M2, M3 high; read
> in CS):* r4.3 recognized a retry by the command span's
> `db.mongodb.txn_number`. The driver passes that number only **inside a
> transaction** and sets the tag **after** the activity has started
> (CS/Core/WireProtocol/CommandUsingCommandMessageWireProtocol.cs:295,352-356,400;
> CS/MongoTelemetry.cs:94,109-111); a retryable write's number is in the
> command document. It kept all write errors in one bucket, so a retried later
> batch erased an earlier batch's 11000. And it always put write errors first,
> although the error the caller gets may be another one: a later batch's
> exception that is not a bulk exception leaves the bulk at once
> (CS/Core/Operations/BulkMixedWriteOperation.cs:262,280).
> Found while checking: after a failed retry the driver does not always throw
> the last attempt's error. Reads throw the **first**
> (CS/Core/Operations/RetryableReadOperationExecutor.cs:58,63); writes keep the
> earlier one when the retry wrote nothing
> (CS/Core/Operations/RetryableWriteOperationExecutor.cs:273-274). And a
> collection bulk keeps only the **last** write-concern error
> (CS/Core/Operations/BulkWriteBatchResultCombiner.cs:108).

**Choice.** `StaffOps.OtelHelper.Mongo` = `AddSource("MongoDB.Driver")` on the
provider builder +
processor rules (the core's sanitizing pipeline; `DbSpanRules.IsDbSource`
gains the source, `dotnet/StaffOps.OtelHelper/Tracing/DbSpanRules.cs:65-66`)
+ a `MongoClientSettings` extension (name fixed in MT9b).

0. **Classification by tags, not parentage** (r4.1): a `MongoDB.Driver`
   activity with `db.command.name` is a **command span**; with
   `db.operation.name` an **operation span**; named `transaction` with only
   `db.system.name` the **transaction pseudo span**. `DbOperationDuration`
   uses the same rule. The class is fixed at the start: those tags
   are creation tags (CS/MongoTelemetry.cs:79-94,161-178), and a command is
   an **orphan** when `Activity.Parent` is not a `MongoDB.Driver` operation
   span.
   - **Start step** (r4.3; order fixed in r4.4): classify, create the state, take
     the subscriber's values; then, for a command under an operation, in this
     order: (1) decide whether it is a **retry** of the previous command or the
     next one (item 1), (2) for a retry after a failed command, add the attempt
     event **from the old command's error**, (3) open the new command's error
     entry. It
     is one idempotent function, run by whichever comes first, the
     processor's `OnStart` or the duration listener's `ActivityStarted`
     (`DbOperationDuration.OnStarted`), and its result is stored on the
     activity as a custom property; the second caller finds it and does
     nothing.
   - **Stop step**: the harvest and the final values are likewise computed
     once, by whichever of the processor's `OnEnd` and the listener's
     `ActivityStopped` comes first, so the metric and the record read the
     same state.
   - **Subscriber's values**: one per-thread slot (command name, database,
     cursor id, collection, request counts and, r4.4, `txnNumber` and whether the
     command is in a transaction, i.e. has `autocommit`, all read from
     `CommandStartedEvent.Command`), cleared at **every**
     `CommandStartedEvent` before it is filled, used only when the command
     name and database match the starting activity, and cleared on use.
1. **Command spans not exported, except promoted orphans** (changed, r4.2):
   a command span under an operation, and an orphan that is not promoted, has
   `ActivityTraceFlags.Recorded` cleared at start (OpenTelemetry .NET 1.21's
   export processors skip non-recorded activities in `OnEnd` — checked by the
   spec review). It is a leaf, so nothing is orphaned. A promoted orphan's
   flag is not touched by these rules: the sampler's decision stands (the
   duration listener still clears it on an activity it forces, which the
   sampler had not recorded).
   - **Under an operation span**: at its end the processor harvests into the
     operation's per-operation state — the attempt's node (→
     `network.peer.*`), `db.response.status_code`, the exception type /
     message / stack for the record, and the **cursor id** (the command
     span's `db.mongodb.cursor_id`, from the reply), which is set on the
     operation span.
   - **Errors are kept per command** (r4.4). The state is a list with one entry
     per command: name, `txnNumber`, in a transaction or not, its command error
     (code, exception type / message / stack, error labels), its write errors and
     its write-concern error. A **retry** replaces only the entry of the command
     it retries; the entries of other batches are never touched.
   - **What is a retry.** For the write commands `insert`, `update`, `delete` and
     `bulkWrite`: the same command name as the previous write command, **both**
     `txnNumber`s present and equal, outside a transaction, and that command ended
     with an error: `ok: 0`, no reply at all (a network error), or `ok: 1` with a
     write-concern error. Everything else is the next batch. Two absent numbers are
     never equal, so they never clear write errors. For every other operation, a
     command that follows a failed one is its retry (MG-D2); commit and abort are
     recognized the same way, also in a transaction.
     Consequences, recorded: a write command without a number that the driver
     repeats after an overload error, and any repeat inside a transaction, count as
     the next batch and give no attempt event.
   - **The error of a retried command is the one the driver throws** (r4.4). For a
     read (`find`, `aggregate` without `$out` / `$merge`, `count`, `distinct`,
     `list*`, a read `runCommand`): the **first** failed attempt's. For a write: the
     last attempt's, except that an attempt whose error has the label
     `NoWritesPerformed` does not replace the earlier one. So an entry keeps the
     replaced attempt's errors until the retry's outcome is known, and gets them
     back in that case. Attempt events do not depend on this.
   - **Which error describes a failed operation** (r4.4; bulk rows corrected in r4.5,
     C1). Decided by what the
     driver recorded on the **operation span** (CS/MongoTelemetry.cs:186-223), which
     reflects the exception the caller gets:

     | On the operation span | Exception raised | Code, type and message |
     |---|---|---|
     | `exception.type` = `…Operations.MongoBulkWriteOperationException`, `MongoWriteConcernException` or `MongoDuplicateKeyException` | it carries the kept write errors | over all entries: write error (first entry that has one, lowest index), then write-concern error; with neither, **no** code. Type and message from the span's tags. A command error is never used |
     | `exception.type` = `ClientBulkWriteException` | it carries the kept errors and maybe a top-level cause | the same order, then the command error of the **last command's entry only**, ignoring a trailing `killCursors`; if that entry has none, **no** code. Type and message from the span's tags, except when the command error is chosen (the top-level cause; the exception's own message only says "See InnerException"): then they come from that command's entry |
     | status Error, no `exception.*` tags | a server command error or a server timeout, which the driver leaves to the command span | the error of the **last command's entry** (by the rule above); earlier batches' write errors are ignored |
     | any other `exception.type` (network, pool, client timeout, …) | that exception | `error.type` = that type, message from the tags, **no** `db.response.status_code`: a code of an earlier batch or attempt describes another error |

     The write-concern error is the last entry's that has one for a collection
     bulk, because the driver keeps only that one, and the first for a client bulk,
     which keeps all (the collection case can differ from the other languages:
     recorded). A successful operation ignores every entry. `commitTransaction`
     keeps its own rule (item 2): the driver records nothing on its span.
   - A failed command followed by its retry adds an **attempt event** to the
     operation span (MG-D2, owner Q16).
   - **A client without the settings extension** has no subscriber, so no
     `txnNumber`, no reply and no error labels. It loses: attempt events between
     the write commands of a bulk or a single insert, update or delete (a retry
     looks like the next batch); every write-error and write-concern code
     (`error.type` is then the exception type); and the `NoWritesPerformed` rule (the
     last attempt's error is used). It cannot lose a write error to a wrong
     retry decision, because it has none, and it does not report the code of a
     recovered attempt: the table takes no command error for a collection bulk and
     only the last command's for a client bulk (r4.5, C1). Reads keep their attempt
     events.
   - **Orphan `getMore`** (caller-driven, spec B2) **and orphan `aggregate`**
     (a change-stream resume; no other sender was found in CS): promoted — the same activity is
     rewritten as an operation span: name `{op} {collection}`,
     `db.operation.name` = the command name, `db.command.name`,
     `db.query.summary` and `db.mongodb.*` removed except
     `db.mongodb.cursor_id`, configured `server.address`, the selected node
     moved to `network.peer.*`. The `getMore` command's collection is not its
     first element: it comes from the request's `collection` field. Cursor id
     of a `getMore` = the id **in the request**. Both are read by the
     extension's subscriber: the driver publishes `CommandStartedEvent`
     synchronously just before it starts the command activity
     (CS/Core/Connections/CommandEventHelper.cs:308-330), so the subscriber
     leaves them for the start step that follows on the same thread (item 0). A client
     without the extension has neither (recorded: name `getMore
     {namespace}`). No link to the cursor-creating span (links are fixed at
     creation: recorded, MG-D2).
     **Recorded gaps**: the span starts at the command, not before checkout,
     so a checkout failure gives no span; each overload retry is its own
     span.
   - **`killCursors`, `endSessions` and any other orphan command**: dropped,
     nothing harvested.
   - **Tempo / connector**: one CLIENT span with `db.*` per call → one
     database edge per call.
2. **Operation span fixed**: display name set to the MG-D2 name
   (`{op} {collection}` and its fallbacks) instead of the driver's
   `{op} {db}.{collection}` (MongoTelemetry.cs:276-287; observability H2);
   `db.operation.name` mapped from the driver's native name to the command
   name (r4.2, read from the `OperationName` values in CS/Core/Operations):
   `countDocuments` → `aggregate`, `changeStream` → `aggregate`,
   `createCollection` and `createView` → `create`, `dropCollection` → `drop`,
   `runCommand` → the name of the first command (from the started event, else
   the command span; with no command sent it stays `runCommand`, recorded);
   the others already are command names, and a test lists them so that a new
   native name fails CI; `db.operation.batch.size`
   per MG-D2; `server.address` / `server.port` = the configured address;
   `db.operation.summary` and `db.mongodb.*` removed, the harvested
   `db.mongodb.cursor_id` set on cursor-creating spans; status Ok → Unset; on
   failure ERROR without description, `db.response.status_code` = the code the
   table of item 1 selects (none where the table says so), `error.type` = that
   code, else the `exception.type` tag (= `GetType().FullName`, D-NET17),
   else `_OTHER`; `exception.message` / `exception.stacktrace` tags
   removed; cancellation (`System.OperationCanceledException` /
   `System.Threading.Tasks.TaskCanceledException` not from a driver
   timeout) → Unset, no `error.type`, no record. CSOT's exception type:
   unmeasured (MT9b test). **Commit and abort** (r4.2): the driver sets no
   status on them, so a `commitTransaction` span is a failure when its state
   ends with a write-concern error or a command error; a retry clears the
   first attempt's, so a recovered commit is Unset. For a **write-concern
   error** no exception is visible to the helper (the reply is `ok: 1`, so
   the command span succeeds), and the record is built from the reply: body
   and `exception.message` = `writeConcernError.errmsg`, the message the
   driver gives its exception
   (CS/Core/WireProtocol/CommandUsingCommandMessageWireProtocol.cs:538-541);
   `exception.type` = `MongoDB.Driver.MongoWriteConcernException`, the type it
   throws for such a reply; `db.response.status_code` and `error.type` =
   `writeConcernError.code`; no stack trace (recorded gap). An
   `abortTransaction` span is Unset (MG-D2); a commit that fails before
   sending a command stays Unset without a record (recorded gap).
   **Sensitive commands**: no command span and a redacted reply, so a failure
   has no server code: `error.type` is the failed event's exception type
   (recorded gap).
3. **Transaction pseudo span**: kept (it parents operation spans), its
   `db.system.name` removed so neither backend builds a database edge from
   it. It stays a CLIENT span with no peer: the connector counts it as an
   expired / unpaired edge (observability L2) — MT7 and MT11 state the
   expected rise in the connector's expired-edge count (metric name read
   from the running connector in MT7) rather than treat it as a
   regression.
4. **Configured address**: as r4 — the extension records each client's
   configured address (`Servers`, `Scheme`, SRV host); the operation ↔
   client link is closed by the MT9b spike ((a) the event subscriber tags
   the current operation activity, or (b) an endpoint registry); a call with
   no command uses the only registered address, else omits `server.address`
   with one diagnostics line; a client not configured through the extension
   gets no `server.address`, warned once (these are MG2's listed
   exceptions); spike failure → Q2 fallback (selected node, gap, MT12).
5. **Write errors**: as r4 — the code from the command-succeeded reply's
   `writeErrors` / `writeConcernError`, read by the extension's subscriber
   and attached to the operation state (mechanism of item 4; MT9b). r4.2: a
   client bulk reports its write errors as `ok: 0` entries of the reply
   cursor (`firstBatch`, then `nextBatch` of its `getMore`s). The subscriber
   takes the lowest index in the first reply that has write errors. It cannot
   map a batch index to the original request, so an unordered bulk with
   **different** codes in different batches may report another code than the
   other languages (recorded). These errors live in the entry of the command
   whose reply carried them (item 1). Without the extension there is no subscriber, hence no
   write-error code and no failed status on a commit whose only error is a
   write-concern error (recorded).
6. **Record, sampled or not** (changed, observability H4): the Mongo path
   writes the ADR-014 record from the harvested per-operation state for
   every failed operation, including forced activities with trace flags
   `00` that the core's sanitizing processor skips today
   (`SanitizingProcessor.cs:130-137`, `DbExceptionLog.cs:42-50`), exactly
   once. `DbExceptionLog` gains a category per package and a path from
   harvested strings (Q14). **Recorded gap** (r4.3): an unsampled call is seen
   only while the duration recorder is leased (item 7), so with metrics off,
   or `db.client.operation.duration` disabled, its failure has no record.
7. **Duration metric** (changed, observability H5): `DbOperationDuration`
   records operation spans and promoted orphan spans only, on meter
   `StaffOps.OtelHelper.Mongo` (today a constant `StaffOps.OtelHelper.Sql`,
   `DbOperationDuration.cs:67`), with the per-source attribute set
   (`db.operation.name` included for Mongo); its attributes come from the
   **same per-operation state** the processor fills, not from the
   activity's tags, so the listener / processor order does not matter
   (tested in both orders); the A60 exemplar context is kept
   (`DbOperationDuration.cs:49-56`). **Lease** (r4.3): today the recorder is
   leased only for the `DbMetricViews.Drivers` names found in
   `AdditionalMeters` (`MetricsSetup.cs:361-363`), where meter and source have
   the same name. The MongoDB package adds its meter
   `StaffOps.OtelHelper.Mongo` to `AdditionalMeters`, as the SQL package does
   with its meters, and the core maps that meter to the source
   `MongoDB.Driver` for the lease and the listener's `ShouldListenTo`, under
   the same conditions (metrics exported, instrument not disabled). The
   mapping is **separate from `DbMetricViews.Drivers`**, which also defines
   the protected drivers of scope-filter SF-D6.d: the MongoDB source is
   subscribed on the builder, so a disabled-tracers pattern cannot remove it
   and it needs that spec's warning, not its protection.
8. **Query text**: none (MG-D4; the driver's `QueryTextMaxLength` stays 0).
9. **Scope (owner Q17, 2026-12-04)**: the operation span's scope is
   `MongoDB.Driver`, documented in the README (R9); the metric and the
   record use `StaffOps.OtelHelper.Mongo`. No mirror activity (it would
   also break the A60 exemplar path, observability review).

**Justification.** The native operation span is the only operation-level
base in .NET without wrapping `IMongoCollection<T>` and friends; it starts
before server selection and spans the retries, as SC45 and MOT ask. The
processor already rewrites DB spans (C14a); `IsDbSource`, `DbExceptionLog`
and `DbOperationDuration` are reused (R1 allows the core changes).

**Tests of the error rules** (r4.4; MT9a with synthetic activities and events,
MT9b against the replica set): a retried `insert` batch (failpoint on the first
attempt): one attempt event, no error; two same-name batches without numbers, the
first with a write error: 11000 kept, no event; batch 1 with a duplicate key, batch
2 retried and recovered, unordered: ERROR 11000; `[insert duplicate, update]`
unordered inside a transaction, and outside one with a failpoint on the update:
code, type and message describe **the same error**, the one the caller catches; a
read whose two attempts fail with different codes: the first code; a write whose
retry fails with `NoWritesPerformed`: the first attempt's error; a network error in
batch 2 after a write error in batch 1: the network type and no code.
Added in r4.5 (C1): **MT9a**, no subscriber values, a first `insert` that fails with a
retryable code, a second that succeeds at command level, and the bulk exception on
the operation span: `error.type` is the exception type and there is no
`db.response.status_code`. **MT9b**, the same against the replica set with a client
that does not use the extension.

**Trade-offs.** Two mechanisms are still open (operation ↔ client link,
write-error code): MT9b spikes. The error rules copy the driver's choice of which
exception to throw; the tests compare with the exception the test catches, so a
driver change fails CI. The span scope differs from the other three
languages (owner Q17, documented). Promoted spans have no link and start at
the command. Cursor id of a `getMore`, batch size and write-error code need
the package's settings extension.

**When it would be wrong.** The driver's operation span gains `error.type`,
the configured `server.address` and ADR-014-compatible errors (then the
processor shrinks), or an option to omit command spans (then use it).

**Reversal action.** Back to the helper's own command-level spans from
command events with the native source off (r4 first draft), or keep the
command spans exported as children; record the span-count change in the
CHANGELOG.

**Alternatives.** Helper-owned spans from command events (r4 first draft):
rejected by Q12. A mirror activity on `StaffOps.OtelHelper.Mongo`:
rejected by Q17. Decorators over `IMongoClient` / `IMongoDatabase` /
`IMongoCollection<T>`: possible but each has dozens of overloads; rejected
while the native span exists. Community
`MongoDB.Driver.Core.Extensions.DiagnosticSources`: rejected (not an
OpenTelemetry package, `AGENTS.md` principle 1).


> **Corrected 2026-12-11 (MT9a).** Implementation notes, read in MongoDB.Driver 3.7.0 and
> 3.14.1 (`MongoTelemetry.cs` is identical in both) and OpenTelemetry .NET core-1.21.0:
>
> 1. **Names fixed in MT9b**: `services.AddOtelHelperMongo()` (`AddSource("MongoDB.Driver")` on the
>    builder, meter `StaffOps.OtelHelper.Mongo` added to `AdditionalMeters`) and
>    `MongoClientSettings.WithOtelHelper(o => o.MetricTarget = …)`, which fails fast on frozen
>    settings (R8).
> 2. **Reply errors arrive after the command span stopped.** `CommandSucceededEvent` is published
>    after `CompleteCommandActivityWithSuccess` disposed the command activity
>    (`Core/Connections/CommandEventHelper.cs` 385-397), so item 5's "attached to the operation
>    state" cannot ride on the activity. The started values go through the per-thread slot of
>    item 0; the command's entry is then tracked under the driver's process-wide request id
>    (`RequestMessage.GetNextRequestId`), and the succeeded / failed events (write errors,
>    write-concern error, error labels) are matched by that id. An operation's open ids are
>    dropped when it stops; at most 10 000 are tracked.
> 3. **Sensitive commands**: the driver starts no command activity for a redacted command
>    (`TrackCommandState`: `!shouldRedactCommand && !skipLogging`, 739). It still publishes the
>    events, also for the authentication commands of a connection handshake, which run on the
>    flow of whatever operation checked the connection out (`BinaryConnection` passes
>    `IsInitializing` as `skipLogging`, which only skips logging). So only `createUser` and
>    `updateUser` add an entry to the operation span current at their started event, carrying the
>    failed event's exception type; handshake commands (`saslStart`, `hello` with
>    `speculativeAuthenticate`, …) are ignored.
> 4. **Client bulk reply cursor**: the `ok: 0` entries of a reply cursor are read for `bulkWrite`
>    and `getMore` replies but used only when the operation is a client bulk (native name
>    `bulkWrite` on `admin` without a collection), because a `getMore` of any other cursor returns
>    documents that could look like those entries.
> 5. **A cleanup command under an operation** (a client bulk's trailing `killCursors`) is cleared
>    like an orphan and gets no entry; so "ignoring a trailing `killCursors`" holds by
>    construction.
> 6. **The record is written by the sanitizing processor only**, from `OnEnd` (which the SDK calls
>    for an activity the duration listener forced, `TracerProviderSdk.cs` 214-216). The processor
>    is in the pipeline whenever the tracer provider is built, also with the traces exporter
>    `none`; the duration listener writes no record.
> 7. **The attempt event needs a command error**: a previous command that ended only with a
>    write-concern error counts for the retry decision (it may be followed by its retry) but adds
>    no event, as MG-D2 says.
>
> MT9b spikes, answered from the driver source (no code run):
> (a) **operation ↔ client link**: possible without an endpoint registry — the subscriber belongs
> to one client and the started event precedes the command activity on the same thread
> (`CommandEventHelper.cs` 308-317 then 756); the start step of a command under an operation copies
> the client's configured address to the operation's state. A call that sends no command uses the
> only registered client, else none (one diagnostics line). No MT12 for .NET unless CI disproves it.
> (b) **write-error code from the succeeded reply**: yes, `CommandSucceededEvent.Reply`
> (`writeErrors`, `writeConcernError`, a client bulk's cursor entries), through note 2.
> (c) **SRV host after `FromConnectionString`**: kept — `FromUrl` resolves the URL with
> `resolveHosts = DirectConnection`, false for SRV, so `Servers` holds the SRV name and `Scheme` is
> `MongoDBPlusSrv` (`MongoClientSettings.cs` 929-931, 982-983; `Core/Configuration/ConnectionString.cs`
> 661-671); it still looks up TXT records.
> (d) **CSOT exception type**: CSOT is not public in 3.14.1 (`MongoClientSettings.cs` 760: a
> comment says it becomes public at CSOT GA); the driver's own deadlines throw `System.TimeoutException`
> (`OperationContext.cs` 161-187; `BinaryConnection.cs` 280-284 turns a cancellation of a timed-out
> context into `TimeoutException`), and a caller's token gives `OperationCanceledException` /
> `TaskCanceledException`, so the cancellation rule is decided by the exception type alone. MT9b
> tests the server's `maxTimeMS` code 50 instead of CSOT.


> **Corrected 2026-12-11 (MT9a, review of 98afb16).** Addendum to the note above:
>
> 1. **The write-retry error depends on the driver version (review H1).** The rule of item 1 ("a
>    write throws the last attempt's error unless it is labelled `NoWritesPerformed`") is
>    MongoDB.Driver 3.8.0 and later: 3.8.0 adds `RetryabilityHelper.NoWritesPerformedErrorLabel`
>    (`Core/Operations/RetryabilityHelper.cs` 36 at v3.8.0; absent at v3.7.0 and v3.7.1) and keeps the
>    last error (`Core/Operations/RetryableWriteOperationExecutor.cs` 73-82 at v3.8.0). 3.7.x throws
>    the **first** attempt's error (`throw originalException ?? ex`, same file 53-58 at v3.7.0), as
>    for reads. The package reads the loaded driver's version once and carries the rule on each
>    client; a command without a subscriber follows the version read by `AddOtelHelperMongo()`. CI
>    resolves the range floor 3.7.0; a leg on the newest 3.x is part of MT9d.
> 2. **The rules are the package's (review M3; owner ruling 2026-12-11).** `AddOtelHelperMongo()`
>    registers a marker; without it the sanitizing processor, the record path and the duration lease
>    leave `MongoDB.Driver` alone, so an application that adds the source itself keeps the driver's
>    spans unchanged (command spans exported, `exception.*` attributes on spans, no warning). MT9f
>    documents it.
> 3. **Listener (review M2):** the duration recorder subscribes `MongoDB.Driver` only while a lease
>    names it, so a SQL-only lease leaves the driver's `HasListeners()` false.
> 4. **Fail closed (review M1):** a start step that throws clears `Recorded` on a command span, and
>    the fail-closed strip also removes the driver's `exception.message`, `exception.stacktrace` and
>    `db.mongodb.lsid`.
> 5. **`db.operation.batch.size` on failed and cancelled bulks (review M5; owner ruling 2026-12-11,
>    which changes the Q20 detail "set only when the operation succeeds"):** the
>    count of requests sent is set whatever the outcome, as Go sets it. An `insert` operation still
>    never carries it: .NET cannot tell `InsertMany` from a `BulkWrite` of inserts (both are the native
>    `insert`), the recorded gap of `skip:dotnet-mongo-no-insert-batch-size`. For an ordered bulk that
>    stops at its first error the count is the requests sent, which can be lower than the requests
>    submitted.
> 6. **Smaller fixes:** the open-request count is an `Interlocked` counter (review M4); a request
>    over the limit and an exception swallowed by the subscriber are each reported once through the
>    diagnostics sink, type only (L1); the span-name fallback brackets an IPv6 address before its port,
>    `[::1]:27018` (L4); the client registry is keyed by address and options, and a call without a
>    command whose one address has clients with different options uses the default options with
>    one diagnostics line (L5).


> **Corrected 2026-12-11 (MT9a, CI on 98afb16).** A retried `commitTransaction` (and
> `abortTransaction`) is **two operation spans** on MongoDB.Driver before 3.8.0: `CommitTransaction`
> runs a first attempt, catches an exception labelled `RetryableWriteError`
> (`ShouldRetryEndTransactionException`, `Core/Bindings/CoreSession.cs` 653-661 at v3.7.0) and runs a
> second attempt (326-337; abort 165-183), and each attempt goes through
> `ExecuteEndTransactionOnPrimary`, which starts its own operation activity (582-585). The inner
> retryable-write executor does not retry there, because retries are off inside a transaction
> (`RetryableWriteOperationExecutor.cs` 176-189). From 3.8.0 the commit is one operation with the
> retry inside it (`CoreSession.cs` 275-290 at v3.14.1; `secondAttempt` is gone from v3.8.0 on). The
> rules keep one span per call on 3.7.x: a first end attempt whose last command ends with an error
> labelled `RetryableWriteError` (read from the failed event or the reply's `errorLabels`; a network
> error counts, which the driver labels itself) is **superseded**. It is not exported (`Recorded`
> cleared in the sanitizing processor's `OnEnd`, ahead of the export processors), it gets no point and
> no record, and a command error becomes the attempt event of the next commit or abort span under the
> same `transaction` span. A write-concern error gives no event, as within one operation (MG-D2).
> Without the extension's subscriber the labels are unknown, so the two spans stay, the first one
> failed (recorded gap). The duration point then covers only the second attempt. The retry runs
> with `w: majority` and `wtimeout: 10000` (`CoreSession.cs` 632-645 at v3.7.0). In CI the retried
> commit took 10.0 s. That is consistent with the server holding the majority wait to the end of the
> `wtimeout` (not confirmed). The test does not shorten it: a shorter `wtimeout` would turn that wait
> into a write-concern error.


> **Corrected 2026-12-11 (MT9b, owner ruling): floor 3.9.0 (Snappier GHSA-pggp-6c3x-2xmx, SharpCompress
> GHSA-6c8g-7p36-r338); the pre-3.8 paths are removed.** `StaffOps.OtelHelper.Mongo` references
> `MongoDB.Driver` `[3.9.0,4.0.0)`. Versions 3.7.0, 3.7.1 and 3.8.0 depend on Snappier 1.0.0 and
> SharpCompress 0.30.1, and 3.8.1 still on SharpCompress 0.30.1; 3.9.0 is the first with Snappier 1.3.1
> and SharpCompress 0.48.1 (nuspecs on nuget.org). The two notes above that handle drivers before 3.8.0
> stay as history, but their code is gone: the first-error mode of a failed write retry (review H1) and
> the merge of a commit or abort retried as a second operation (CI on 98afb16). From 3.8.0 the driver
> throws the last attempt's error unless it is labelled `NoWritesPerformed`, and an end of transaction
> retries inside one operation: `CommitTransaction` calls `ExecuteEndTransactionOnPrimary` once
> (`Core/Bindings/CoreSession.cs` 275-290 at v3.9.0), which runs `RetryableWriteOperationExecutor` under
> one operation activity (531-541). So item 1's rules hold as written. The package no longer reads the
> driver version: NuGet enforces the range, and the spans are rewritten by tag names, so no runtime
> version gate is needed (unlike the Python and Node.js patches).


> **Corrected 2026-12-11 (MT9c, the .NET parity runner).**
>
> 1. **A sensitive command's record had a message.** With no message harvested for a sensitive entry
>    (`createUser`, `updateUser`; note 3 above), `DbExceptionLog` fell back to the exception type for the
>    body and left `exception.message` null, against MG3 / MG5 ("body and `exception.message` empty") and
>    case `mongo.sensitive_command_blank`. The failure of a sensitive entry now carries an empty message
>    (`MongoSpanRules.FailureOutcome`), so the body and `exception.message` are `""`, the type and codes stay,
>    and there is still no stack.
> 2. **The runner's client-side deadline is the socket timeout.** The operation timeout (CSOT) is internal in
>    MongoDB.Driver 3.x (`MongoClientSettings.Timeout`, note (d) above), so `client_timeout_ms` sets
>    `MongoClientSettings.SocketTimeout`, as the Node.js runner uses `socketTimeoutMS`: the read times out
>    client-side and the driver throws `MongoConnectionException` (a `TimeoutException` inside,
>    `Core/Connections/BinaryConnection.cs` `WrapExceptionIfRequired` at v3.14.1), never a cancellation.
> 3. **The empty first batch of `change_stream_resume`.** `ChangeStreamOptions.BatchSize` rejects 0
>    (`Ensure.IsNullOrGreaterThanZero`), while `AggregateOperation.BatchSize` accepts it and
>    `ChangeStreamHelper` / `ChangeStreamOperation` copy the value unchecked to the first and the resumed
>    aggregate (v3.7.0 and v3.14.1). The runner sets the options' private `_batchSize` to 0 (a runner seam,
>    not a package behavior), so both aggregates return an empty first batch as in the other runners.
> 4. **Statuses.** The 29 `xfail:MT9c` cases and `mongo.client_bulk_error_batch_size` (its
>    `skip:dotnet-mongo-no-failed-bulk-size` superseded by the owner ruling of 2026-12-11, note 5 of the
>    MT9a addendum) are `pass` for .NET; the remaining .NET statuses of the kind are the recorded
>    differences `skip:dotnet-mongo-native-span-scope`, `skip:dotnet-mongo-no-getmore-link` (two cases),
>    `skip:dotnet-mongo-no-insert-batch-size` and `skip:dotnet-mongo-no-sensitive-code`.

> *Corrected 2026-12-11 (MT9e, k8s01 run mt7a, owner ruling):* (1) **Transaction pseudo span.** Item 3's "it stays a CLIENT span with no peer: the connector counts it as an expired / unpaired edge" was wrong: the gateway's `servicegraph` connector turned each .NET `transaction` span into a `virtual_node` edge to `unknown` (`traces_service_graph_request_total{connection_type="virtual_node",server="unknown"}` = 2 per variant; CLIENT, status Ok). The helper now makes it **INTERNAL** and maps its Ok status to **Unset**, and still removes `db.system.name`; it keeps parenting the operations inside the transaction and adds no node and no edge. `Activity.Kind` has no public setter at any step (`{ get; private set; }`, assigned once in `Activity.Create`, dotnet/runtime release/10.0 `Activity.cs` 170 and 1182; `ActivityCreationOptions<T>.Kind` is get-only), so the helper uses the non-public setter, as the OpenTelemetry .NET instrumentations do (`ActivityInstrumentationHelper.SetKindProperty`). Fallback when the runtime has no such setter: the span is not exported (`Recorded` cleared when it ends, after its children were sampled) and one diagnostics warning says so. MT7's `per_call` cell fails a .NET pseudo span that is not INTERNAL and Unset. (2) **Sensitive commands** (item 2): the failed span now carries `network.peer.address` / `network.peer.port` from the started event's connection endpoint (`CommandStartedEvent.ConnectionId.ServerId.EndPoint`), so MT7 no longer exempts it. (3) **Exception type** (item 2): `exception.type` is no longer kept as a span attribute; a failed operation or promoted span carries one `exception` event with only `exception.type`, as in Go, Python and Node.js (MG5, ADR-014 item 1). No event when the type is unknown.

## MG-D8 — Parity and validation

> *Amended 2026-12-04 (R1, H4):* .NET runs the cases (no accepted skip);
> the k8s01 assertion "a database node per `db.namespace`" was wrong —
> Tempo names the node from `server.address` first (TEMPO:345-395).
>
> *Amended 2026-12-04 (owner answer Q12):* the cases assert one operation
> span per API call: new retry and `getMore` cases, the write-error case
> now expects a raised error, and the operation-name mapping is a shared
> fixture list.

> *Corrected 2026-12-05 (r4.1; reviews of r4: observability B1, H6, M2,
> M6, L2; spec H5, M1, M8, LOW):* k8s01's service graph is the gateway
> Collector's `servicegraph` connector, not Tempo's metrics-generator (Tempo
> runs none there, `testing/k8s/README.md:35-39`,
> `docs/site/platform/collector.md:45-46`); its database node is
> `db.namespace` (SGC:57,122-123,274-277,295-298), so r4's MT7 assertion
> "node = configured `server.address`" would fail. `failCommand` needs
> `--setParameter enableTestCommands=1`, and retryable writes, transactions
> and change streams need a replica set; GitHub Actions `services:` cannot
> override the container command, so r4's "MongoDB service" could run
> neither. The dashboards hard-code `db_system_name="postgresql"`
> (`00-start.json`, `04-db-errors.json`, `05-exemplars.json`), so r4's
> "picked up without change" was false. The `skip:mongo-extra-needs-sdk-1.44`
> status is dropped (no contrib, no SDK floor).

> *Corrected 2026-12-07 (r4.2; review round 2: B1, H1, M1, M3, M6, LOW):*
> `retry_one_span` left the error code open: a state-change code (91, 189,
> 10107, 11600, 11602, 13435, 13436) also marks the server unknown, which
> changes the timing; the deadline sub-case could fire before a command, where
> Python has no `db.namespace`; cases for client bulk, request types and
> change-stream resume were missing; and nothing showed that each language can
> pass each case (table below).

> *Corrected 2026-12-10 (task MT3, implementing the fixture):* what this section
> left open, as built (format in `parity/README.md`, "mongo_command"):
> (a) the URI variable is **`PARITY_MONGO_URI`**, one host on the default port
> (the cases assert that `server.port` is absent); (b) the server has a single
> `failCommand` failpoint, so the four runners run the kind **one case at a time**
> and the driver adds a per-case `appName` to the failpoint; (c) a per-language
> expectation of the table below is a **twin case** with an accepted-difference
> skip on the recorded list of the language it does not apply to (seven statuses,
> `parity/README.md`), the "same case, other expectation" form being impossible in
> one fixture case; the Node.js exemplar row is
> `mongo.operation_duration_exemplar`, `skip:no-upstream-node-exemplars`;
> (d) `bulk_one_span`, `client_bulk`, `client_error_type` and `bulk_names_and_size`
> are split into one case per sub-case; the table of MG-D2 is case
> `mongo.operation_names`; (e) the configured `server.address` is asserted through
> a snapshot field (`server_address: configured`), because the runners expand
> placeholders in `env` and `code` only, not in `expect`; (f) the non-retried
> `closeConnection` case sets `retryReads` off (a network error is retryable in
> every driver); (g) until MT4, MT5, MT6 and MT9c each driver answers the kind with
> a setup error naming its task, so the statuses are strict xfails (the
> `scope_filter` mechanism of 2026-12-10); (h) the Go core runner validates and
> skips the kind. Moving the core loader, validator and matcher into an internal
> non-test package (Q4) is left to **MT4**, which adds the only consumer: done
> without a compiler (the owner's no-toolchain rule of 2026-12-10), the move of
> `go/parity_match_test.go` could not be checked (deferral accepted by the
> coordinator, MT3 review, 2026-12-10). MT4: the moved package needs its own tests
> or `-coverpkg` handling so the core coverage gate (90%) holds (*done 2026-12-10,
> MT4: `go/internal/paritytest` with `paritytest_test.go`; the Go runner is
> `go/ext/otelmongo/parity_test.go`, readers in `parity/README.md`*);
> (i) `mongo.getmore_sibling` uses 5 documents with batch size 2: `find` and two
> `getMore`, no trailing empty one (the last batch is partial, so the server closes
> the cursor), replacing the "`batchSize: 1`" of the bullet below, whose exhausted
> batch could leave an empty `getMore` depending on the server. The CI step (image `mongo:8.0.40`)
> was written as a patch for the owner to apply (`ci.yml` held unrelated work):
> until it lands, the cases skip in CI.

**Choice.**

- **Kind** `mongo_command` in `parity/cases.json`, against a real MongoDB
  started by a CI **step** (`docker run … mongod --replSet rs0
  --setParameter enableTestCommands=1` then `rs.initiate()`: a
  single-member replica set, image pinned to a patch tag, e.g.
  `mongo:8.0.<n>`) — not a `services:` container. Failures are made
  deterministic with `failCommand` failpoints. The fixture holds the
  operation-name table (MG-D2) each runner checks. Cases:
  - `mongo.find_attributes` — one CLIENT span for `find` (.NET: no exported
    command span), name `find {collection}` (.NET's display name rewritten),
    keys, scope name (.NET `MongoDB.Driver`), `server.address` =
    configured, `db.system` per opt-in value, `db.mongodb.cursor_id` when a
    cursor stays open, no `db.query.text`, `db.statement` or
    `db.query.summary`;
  - `mongo.retry_one_span` — failpoint `{times: 1, blockConnection: true,
    blockTimeMS: 200, errorCode: 6}` on the first `find` (`HostUnreachable`:
    a retryable read in all four drivers and not a state change —
    NDRV/error.ts:1387-1401, PYM/helpers_shared.py:64-87,
    GOD/x/mongo/driver/errors.go:29-47,
    CS/Core/Operations/RetryabilityHelper.cs), the
    retry succeeds: exactly one span, status Unset, no `error.type`,
    duration ≥ 0.2 s, **one attempt event** `otelhelper.db.attempt_failed` with `error.type` and
    `db.response.status_code` and no message, one metric point (spec M8;
    Node.js event assertion per MT6's spike);
  - `mongo.getmore_sibling` — `find` with `batchSize: 1` iterated by the
    caller: one `find` span and one `getMore {collection}` span per batch,
    siblings under the caller's span, each `getMore` with the cursor id and
    (Go, Python, Node.js) a link to the `find` span;
  - `mongo.bulk_one_span` — ordered and unordered `insertMany` with a
    duplicate key, a failing mixed `bulkWrite` `[insert, update, insert]`, a
    Node.js `insertMany` large enough for two server batches: one span each,
    ERROR `11000` from the write error with the lowest index,
    `db.operation.name` per the table. Also an **unordered**
    `[insert duplicate, update]` whose second batch succeeds: one span, ERROR
    `11000`, in all four languages (r4.3);
  - `mongo.bulk_names_and_size` — successful bulks: `[InsertOne, InsertOne]` →
    `insert`, `[UpdateOne, UpdateOne]` → `update`, `[ReplaceOne, ReplaceOne]`
    → `update`, `[UpdateOne, UpdateMany]` and `[UpdateOne, ReplaceOne]` →
    `bulkWrite`, each with `db.operation.batch.size` 2; a one-request bulk and
    an `insertMany` of two documents without it;
  - `mongo.client_bulk` — client `bulkWrite` over two collections (server ≥
    8.0): one span `bulkWrite admin`, batch size, no `getMore` span; the same
    unordered with two different write-error codes in one batch: the code of
    the lower index;
  - `mongo.change_stream_resume` — `watch`, then failpoint code 43
    (`CursorNotFound`, resumable in all four drivers) on one `getMore`: spans `aggregate`, `getMore` (ERROR, one record),
    `aggregate`, then `getMore`; no `killCursors` span;
  - `mongo.count_names` — `countDocuments` → `aggregate`,
    `estimatedDocumentCount` → `count`;
  - `mongo.no_cleanup_spans` — closing an unexhausted cursor and ending a
    session emit no span (`killCursors`, `endSessions`);
  - `mongo.parent_untouched` — a command outside any helper operation
    leaves the application span's attributes unchanged (MG-D2 private key);
  - `mongo.command_error_status` — failpoint code, ERROR, empty
    description, code twice, one correlated record under the package scope;
  - `mongo.client_error_type` — non-retried `closeConnection`:
    `error.type` = D15 default, no `db.response.status_code` (Go's `[0]`
    case). A deadline sub-case: the failpoint blocks the command for longer
    than the client's timeout, so the deadline fires **after the command
    starts** and every language has `db.namespace`. A driver may also send the
    deadline as `maxTimeMS` (Go does, GOD/internal/driverutil/operation.go:44),
    so the server can answer first: the assertion is ERROR with either `50`
    in both keys, or the D15 default and no code;
  - `mongo.sensitive_command_blank`,
    `mongo.cancel_not_error`, `mongo.unsampled_record_and_metric` (.NET:
    the record of a forced, flags-`00` activity);
  - `mongo.metric_target_option` — the option drops collection and
    namespace from the metric only;
  - `mongo.operation_duration_metric` — scope, attributes, exemplar span id
    = the operation span's; Node.js skips only the exemplar assertion
    (accepted difference "no exemplars", `parity/README.md`).
- **What each language passes** (r4.2; from the driver source, nothing run
  yet). A case not listed passes in full in all four. A listed exception is a
  per-language expectation in the case, with a row in `parity/README.md` and
  the known-gaps page — never an `xfail` at release:

  | Case | Go | Python | Node.js | .NET |
  |---|---|---|---|---|
  | `find_attributes` | full | full (namespace set after start) | full; `network.peer.*` if MT6's spike works | scope `MongoDB.Driver` |
  | `retry_one_span` | full | full | event if MT6's spike works | full |
  | `getmore_sibling` | full | full | full | no link |
  | `bulk_one_span` | full | full | full | full (no batch size is asserted) |
  | `bulk_names_and_size` | full | full | full | no size on `[InsertOne, InsertOne]` |
  | `client_bulk` | full | pymongo ≥ 4.9 | driver versions that have the API | no size on the failing sub-case |
  | `change_stream_resume` | full | full | full | no link |
  | `sensitive_command_blank` | full | full | full | no server code |
  | `operation_duration_metric` | full | full | no exemplar | full |

  `server.address` is the configured address in every row unless a spike
  fails (Q2: the selected node, recorded gap, MT12).
- **Go runner**: inside `go/ext/otelmongo` (the core runner skips the kind;
  a mongo kind in the core would make it require the driver, violating MG1).
  It reads `../../../parity/cases.json`, applies the shared `go` status, and
  takes the core matcher parts it needs from an internal non-test package (Q4,
  adopted 2026-12-07).
- **Validators**: the `mongo_command` schema goes into all four fixture
  validators (Go `go/parity_test.go:8-9`, `validateCase`
  `go/parity_match_test.go:91`; Python, Node.js, .NET).
- **Python**: every leg installs pymongo, runs the cases (no SDK floor without
  contrib) and counts `ext/mongo.py` in the coverage gate (Q10, adopted
  2026-12-07; r4.3 left it to MT5).
- **.NET**: runs the kind (`xfail:MT9c` until it passes; `dotnet/v0.3.0`
  needs it passing). The .NET job gets the same MongoDB step.
- **Gate**: without the URI the cases skip at runtime; `PARITY_REQUIRE_MONGO`
  (set in CI, like `PARITY_REQUIRE_FAKEOTLP`, parity/README.md:166-168)
  turns a missing URI into a failure. `PARITY_RELEASE` still checks
  statuses only (parity/README.md:135-146).
- **k8s01** (MT7, `dev-otel-libs`): a single-member replica set (with
  `enableTestCommands`) and a three-member replica set, transactions and a
  change stream on both; the probe database is named **`otelmongo_probe`**,
  distinct from every demo PostgreSQL / MySQL database name, so its node is
  not merged with theirs. MT7 **first reads the gateway connector's
  `database_name_attributes`**: the node name below holds for the default
  list, `db.name` then `db.namespace` (SGC `connector.go:57`); another list
  changes the expected node. Assertions:
  - Tempo: span shape and scope, one CLIENT span per call (a retried call
    with one attempt event; no command spans in .NET);
  - **connector series**: `traces_service_graph_request_total{connection_type="database",
    server="otelmongo_probe"}` increases by exactly one per call — calls on
    `admin` (commit, abort, client `bulkWrite`) count on node `admin` instead
    — from both
    replica-set legs into the **same** node (the connector names it by
    `db.namespace`; observability B1); .NET's transaction pseudo span adds
    no database node, and the expected rise in expired / unpaired edges is
    stated, not flagged (observability L2);
  - Python's server-selection-failure span (no `db.namespace`): which node,
    if any, the connector gives it — recorded;
  - span metrics by `db_system_name` and the `db_client_operation_duration`
    histogram (one point per call; exemplar → operation span, not Node.js);
    `getMore` spans while a change stream idles (about one per await
    period) — counted and reported;
  - Loki records found by `db_system_name != ""` and Loki → Tempo from a
    sampled record whose trace the tail sampler kept;
  - Tempo's metrics-generator node naming (`server.address`) is asserted
    only where it runs (not k8s01; a platform change through Argo CD or
    another environment) — not part of MT7.
  Observability reviewer scores per language. Dashboards: the panels that
  hard-code `db_system_name="postgresql"` get MongoDB (or a loosened
  selector) and `getMore` grouping in MT8 / MT11.

**Justification.** The fixture is the parity mechanism (ADR-008); only a
real replica set exercises retries, transactions, change streams and the
patched choke points.

**Trade-offs.** A MongoDB container per job (time unmeasured); a separate Go
runner that duplicates core test helpers; four validators change; a
dashboard change.

**When it would be wrong.** CI time becomes a problem: one shared mongo job.

**Reversal action.** Replace the kind by per-language integration tests and
record parity by review.

**Alternatives.** GitHub Actions `services:` container: rejected (cannot
set `--replSet` / `enableTestCommands`). Synthetic events: unit tests only.

## MG-D9 — Instrumentation scope names (owner ruling R9)

> *Amended 2026-12-04 (owner answer Q11):* the convention is decided:
> **`StaffOps.OtelHelper.<Package>`** for every opt-in package in the four
> languages — `StaffOps.OtelHelper.Mongo` here, and the same rule for the
> Kafka and RabbitMQ packages of R2. The owner also ruled that Python and
> Node.js re-scope contrib spans (MT5, MT6 verify); under Q12 those
> packages no longer emit contrib spans (MG-D3, Q18), so the ruling has
> nothing to apply to unless Q18 keeps contrib.

> *Amended 2026-12-05 (r4.1; owner answer Q17 of 2026-12-04; spec review
> M4):* r4's MG-D9 and MG8 still offered a .NET mirror activity (Q17) while
> MG8 described the .NET scope as an open choice. Q17 is decided:
> `MongoDB.Driver` for the .NET operation span, documented. Q18 is
> accepted: no contrib span exists to re-scope.

**Choice.** One scope name per package, identical in the four languages,
for the spans the helper creates, the duration metric's meter and the
records: **`StaffOps.OtelHelper.Mongo`** (owner Q11, 2026-12-04; the
convention `StaffOps.OtelHelper.<Package>` for every opt-in package). The
scope version is the package version. Per language:

- **Go, Python, Node.js**: the helper creates the operation spans (MG-D3):
  scope `StaffOps.OtelHelper.Mongo`. Contrib is not used (owner Q18), so
  the owner's contrib re-scoping instruction has no span to apply to; if a
  contrib span is ever emitted again, it is re-scoped through a wrapping
  tracer provider (Python `wrapped_instrument_kwargs()["tracer_provider"]`,
  `python/staffops_otel_helper/ext/sql.py:61`; Node.js the core's
  `dbTracerProvider`, `nodejs/packages/otel-helper/src/db.ts:103-149`).
- **.NET**: the operation span (and a promoted `getMore`) is the driver's,
  scope **`MongoDB.Driver`** — decided and documented (owner Q17,
  2026-12-04; R9 "where an upstream creates the span its scope name is
  documented"). The metric and the record use `StaffOps.OtelHelper.Mongo`.
- **Records**: the DB record channel of each language takes the package
  scope (core change, R1): Go `internal/exclog`, Python
  `_failure.emit_exception_record`, Node.js `internal/db`, .NET
  `DbExceptionLog` category (owner Q14, 2026-12-07). The .NET HOW-TO Loki
  query `logger="StaffOps.OtelHelper.Database"` therefore does not find
  MongoDB records (documented in MT9f).

The README of each package and the root README list the scope names (and
`MongoDB.Driver` for .NET spans). Tests assert the scope of span, metric
and record.

**Justification.** R9 and the owner's Q11 answer. The name follows the
scope names the .NET helper already ships (`StaffOps.OtelHelper.Sql`,
`DbOperationDuration.cs:67`; `StaffOps.OtelHelper.Database`,
`DbExceptionLog.cs:23`).

**Trade-offs.** The name does not follow Go or Python module naming; .NET's
span scope differs (Q17, documented).

**When it would be wrong.** An upstream scope must stay visible for a
consumer's tooling.

**Reversal action.** Rename the scope in the four packages at once with a
CHANGELOG note (breaking for scope-based queries).

**Alternatives.** Per-language idiomatic names: rejected (not identical).
.NET mirror activity: rejected by Q17. Records under the shared DB record
channel scope: rejected by Q14.

## MG-D10 — Demo leg: one upsert and one find per successful order

> *Added 2026-12-07 (r4.6; owner answer on MT11, review J1).* Owner: MongoDB gets a
> small demo leg too, in the same change as the messaging one. **Review findings
> applied 2026-12-07, to confirm at MX18.**
>
> *Corrected 2026-12-16 (MX18 confirmation review, HIGH-1).* r4.6 asked the server to
> initiate itself at every start, be Ready only as a writable primary and be reached
> by its Service name, but named no mechanism; MT7's working setup initiated from
> outside (`testing/k8s/mongo/probe.sh:300-328`) and published the headless Service
> before readiness (`:212-215`). With a normal Service a not-Ready pod has no
> endpoint, so the member could never initiate and never become Ready. "Server" now
> names the mechanism, the Service and the sizes.
>
> *Corrected 2026-12-21 (node reboot, demo-mongo).* After an unplanned reboot of the
> k8s01 node (2026-12-18) the `demo-mongo` pod restarted with its `emptyDir` data and a
> new IP. `mongod` could not find itself in the stored config (member
> `demo-mongo:27017`): `rs.status()` failed with `InvalidReplicaSetConfig` ("not a
> member"), the r4.6 script took any error as "no config" and called `rs.initiate`,
> which failed with "already initialized", and `rs-init` crash-looped on its 120 s
> bound until the pod was deleted (fresh `emptyDir`). New rule: `rs-init` acts on the
> error code of `rs.status()`. `NotYetInitialized` (94) → `rs.initiate`, an
> `AlreadyInitialized` (23) from that race is retried by the loop; the set exists but
> this member is not in its config (`InvalidReplicaSetConfig`, 93) → a force reconfig
> of the one-member set to `demo-mongo:27017`, with the current config's `_id` (read
> by `rs.conf()`) and a version bump (`rs.reconfig` sets version + 1, the server adds
> 10 000 to 110 000 more on a force reconfig); any other error fails the attempt.
> Then it waits for a writable primary as before (120 s bound, non-zero exit). The
> data is throwaway demo data and the set has one member, so a force reconfig cannot
> roll back another member's writes. Evidence: codes in
> `src/mongo/base/error_codes.yml` (r8.0.4: 23, 93, 94); a force reconfig skips the
> writable-primary check and finds self with `findSelfInConfig`
> (`src/mongo/db/repl/replication_coordinator_impl.cpp:4048,4278`, version bump
> `:3938-3944`, r8.0.4); `replSetGetConfig` answers in any initialized state
> (`:3749-3756`); procedure as the manual's "Reconfigure a replica set with
> unavailable members". The citations are to the r8.0.4 source; the demo runs
> `mongo:8.0.40`, so line numbers may have moved. Until `demo-mongo` resolves to the
> new IP, the force reconfig itself fails (the server cannot find itself in the new
> config) and the loop retries; past 120 s the container restarts. Pinned by `test_rs_init_force_reconfigures_a_member_left_out_of_its_config`
> (`testing/k8s/demo/test_demo_apps.py`); not yet reproduced on k8s01.
>
> *Reproduced 2026-12-22 (k8s01 power loss, node off 2026-12-18 → 2026-12-22).* The
> running `demo-mongo` pod (run `mx18c`, applied before the rule above, so still the
> r4.6 script) came back with its `emptyDir` and the stored config `{_id: "demo",
> version: 1, members: [demo-mongo:27017]}`; `rs.status()` failed with 93 and
> `rs-init` logged "not a writable primary after 120 s: … already initialized", as
> above. The rule's script (`demo.sh` line `js=`, `@REPLSET@` = `demo`), run once by
> `kubectl exec` in the `mongod` container, took the 93 branch; the first attempt
> exited 1 (not yet primary), and 5 s later `db.hello().isWritablePrimary` was true,
> host `demo-mongo:27017`, version 42 624 (the force-reconfig bump). Not done: the
> `rs-init` container itself running the new script (the running Deployment keeps the
> r4.6 script until the backing services are re-created: `demo.sh apply` reuses a
> running set, DE-D13).

**Choice.**
- **Backend** (`demo-<lang>-backend`, scenario `ok` only, inside
  `demo.order.process` after the PostgreSQL work): one `updateOne` with upsert and
  one `findOne` on the same `_id`, through the opt-in package. The id is the one
  PostgreSQL gets (`ok-<seq mod 500>`), so a database holds at most 500 documents.
- **Best effort**: both calls share one bound of **1 s** (`unmeasured`), set also as
  the driver's server-selection timeout. On a failure the package writes its own
  ERROR record (MG5) and the demo one WARN; the order still succeeds and
  `demo.order.process` stays Unset. The api's deadline for the call is 5 s.
- **Names**: database `demo_mongo_<lang>`, collection `orders`. The name must differ
  from the PostgreSQL database `demo_<lang>`: the Collector names a database node by
  `db.namespace` (MG-D2), and equal names would merge the two nodes.
- **Server**: one pod `demo-mongo`, image `mongo:8.0.40` pinned by digest as MT7,
  `Deployment` with `Recreate` and `emptyDir`, `mongod` run directly as MT7
  (`probe.sh:158`), `env: HOME=/tmp` on both containers (as `probe.sh:296-298`); a single-member replica set whose member address is
  `demo-mongo:27017`.
  - **Service**: headless, `publishNotReadyAddresses: true` (as `probe.sh:212-215`),
    so the name resolves to the pod before it is Ready.
  - **Initiation**: a second container `rs-init` (same image, read-only root) loops
    `mongosh --host localhost`: `rs.status()`, else `rs.initiate` with the one member
    (idempotent as `probe.sh:322`), or a force reconfig when the member is not in the
    stored config (correction 2026-12-21 above), until `db.hello().isWritablePrimary`, then sleeps.
    A loop that times out (120 s) exits non-zero, so the restart is visible. Not a
    `postStart` hook: the kubelet publishes `status.podIP` only after the hook ends
    (`pkg/kubelet/kubelet.go:1975,2093`, v1.34.0), so the Service name has no
    endpoint during it and every fresh pod would fail its first start *(confirmation
    review 2026-12-16, HIGH-A)*. Readiness fails until the member is primary.
  - **Readiness**: exec `mongosh --quiet --eval 'quit(db.hello().isWritablePrimary ? 0 : 1)'`,
    period 15 s, timeout 5 s; liveness stays `tcpSocket`. The cost of the exec probe
    (a `mongosh` start per period) is `unmeasured`; MX18 measures it, and a
    sidecar loop that writes a ready file is the fallback if it is too high.
  - **Sizes**: WiredTiger cache 0.25 GB, the smallest the server accepts; requests
    25 m / 192 Mi, limit 512 Mi as MT7, recalibrated in MX18 (messaging MQ-D25
    item 9); `rs-init` 5 m / 32 Mi, limit 128 Mi, `unmeasured` (while it sleeps it runs
    only a shell; MX18 measures it).
  - *Measured 2026-12-16 (MX18, k8s01 runs mx18a–mx18c, idle, no demo load yet).* `rs-init` at 128 Mi was
    OOMKilled during its first `mongosh` start: its limit is **384 Mi**; the 32 Mi request stays (it sleeps at
    1 Mi), so each first start bursts about 100 Mi above the reservation (accepted: once per pod). The readiness
    exec at a 15 s period kept the idle `mongod` at 47–62 m against a 25 m request: the period is **30 s**.
    Idle `mongod` 92 Mi. A replaced pod was Ready again in 20 s with no restart. Under demo load (MX19) the
    container's peak working set is measured; below about 150 Mi of headroom under its 512 Mi limit, the
    limit rises or the ready-file fallback replaces the exec probe. No credentials (accepted by the owner 2026-12-07), as `demo-kafka`: it holds synthetic
  orders, and a replica set with authentication also needs a key file. That the URI's
  user and password reach no signal stays a package test (MT4–MT9b).
- **`verify.py demo`** (MX20):
  - `e.edge.db` passes today when **any** `database` edge leaves the backend
    (`testing/k8s/verify.py:1614-1617`), so a MongoDB edge would hide a missing
    PostgreSQL one. It must find both nodes, each by name: `demo_mongo_<lang>` and
    the PostgreSQL node of that language, read from a run before the leg.
  - `b.db_client` gets a `db_system_name="postgresql"` filter; a new cell
    `b.mongo_client` does the same for `mongodb` (Node.js: n/a, no exemplars). Both
    also check the system of the exemplar's span.
  - the `ok` trace gains the spans `update orders` and `find orders` under
    `demo.order.process`, with the scope of MG8.
- **K8a** (MX21): per language, every judged hour has `update` > 0 and `find` > 0
  MongoDB CLIENT spans, and both totals match the Redis sends of the same span
  within the margins of messaging MQ-D25 item 7. A restart of `demo-mongo` follows
  MQ-D25 item 6.

Who owns what: the table "Shared work" of
[messaging MQ-D25](../messaging-instrumentation/design.md). MT11 owns the backend
code and the dashboards.

**Justification.** Owner answer. The patched driver functions (Python, Node.js), the
Go monitor and the .NET processor state are the parts that can leak over hours, and
MT7's probe runs for minutes.

**Trade-offs.** One more pod and one more client per backend. The leg covers only two
single commands: no cursor batch, bulk, transaction, change stream or retry.

**When it would be wrong.** The pod does not fit (the owner decides, MQ-D25 item 9),
or the leg's own outages fail windows in which the packages are sound.

**Reversal action.** Remove the two calls, the pod, the cells and the hourly check,
and record the missing long-window evidence as an owner-accepted gap in
`../soak-simulation/`.

**Alternatives.** The probe of MT7 only: rejected by the owner. MongoDB in place of
PostgreSQL: rejected (the `db_error` scenario and its checks depend on the trigger).
A three-member replica set: rejected (two more pods; MT7 covers it).

## Backend impact (reference)

> *Corrected 2026-12-05 (r4.1; observability B1, M6):* r4 named the node by
> `server.address` and said the dashboards pick MongoDB up unchanged; on
> the Collector connector the node is `db.namespace`, and the dashboards
> hard-code `db_system_name="postgresql"`.

A service gains: one `database` service-graph edge per MongoDB API call —
to a node named `db.namespace` on the Collector `servicegraph` connector
(k8s01; shared by every client using that database name), or the
configured `server.address` on Tempo's metrics-generator; span metrics
series with `db_system_name="mongodb"`; a `db_client_operation_duration`
histogram, one point per call, with exemplars (not Node.js; resolvable
only for traces the tail sampler keeps); ERROR log records with
`db_system_name` under scope `StaffOps.OtelHelper.Mongo`; `getMore` spans
for cursors and idle change streams. The demo dashboards'
`db_system_name="postgresql"` panels (`00-start.json`, `04-db-errors.json`,
`05-exemplars.json`) need MongoDB added or a loosened selector, and
`getMore` grouping (MT8 / MT11).

## Owner questions — all answered

> *Amended 2026-12-04 (owner answers):* Q2, Q11 and Q12 decided (MG-D2,
> MG-D9); Q13 answered by Q12 (MG-D7); Q7 and Q8 no longer arise
> (operation-level errors; contrib unused). Q15–Q18 are new.
>
> *Amended 2026-12-05 (r4.1; owner answers of 2026-12-04):* Q15, Q16, Q17
> and Q18 decided; Q5 and Q8 no longer arise (Q18 drops contrib); Q19 new.
>
> *Amended 2026-12-07 (r4.2):* Q20 new. Round-2 reviewer's recommendations on
> the open ones, **not owner decisions**: Q3 defer the query-text option; Q4
> accept, with the matcher in an internal package; Q6 leave the summary unset;
> Q9 `db.system` only; Q10 install pymongo on every leg; Q14 package scope;
> Q19 `otelhelper.db.attempt_failed` (reusable by other database packages).

> *Amended 2026-12-07 (r4.4; owner, relayed by the coordinator):* the Q18
> extension is accepted. Minor questions follow the written recommendation; one
> whose answer a library user would notice stays open. Adopted from the
> recommendation under the owner's delegation, 2026-12-07: **Q4, Q10**.

> *Amended 2026-12-07 (r4.5; owner):* Q3, Q6, Q9, Q14, Q19 and Q20 decided. No
> question is open.

- **Q1** *Withdrawn 2026-12-04:* Go uses the stable `mongo.ErrorCodes`.
- **Q2** *Decided 2026-12-04 (owner):* configured address everywhere; a
  failed Python, Node.js or .NET spike ships with the selected node as a
  recorded gap plus follow-up MT12 (MG-D2).
- **Q3** *Decided 2026-12-07 (owner):* the query-text option is deferred to
  after `0.3.0` (MG-D4; promotion trigger in tasks.md).
- **Q4** *Adopted from the recommendation under the owner's delegation,
  2026-12-07: accepted, with the shared matcher in an internal non-test
  package.* A MongoDB step (single-member replica set) in each language's CI
  job (four); a Go parity runner inside `ext/otelmongo` that duplicates
  core test helpers; the `mongo_command` schema in all four validators —
  accept?
- **Q5** *No longer arises 2026-12-05:* contrib is not used (Q18), so
  `db.client.connection.count` is not emitted.
- **Q6** *Decided 2026-12-07 (owner):* `db.query.summary` stays unset (MG-D2).
- **Q7** *No longer arises 2026-12-04:* write errors are raised Go errors
  at operation level (MG-D5).
- **Q8** *No longer arises 2026-12-05:* no contrib `_span_dict` (Q18).
- **Q9** *Decided 2026-12-07 (owner):* `db.system` is the only legacy key
  (MG-D2).
- **Q10** *Adopted from the recommendation under the owner's delegation,
  2026-12-07: pymongo is installed on every leg, so nothing is omitted.* Python
  coverage: omit `ext/mongo.py` on legs without pymongo, or
  measure the 90 % gate on the latest leg only?
- **Q11** *Decided 2026-12-04 (owner):* `StaffOps.OtelHelper.<Package>` for
  every opt-in package, four languages (MG-D9).
- **Q12** *Decided 2026-12-04 (owner):* one span per API call, retries
  included, all four languages (MG-D2).
- **Q13** *Answered by Q12 2026-12-04:* .NET native operation span (MG-D7).
- **Q14** *Decided 2026-12-07 (owner):* records go under the package scope
  (`StaffOps.OtelHelper.Mongo`, MG-D9).
- **Q15** *Decided 2026-12-04 (owner):* Go wrapper types accepted, with the
  reflection completeness test, `Session` and `ChangeStream`, dark
  libraries/ODMs documented, `WrapClient` removed (MG-D3).
- **Q16** *Decided 2026-12-04 (owner):* one span event per failed-then-
  retried attempt, on by default, with `error.type`,
  `db.response.status_code`, `network.peer.*`, no message; no command child
  spans (MG-D2).
- **Q17** *Decided 2026-12-04 (owner):* .NET native operation span, scope
  `MongoDB.Driver` documented, no mirror activity (MG-D7, MG-D9).
- **Q18** *Decided 2026-12-04 (owner):* Python and Node.js patches accepted,
  contrib dropped, with bulk patch points and inner-span suppression,
  cleanup commands skipped, namespace before selection or a recorded gap,
  signature-agnostic wrappers, a runtime version gate and a patch-level CI
  matrix (MG-D3). *Extended 2026-12-07 (owner):* the extra Node.js patch points,
  client `bulkWrite` and commit / abort, are accepted.
- **Q20** *Decided 2026-12-07 (owner):* `db.operation.batch.size` follows semconv, with a span-less flag on the public `insert_many` / `insertMany` in
  Python and Node.js, and a recorded .NET gap (none on a bulk of inserts only
  or on a failed bulk; otherwise counted from the command events; MG-D2).
  Reversal if later unwanted: stop setting it and remove the two flags and
  the .NET counter (additive attribute, CHANGELOG note).
- **Q19** *Decided 2026-12-07 (owner):* the attempt event is
  `otelhelper.db.attempt_failed`, identical in the four languages and reusable
  by other database packages (MG-D2; outside every semconv namespace, so no
  future semconv key collides).
