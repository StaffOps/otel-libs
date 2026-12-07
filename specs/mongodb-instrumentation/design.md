# MongoDB instrumentation — design

**Status**: draft **r4.1, 2026-12-05 — not yet re-reviewed**. r4
(2026-12-04) had two independent reviews (observability, spec) the same
day; r4.1 applies every finding or argues against it (task MT1) and records
the owner answers Q15–Q18 of 2026-12-04. r3/r3.1 had review rounds 1 and 2
(`spec-refuter`, `observability`) and a spot check, 2026-11-30.
Requirements: [requirements.md](requirements.md). Tasks:
[tasks.md](tasks.md). Contract row: A47 (task A61 in ADR-018). Ships in
`0.3.0` in the four languages (owner ruling R1 of 2026-12-04,
[ADR-018](../decisions/ADR-018-0.3.0-scope-expansion.md), the freeze
reopened by the contract design D10 correction of 2026-12-04).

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
| Driver range | mongo-driver v2.10.1 (`go 1.25`) | `pymongo >= 3.1, < 5.0` (PY/package.py:5) | `mongodb >=3.3.0 <8` (NODE/src/instrumentation.ts:110-126) | 3.7+ |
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
  Go `Cursor.Next` is built as a `TryNext` loop so each `getMore` sent is
  one span, also when the server returns empty batches (driver
  `cursor.go:263-281` loops inside `Next`); a tailable / awaitData cursor
  and a change stream therefore produce about one span per await period
  (`maxAwaitTimeMS`) while idle — documented; dashboards group or exclude
  `db_operation_name="getMore"` (MT8). A change-stream resume after a failed
  `getMore` ends that span with its error; the `aggregate` and `getMore`
  that re-establish the stream are new spans (MOT:184-190). **Correlation**:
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
  spans (pymongo `database.py:482,512`); Node.js `insertMany` / ordered
  `bulkWrite` split into several server batches are **one** span (the bulk
  patch point, MG-D3), not one per batch.
- **Operation name** (`db.operation.name`) = the command name the call
  sends (SC45/db/mongodb.md:42), computed from the request in every
  language, never from a driver-internal label. Shared table in the parity
  fixture (MG-D8):

  | API call | `db.operation.name` |
  |---|---|
  | `find`, `findOne` | `find` |
  | `insertOne`, `insertMany` | `insert` |
  | `updateOne`/`updateMany`/`replaceOne` | `update` |
  | `deleteOne`/`deleteMany` | `delete` |
  | `findOneAndUpdate`/`Replace`/`Delete` | `findAndModify` |
  | `countDocuments` | `aggregate` |
  | `estimatedDocumentCount` | `count` (MOT lists `estimatedDocumentCount`: recorded deviation, SC45 wins) |
  | `distinct`, `aggregate`, `createIndexes`, `dropIndexes`, `listIndexes`, `listCollections`, `listDatabases`, `create`, `drop` | the command name |
  | collection `bulkWrite` with one request type | `insert` / `update` / `delete` (.NET's native rule, `MongoCollectionImpl.cs:848-865`) |
  | collection `bulkWrite` with mixed types; client `bulkWrite` | `bulkWrite` |
  | `commitTransaction`, `abortTransaction` | the command name |
  | `runCommand` | the command's first key (documented: cardinality bounded by the commands the application runs) |
  | caller-driven cursor batch | `getMore` |

- **Name** (SC45/db/database-spans.md:52-80): `{op} {collection}` →
  `{op} {namespace}` → `{op} {server.address[:server.port]}` → `{op}`;
  `mongodb` only without an operation.
- **Stable keys** (v1.45.0): `db.system.name`, `db.namespace`,
  `db.collection.name`, `db.operation.name`; `db.operation.batch.size` only
  for a collection or client `bulkWrite` with two or more requests (`0`
  for an empty one), never for `insertMany` / `updateMany` / `deleteMany`
  (one command with several documents, SC45/db/mongodb.md:68-89). Set at
  span start (Go, Node.js, .NET: the call gives them before server
  selection). **Python**: namespace and collection from the bulk argument
  when present, else from the first command event (after start: recorded
  deviation from SC45/db/mongodb.md:101-109); a call that fails before any
  command (server selection) carries **no `db.namespace`** — a recorded
  gap (on the connector such a span lands in no `db.namespace` node; MT7
  states what it shows).
- **Private context key** (spec H3): each wrapper / patch puts its
  operation span under a private key (Go `context.WithValue(opKey{}, …)`,
  Python a module `ContextVar`, Node.js a private context key). The
  command monitor / listener writes only onto that span; a command outside
  any helper operation (Go `Unwrap()` use, Python `w:0` bulk through
  `_conn_for_writes`, `bulk.py:444`) touches no span. Tested: the parent
  application span's attributes are unchanged.
- **Attempt events (owner Q16, 2026-12-04)**: for every attempt that
  failed and was followed by a retry, the operation span gets one span
  event (name: owner Q19, proposed `otelhelper.mongo.attempt_failed`) with
  `error.type`, `db.response.status_code` (when the server sent a code) and
  the attempt's `network.peer.address` / `network.peer.port` — **no
  message, no stack** (ADR-014-safe). On by default. The final attempt's
  failure is the span status, not an event. Sources: Go monitor `Failed`,
  Python listener `failed`, .NET harvested command spans, Node.js command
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
  fallback (selected node instead). Sources per language:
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
  opt-in", L-f). Owner Q9 offers the full set instead.
- **No `db.query.summary`** (owner Q6 offers `{op} {collection}`). .NET's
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
in `server.address` by default: rejected (SC45, Q2). Cursor id only, no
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

**Choice.**

- **Go — wrapper types (accepted, owner Q15, 2026-12-04).** The v2 driver
  has no operation-level hook (GOD/event/monitoring.go:18-91,114,181;
  concrete `*mongo.*` structs), so `go/ext/otelmongo` mirrors the driver's
  API: `Client`, `Database`, `Collection`, `IndexView`, `SearchIndexView`,
  `Cursor`, `ChangeStream`, `Session` (counted at v2.10.1, exported
  methods: 25, 14, 12, 7, 5, 11, 9, plus `Session`'s; how many send
  commands: unmeasured). Each command-sending method starts the operation
  span, calls the driver, ends the span.
  - **Entry point**: `otelmongo.Connect(ctx, uri, opts...)` builds the
    driver client with the helper's `event.CommandMonitor` chained in front
    of any monitor in `opts` (`WithNext` semantics; `SetMonitor` replaces)
    and returns the wrapper `*otelmongo.Client`. There is **no**
    `WrapClient` for a client built elsewhere (spec M5: the monitor could
    not be attached; `network.peer.*`, attempt events and query text would
    be silently missing).
  - **Session**: `StartSession` / `UseSession` / `WithTransaction` return
    or pass a wrapper `Session` whose `CommitTransaction` and
    `AbortTransaction` are operation spans (MOT:578-580); `WithTransaction`
    creates an **INTERNAL** span without `db.*` keys (so no database edge)
    that parents the callback's operation spans; the callback receives a
    context carrying the wrapper session.
  - **ChangeStream**: `Next` / `TryNext` per the cursor rule (MG-D2);
    resume per MOT:184-190.
  - **Completeness test** (owner Q15): a reflection test lists the exported
    methods of each driver type (`reflect.TypeOf(&mongo.Collection{})` …)
    against the wrapper's method set and **fails when the driver's set
    grows** (or shrinks), naming the method; run on every Go CI job, so a
    driver bump cannot add an uninstrumented method silently.
  - **`Unwrap()`** returns the driver value, uninstrumented (documented).
  - **Consumers that go dark** (owner Q15): libraries, ODMs and helpers that
    take or return `*mongo.Client` / `*mongo.Collection` (or build their own
    client) bypass the wrappers and emit nothing; documented in the package
    README and the known-gaps page.
  - Cost: consumers change their own `*mongo.*` types to the wrappers (an
    API change in their code); a driver method added upstream needs a
    wrapper release (the reflection test makes it a CI failure, not a
    silent gap). Driver ≥ v2.5.0; only `go.opentelemetry.io/otel` and the
    driver's public packages.
- **Python — two patch points on pymongo, contrib not used (accepted,
  owner Q18, 2026-12-04).**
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
  only what they need (`session`, `operation` as a fallback name, the bulk
  object) by name or position checked at patch time, because the signature
  changed in 4.8 (`operation`, `operation_id`), 4.17 (`is_run_command`,
  `is_aggregate_write`) and the **patch** release 4.20.1 (`conn_mgr`) (spec
  H6); `instrument_mongo()` checks the installed pymongo version against the
  tested range — **outside it: one diagnostics line, nothing patched, the
  application unaffected**; a missing attribute behaves the same; CI runs
  the newest patch of every supported minor (MT5). `db.operation.name`
  comes from the first command event or the bulk request list (MG-D2
  table), never from pymongo's `operation` label. The helper's
  `CommandListener` is registered by `instrument_mongo()`; pymongo copies
  listeners into a client at construction (PYM/monitoring.py:1418-1427), so
  a client created before `instrument_mongo()` has no listener: detected on
  its first operation (the client's listener list lacks the helper's), one
  diagnostics line, documented (spec M9). Namespace before server
  selection: MG-D2 (from the bulk object, else a recorded gap).
- **Node.js — two patch points on the driver, contrib not used (accepted,
  Q18).** The helper's own `InstrumentationBase` (official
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
     NDRV/collection.ts:320-411); while it is active, patch point 1 starts
     no span (private context key).
  **Safeguards**: at `mongoInstrumentation()` the installed
  `mongodb/package.json` version is checked against the tested range —
  outside it: one diagnostics line, nothing patched (spec M6); the
  patches are argument-agnostic (`...args`, reading `client` and
  `operation` by position, checked); CI runs the newest patch of each
  supported major/minor; the README states that bundled applications
  (the driver inlined by a bundler) are not patched (CommonJS file
  patching; ESM applications importing the CommonJS driver are covered —
  spec review, checked). `network.peer.*`, attempt events and query text
  need command events in the operation's async context (`monitorCommands`,
  MT6 spike), else recorded gaps.
- **.NET — the native operation span** (MG-D7; scope `MongoDB.Driver`
  documented, owner Q17).

**Justification.** Owner rulings Q12, Q15, Q18. Go has no hook and no
monkeypatching; Python and Node.js are patchable, and two points each
(choke point + bulk) cover every operation, including those whose error is
raised outside the choke point, with less surface than wrapping each public
method. Keeping contrib would add a CLIENT span per command (two database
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

## MG-D4 — Query text: none by default, redacted when enabled

**Choice.** By default **no** `db.query.text` and no `db.statement` on the
operation span, in every language (Go, Python, Node.js create the span and
set none; .NET keeps the driver's `QueryTextMaxLength = 0`, whose
non-zero value would record unredacted text on command spans).

With the helper option (Go `WithQueryText()`, Python `query_text=True`,
Node.js `queryText: true`, .NET a `QueryText` option of the package) the
**first command document of the operation** is recorded on the operation
span with every scalar replaced by `?`, keys and nesting kept, without
`lsid`, `$db`, `$clusterTime`, `signature`, cut at a fixed limit (proposed
2 KiB, owner Q3). Source: the command-started event inside the operation
(Go monitor, Python listener, Node.js `monitorCommands` if MT6's spike
works — else no query text in Node.js, recorded; .NET the settings
extension's event subscriber). **Sensitive commands** (MS:131-166) get no
text and no failure detail in any mode, in all four languages. Never on
the metric. Tests assert properties — no literal, keys kept, the four
fields absent, both keys absent by default — not byte equality.

**Justification.** The MongoDB example leaves text unset
(SC45/db/mongodb.md:125); SC45 allows sanitized text by default
(SC45/db/database-spans.md:462-469) but A25/ADR-014 keep values out of
spans; a MongoDB document can be large and nested.

**Trade-offs.** Less detail when debugging; redacted text still shows field
names (schema, not data); a retried or multi-command operation shows only
its first command.

**When it would be wrong.** Field names are sensitive for a consumer.

**Reversal action.** Remove the option (breaking for its users) or relax the
default after an owner ruling recorded here.

**Alternatives.** Upstream defaults: rejected (raw text on opt-in).
Redacted text by default: rejected.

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

**Choice.**

1. **What is a failure**: the API call raises / returns an error to the
   caller — a server command error, a write error or write-concern error
   raised by an insert/update/delete/bulk call (duplicate key on
   `insertOne`, `insertMany`, `bulkWrite`), a client-side error (network,
   server selection, timeout). Unacknowledged writes (`w: 0`) report
   nothing: recorded.
2. **Span**: status ERROR, **empty description**; `db.response.status_code`
   = the server code as a decimal string (`11000`) — for a bulk / write
   error the first write error's code, then a write-concern error's;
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
     failpoint and a context deadline. The error is a Go `error`, so
     `internal/exclog` records it as is (r3's synthesized write error, Q7,
     is no longer needed).
   - **Python**: `OperationFailure.code`; for `BulkWriteError` (whose own
     `code` is the generic 65) the first `details["writeErrors"][i]["code"]`,
     then `details["writeConcernErrors"]`; the stack trace is the raised
     exception's (r3's "no stack for driver-level failures" gap is gone).
   - **Node.js**: `MongoServerError.code`; for `MongoBulkWriteError` the
     first `writeErrors[].code`, then the write-concern error's code.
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

**Choice.** `StaffOps.OtelHelper.Mongo` = `AddSource("MongoDB.Driver")` +
processor rules (the core's sanitizing pipeline; `DbSpanRules.IsDbSource`
gains the source, `dotnet/StaffOps.OtelHelper/Tracing/DbSpanRules.cs:65-66`)
+ a `MongoClientSettings` extension (name fixed in MT9b).

0. **Classification by tags, not parentage** (r4.1): a `MongoDB.Driver`
   activity with `db.command.name` is a **command span**; with
   `db.operation.name` an **operation span**; named `transaction` with only
   `db.system.name` the **transaction pseudo span**. `DbOperationDuration`
   uses the same rule.
1. **Command spans never exported** (changed): every command span has
   `ActivityTraceFlags.Recorded` cleared at start (OpenTelemetry .NET 1.21's
   export processors skip non-recorded activities in `OnEnd` — checked by the
   spec review). It is a leaf, so nothing is orphaned.
   - **Under an operation span**: at its end the processor harvests into the
     operation's per-operation state — the attempt's node (→
     `network.peer.*`), `db.response.status_code`, the exception type /
     message / stack for the record; the state's code and exception are
     **reset at each command start**, so the operation carries the last
     command's (spec M7). A failed command followed by another command of
     the same operation adds an **attempt event** to the operation span
     (MG-D2, owner Q16).
   - **Caller-driven `getMore`** (no operation parent, spec B2): promoted —
     the same activity is kept exported (flag restored) and rewritten as an
     operation span: name `getMore {collection}`, `db.operation.name=getMore`,
     `db.command.name`, `db.query.summary` and `db.mongodb.*` removed except
     `db.mongodb.cursor_id`, configured `server.address`, the selected node
     moved to `network.peer.*`. No link to the cursor-creating span
     (links are fixed at creation: recorded, MG-D2).
   - **`killCursors`, `endSessions` and any other command without an
     operation parent**: dropped, nothing harvested.
   - **Tempo / connector**: one CLIENT span with `db.*` per call → one
     database edge per call.
2. **Operation span fixed**: display name set to the MG-D2 name
   (`{op} {collection}` and its fallbacks) instead of the driver's
   `{op} {db}.{collection}` (MongoTelemetry.cs:276-287; observability H2);
   `db.operation.name` mapped by the MG-D2 table where the driver differs
   (e.g. `estimatedDocumentCount` → `count`); `db.operation.batch.size`
   per MG-D2; `server.address` / `server.port` = the configured address;
   `db.operation.summary` and `db.mongodb.*` removed except
   `db.mongodb.cursor_id` on cursor-creating spans; status Ok → Unset; on
   failure ERROR without description, `db.response.status_code` from the
   harvested code (or the write-error code, item 5), `error.type` = that
   code, else the `exception.type` tag (= `GetType().FullName`, D-NET17),
   else `_OTHER`; `exception.message` / `exception.stacktrace` tags
   removed; cancellation (`System.OperationCanceledException` /
   `System.Threading.Tasks.TaskCanceledException` not from a driver
   timeout) → Unset, no `error.type`, no record. CSOT's exception type:
   unmeasured (MT9b test).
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
   and attached to the operation state (mechanism of item 4; MT9b).
6. **Record, sampled or not** (changed, observability H4): the Mongo path
   writes the ADR-014 record from the harvested per-operation state for
   every failed operation, including forced activities with trace flags
   `00` that the core's sanitizing processor skips today
   (`SanitizingProcessor.cs:130-137`, `DbExceptionLog.cs:42-50`), exactly
   once. `DbExceptionLog` gains a category per package and a path from
   harvested strings (Q14).
7. **Duration metric** (changed, observability H5): `DbOperationDuration`
   records operation spans and promoted `getMore` spans only, on meter
   `StaffOps.OtelHelper.Mongo` (today a constant `StaffOps.OtelHelper.Sql`,
   `DbOperationDuration.cs:67`), with the per-source attribute set
   (`db.operation.name` included for Mongo); its attributes come from the
   **same per-operation state** the processor fills, not from the
   activity's tags, so the listener / processor order does not matter
   (tested in both orders); the A60 exemplar context is kept
   (`DbOperationDuration.cs:49-56`).
8. **Query text**: as r4 (driver's `QueryTextMaxLength` stays 0; the
   helper option redacts the first command document from the extension's
   `CommandStartedEvent` onto the operation span).
9. **Scope (owner Q17, 2026-12-04)**: the operation span's scope is
   `MongoDB.Driver`, documented in the README (R9); the metric and the
   record use `StaffOps.OtelHelper.Mongo`. No mirror activity (it would
   also break the A60 exemplar path, observability review).

**Justification.** The native operation span is the only operation-level
base in .NET without wrapping `IMongoCollection<T>` and friends; it starts
before server selection and spans the retries, as SC45 and MOT ask. The
processor already rewrites DB spans (C14a); `IsDbSource`, `DbExceptionLog`
and `DbOperationDuration` are reused (R1 allows the core changes).

**Trade-offs.** Two mechanisms are still open (operation ↔ client link,
write-error code): MT9b spikes. The span scope differs from the other three
languages (owner Q17, documented). Promoted `getMore` spans have no link.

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
    cursor stays open;
  - `mongo.retry_one_span` — failpoint `{times: 1, blockConnection: true,
    blockTimeMS: 200, errorCode: <retryable>}` on the first attempt, the
    retry succeeds: exactly one span, status Unset, no `error.type`,
    duration ≥ 0.2 s, **one attempt event** with `error.type` and
    `db.response.status_code` and no message, one metric point (spec M8;
    Node.js event assertion per MT6's spike);
  - `mongo.getmore_sibling` — `find` with `batchSize: 1` iterated by the
    caller: one `find` span and one `getMore {collection}` span per batch,
    siblings under the caller's span, each `getMore` with the cursor id and
    (Go, Python, Node.js) a link to the `find` span;
  - `mongo.bulk_one_span` — ordered and unordered `insertMany` with a
    duplicate key, a mixed `bulkWrite` `[insert, update, insert]`, a
    single-type `bulkWrite`, a Node.js `insertMany` large enough for two
    server batches: one span each, ERROR `11000` from the first write
    error, `db.operation.name` per the table, `db.operation.batch.size`
    only on `bulkWrite` with ≥ 2 requests;
  - `mongo.count_names` — `countDocuments` → `aggregate`,
    `estimatedDocumentCount` → `count`;
  - `mongo.no_cleanup_spans` — closing an unexhausted cursor and ending a
    session emit no span (`killCursors`, `endSessions`);
  - `mongo.parent_untouched` — a command outside any helper operation
    leaves the application span's attributes unchanged (MG-D2 private key);
  - `mongo.command_error_status` — failpoint code, ERROR, empty
    description, code twice, one correlated record under the package scope;
  - `mongo.client_error_type` — non-retried `closeConnection` and a
    deadline: `error.type` = D15 default, no `db.response.status_code`
    (Go's `[0]` case);
  - `mongo.query_text_redacted` (properties), `mongo.sensitive_command_blank`,
    `mongo.cancel_not_error`, `mongo.unsampled_record_and_metric` (.NET:
    the record of a forced, flags-`00` activity);
  - `mongo.metric_target_option` — the option drops collection and
    namespace from the metric only;
  - `mongo.operation_duration_metric` — scope, attributes, exemplar span id
    = the operation span's; Node.js skips only the exemplar assertion
    (accepted difference "no exemplars", `parity/README.md`).
- **Go runner**: inside `go/ext/otelmongo` (the core runner skips the kind;
  a mongo kind in the core would make it require the driver, violating MG1).
  It reads `../../../parity/cases.json`, applies the shared `go` status, and
  duplicates the core matcher parts it needs (or they move to a shared
  non-test package).
- **Validators**: the `mongo_command` schema goes into all four fixture
  validators (Go `go/parity_test.go:8-9`, `validateCase`
  `go/parity_match_test.go:91`; Python, Node.js, .NET).
- **Python**: every leg that installs pymongo runs the cases (no SDK floor
  without contrib); MT5 decides which legs install it; the others omit
  `ext/mongo.py` from coverage (owner Q10).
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
  not merged with theirs. Assertions:
  - Tempo: span shape and scope, one CLIENT span per call (a retried call
    with one attempt event; no command spans in .NET);
  - **connector series**: `traces_service_graph_request_total{connection_type="database",
    server="otelmongo_probe"}` increases by exactly one per call, from both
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
  `DbExceptionLog` category. Owner Q14 offers keeping the shared DB channel
  scope instead (.NET `StaffOps.OtelHelper.Database`, used by the .NET
  HOW-TO Loki query `logger="StaffOps.OtelHelper.Database"`).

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
.NET mirror activity: rejected by Q17.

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

## Owner questions

> *Amended 2026-12-04 (owner answers):* Q2, Q11 and Q12 decided (MG-D2,
> MG-D9); Q13 answered by Q12 (MG-D7); Q7 and Q8 no longer arise
> (operation-level errors; contrib unused). Q15–Q18 are new.
>
> *Amended 2026-12-05 (r4.1; owner answers of 2026-12-04):* Q15, Q16, Q17
> and Q18 decided; Q5 and Q8 no longer arise (Q18 drops contrib); Q19 new.

- **Q1** *Withdrawn 2026-12-04:* Go uses the stable `mongo.ErrorCodes`.
- **Q2** *Decided 2026-12-04 (owner):* configured address everywhere; a
  failed Python, Node.js or .NET spike ships with the selected node as a
  recorded gap plus follow-up MT12 (MG-D2).
- **Q3** Query-text opt-in with redaction and a 2 KiB cap — or none at all?
- **Q4** A MongoDB step (single-member replica set) in each language's CI
  job (four); a Go parity runner inside `ext/otelmongo` that duplicates
  core test helpers; the `mongo_command` schema in all four validators —
  accept?
- **Q5** *No longer arises 2026-12-05:* contrib is not used (Q18), so
  `db.client.connection.count` is not emitted.
- **Q6** `db.query.summary = {op} {collection}` (SC45 SHOULD when readily
  available) — set it, or none?
- **Q7** *No longer arises 2026-12-04:* write errors are raised Go errors
  at operation level (MG-D5).
- **Q8** *No longer arises 2026-12-05:* no contrib `_span_dict` (Q18).
- **Q9** Legacy keys: `db.system` only — or the full legacy set in dup mode
  as Python SQL does?
- **Q10** Python coverage: omit `ext/mongo.py` on legs without pymongo, or
  measure the 90 % gate on the latest leg only?
- **Q11** *Decided 2026-12-04 (owner):* `StaffOps.OtelHelper.<Package>` for
  every opt-in package, four languages (MG-D9).
- **Q12** *Decided 2026-12-04 (owner):* one span per API call, retries
  included, all four languages (MG-D2).
- **Q13** *Answered by Q12 2026-12-04:* .NET native operation span (MG-D7).
- **Q14** Records under the package scope (`StaffOps.OtelHelper.Mongo`) —
  or under each language's shared DB record channel scope?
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
  matrix (MG-D3).
- **Q19** Name of the attempt event (MG-D2), identical in the four
  languages: `otelhelper.mongo.attempt_failed` (proposed; outside every
  semconv namespace, so no future semconv key collides) — or another name?
