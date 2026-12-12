# MongoDB instrumentation — requirements

**Status**: r4.6 — reviewed, owner questions answered 2026-12-07 — ready for implementation.
r4.5 records the owner's answers and applies the one finding of the confirmation of
r4.4 (C1, MG-D7's error table). r4.4 applied the review
of r4.3: MG-D7's error rules, and MG4 gains one sentence; r4.3 applied the
confirmation review of r4.2. r4.1
(2026-12-05) was reviewed (round 2); r4.2 disposes of every finding (table in
[tasks.md](tasks.md)). r4.1 applied the two reviews of r4 and recorded the
owner answers Q15–Q18 of 2026-12-04. r3 had review rounds 1 and 2 and a spot check
(2026-11-30).
Origin: contract task A47
([`../config-contract-v0.3/tasks.md`](../config-contract-v0.3/tasks.md)).
Versioning: [ADR-017](../decisions/ADR-017-ship-new-opt-ins-in-the-next-minor.md)
(Accepted, owner 2026-11-30) as amended for `0.3.0` by
[ADR-018](../decisions/ADR-018-0.3.0-scope-expansion.md) (owner 2026-12-04).
Design: [design.md](design.md). Tasks: [tasks.md](tasks.md).

> *Amended 2026-12-04 (owner rulings R1, R9, R10, R14; ADR-018; contract
> design D10 correction of 2026-12-04):* the 2026-11-30 ruling "**code after
> `0.3.0` final**, so nothing here changes `0.3.0` (no core code, demo, soak
> or parity status before it)" is **superseded**. MongoDB ships **in
> `0.3.0`, in all four languages, .NET included** (R1; ADR-018, which
> supersedes ADR-017 owner ruling 2 "Python `[mongo]` in `0.4.0`" for this
> package). The `0.3.0` freeze is reopened by the contract design D10
> correction of 2026-12-04, and the final validation is the full combined
> four-language re-soak of R14. Core changes needed for the MongoDB rules
> are allowed in every language (R1). Keys are pinned to **semconv
> v1.45.0** (R10; was v1.43). New requirement MG8 (scope names, R9); MG6
> gains exemplars; MG2 requires `server.address` on every span (Tempo node
> names); .NET joins the scope; the Python `db.operation.name` source is
> named; the out-of-scope list loses ".NET" and "demo and soak changes for
> `0.3.0`" and gains semconv's `comment` context propagation and the
> community .NET package.

> *Amended 2026-12-07 (r4.6; owner answer on MT11):* MG9 is new: the demo leg.

> *Amended 2026-12-07 (r4.5; owner answers Q3, Q6, Q9, Q14, Q19, Q20):* MG3
> described a query-text option; the owner deferred it to after `0.3.0`, so the
> package has none and MG3 says that no text is recorded. MG2 names the attempt
> event and no longer marks the batch-size rule as a recommendation; MG3's
> `db.query.summary` rule, MG2's legacy-key rule and MG8's record scope are
> confirmed as written.

> *Corrected 2026-12-07 (r4.2; review round 2 of r4.1):* MG2 asked for
> `db.operation.batch.size` `0` on an empty bulk, which no driver sends, and
> for a rule the .NET native span cannot always meet (now pending owner Q20,
> with the gaps named); it did not say that an iteration without a command
> has no span, that only attempts that sent a command give an event, or what
> a Python call without a command carries. MG4 said "the first write error",
> which is not stable across drivers, and did not cover swallowed
> `abortTransaction` errors, change-stream resumes or an empty Go `FindOne`.
> MG7 required the same scope name everywhere, contradicting MG8 for .NET
> spans. GridFS (Go, .NET) and Go client encryption are out of scope.

> *Amended 2026-12-05 (r4.1; reviews of r4 by `observability` and `spec`,
> 2026-12-04; owner answers Q15–Q18 of 2026-12-04):* MG2 justified
> `server.address` by Tempo's node naming, but k8s01's Collector
> `servicegraph` connector names the database node by `db.namespace`: the
> justification is semconv (plus Tempo where it runs), and MG2 now lists
> the cases where `server.address` may be absent. MG2 gains cursor
> correlation, attempt events (owner Q16), no spans for cleanup commands and
> the batch-size rule; MG4 handles Go's `[0]` code; MG5/MG6 note tail
> sampling; MG6 gains a metric option; MG8 no longer contradicts the .NET
> scope (owner Q17 decided). The scope table records Q15 (Go wrappers incl.
> `Session`, `WrapClient` removed) and Q18 (two patch points each for
> Python and Node.js). The out-of-scope Node.js connection count line
> contradicted MG-D6 and is corrected; dark libraries/ODMs in Go are named.

> *Amended 2026-12-04, later the same day (owner answers Q2, Q11, Q12):*
> MG2 required one CLIENT span per **command**; the owner ruled the
> official semconv v1.45 granularity — one span per **API call**, retries
> included (`database-spans.md:448-454`), in all four languages. MG2, MG4,
> MG6 and MG7 changed; the scope table now names each language's
> operation-span base (Go wrapper types pending design Q15; Python and
> Node.js patch one private driver function and no longer use contrib,
> design Q18; .NET the native operation span). Q2: configured address
> everywhere, with a recorded-gap fallback (MG2). Q11: the scope convention
> `StaffOps.OtelHelper.<Package>` is decided (MG8).

> *Corrected 2026-11-30 (review round 1, r2):* the scope table named
> contrib otelmongo v2 as the Go upstream (design MG-D3 chose the helper's
> own monitor); MG4 missed write errors in an `ok: 1` reply (a succeeded
> event); MG4 said the helper never overwrites a value although upstream
> values must be mapped; MG2 used the selected node for `server.address`;
> MG3 assumed upstream records no query text by default; two SHALLs were
> not testable (the `0.3.0` bullet of MG1, the k8s01 bullet of MG7) and moved
> to Status and the acceptance checklist; "the database kind" wording was
> wrong (the fixture gains a `mongo_command` kind).
>
> *Corrected 2026-11-30 (review round 2, r3):* MG6 put the selected node
> (`network.peer.*`) on the metric, which brings back the per-node series
> design MG-D2 avoids — spans only now; MG5 did not carve out the sensitive
> commands of MG3 (no record message for them); MG4 named no cancellation
> discriminator for Python (design MG-D5 item 5).

## Context

No helper instruments MongoDB today (A47, checked 2026-11-18). Services that
use it get no client spans, so their latency and errors are invisible in
Tempo and in the gateway span metrics, unlike PostgreSQL, MySQL and Redis.
The consumer lab needs (2026-12-04): CLIENT spans with `db.*` attributes so
Tempo's service graph draws a database node, stable scope names, errors per
ADR-014 / ADR-016, exemplars, and log correlation.

The helper's database rules apply in intent: the `OTEL_SEMCONV_STABILITY_OPT_IN`
rule (contract design D1 row "Database semconv opt-in", A25), status ERROR
without description (A25), `error.type` and `db.response.status_code` from
the server's code (D16, R12), exception detail in a correlated log (ADR-014,
A36), cancellation is not a failure (D15, ADR-016).

## Scope

Go, Python, Node.js and .NET, one opt-in package each, all in `0.3.0`
(ADR-018):

| Language | Package | Upstream | Scope of the spans (MG8) |
|---|---|---|---|
| Go | module `github.com/staffops/otel-libs/go/ext/otelmongo` | wrapper types (`Client`, `Database`, `Collection`, `IndexView`, `SearchIndexView`, `Cursor`, `ChangeStream`, `Session`) over `go.mongodb.org/mongo-driver/v2` ≥ v2.5.0, entry point `otelmongo.Connect` (the driver has no operation hook; design MG-D3, owner Q15 accepted 2026-12-04) plus the helper's own `event.CommandMonitor` | the helper's |
| Python | extra `staffops-otel-helper[mongo]` (not in `all`), module `staffops_otel_helper.ext.mongo` | pymongo's private `_retry_internal` and bulk `execute` paths wrapped (sync and async), a flag on the public `insert_many` (Q20), version-gated, plus the helper's own `CommandListener`; contrib pymongo not used (MG-D3, owner Q18 accepted 2026-12-04) | the helper's |
| Node.js | `@staffops/otel-helper-mongo` | the helper's own `InstrumentationBase` patching the driver's internal `executeOperation`, `BulkOperationBase.execute`, `ClientBulkWriteExecutor.execute` and the session's commit / abort, a flag on the public `insertMany` (Q20), version-gated; contrib instrumentation-mongodb not used (MG-D3, Q18) | the helper's |
| .NET | `StaffOps.OtelHelper.Mongo` | the native `MongoDB.Driver` (≥ 3.9, owner ruling 2026-12-11; was ≥ 3.7) operation span, fixed by a processor; its command spans dropped (design MG-D7) | the driver's `MongoDB.Driver` for spans (documented, R9; owner Q17 decided 2026-12-04), the helper's for metric and records |

Requirement ids use the prefix `MG`; task MT0 makes `tools/trace_matrix.py`
check them.

## Requirements

### MG1 — Opt-in, core unchanged in dependencies

- The core package of each language SHALL NOT depend on a MongoDB driver or
  MongoDB instrumentation; MongoDB spans, metrics and records SHALL appear
  only after the opt-in package's explicit call (Go the wrapper
  constructor `otelmongo.Connect`, Python `instrument_mongo()`, Node.js
  `mongoInstrumentation()` passed to the helper, .NET the package's
  `MongoClientSettings` extension of design MG-D7).

### MG2 — Span shape (semconv v1.45.0 keys)

- WHEN the application makes a MongoDB API call THEN exactly **one**
  CLIENT span SHALL cover the whole call — server selection, every retry
  attempt, (de)serialization — as semconv v1.45 asks
  (`database-spans.md:448-454`, design MG-D2), and no command-level
  CLIENT span SHALL be emitted. A cursor batch the caller requests
  (`getMore`) SHALL be its own span, a sibling of the cursor-creating span;
  both SHALL carry `db.mongodb.cursor_id` (non-zero), and in Go, Python and
  Node.js the `getMore` span SHALL link to the cursor-creating span.
  An iteration that sends no command SHALL produce no span.
  `killCursors` and `endSessions` SHALL produce no span. Design MG-D2 lists
  the recorded exceptions to one span per call.
- WHEN an attempt that sent a command fails and is followed by a retry THEN the operation span
  SHALL get one span event `otelhelper.db.attempt_failed` (owner Q16, 2026-12-04;
  name: owner Q19, 2026-12-07) carrying `error.type`, `db.response.status_code` when the server sent a
  code, and that attempt's `network.peer.address` / `network.peer.port`,
  and no message or stack trace. On by default.
- `db.operation.batch.size` SHALL be the number of requests of a collection
  or client `bulkWrite` with two or more, and SHALL NOT be set on any other
  call, `insertMany` included (owner Q20, 2026-12-07: follow semconv). Recorded .NET gap: absent on a `bulkWrite` of inserts only and on a
  failed `bulkWrite` (design MG-D2).
- WHEN a Python call other than a bulk sends no command THEN its span SHALL
  have the reduced shape of design MG-D2 (no `db.namespace`, no collection,
  name `{op} {server.address[:server.port]}`), a recorded gap.
- The span SHALL carry `db.system.name=mongodb`, `db.namespace`,
  `db.collection.name` when the call targets a collection,
  `db.operation.name` = the command name of the call per the shared
  mapping (design MG-D2), `server.address` (and `server.port` when design
  MG-D2 says so) = the **configured** address, and the last attempt's
  server in `network.peer.address` / `network.peer.port` where the
  language can see it (recorded where not).
- `server.address` SHALL be present on every span (semconv v1.45
  defines it as the configured address; Tempo's metrics-generator names a
  database node from it; the Collector `servicegraph` connector, which
  k8s01 runs, names the node from `db.namespace` instead — design MG-D2),
  **except**: a .NET call that sends no command while several clients are
  registered, and a .NET client not configured through the package's
  extension (each with one diagnostics line). Go: the configured address
  is a required argument of `otelmongo.Connect`; an empty or unparsable value fails fast
  (contract R8). WHEN the Python, Node.js or .NET configured-address mechanism
  (design MG-D2) cannot be built THEN that language SHALL still ship, with
  the last attempt's server in `server.address`, recorded as a gap in the
  package README and "Known emitted-telemetry gaps", plus a follow-up task
  (owner ruling Q2, 2026-12-04).
- The span name SHALL follow the semconv fallback of design MG-D2, the same
  in the four languages.
- The legacy key `db.system` SHALL follow the contract rule "Database semconv
  opt-in"; no other legacy MongoDB key SHALL be emitted (owner Q9, 2026-12-07).

### MG3 — No query text

- The helper SHALL put neither `db.query.text` nor `db.statement` on a span.
  `0.3.0` has no option that does (owner Q3, 2026-12-07: deferred, promotion
  trigger in tasks.md).
- WHEN the command is a sensitive command (design MG-D4 list) THEN no failure
  message SHALL be recorded.
- The helper SHALL NOT set `db.query.summary` (owner Q6, 2026-12-07).

### MG4 — Failure status and error attributes

- WHEN the API call raises or returns an error (a server command error, a
  write or write-concern error such as a duplicate key, a client-side
  error) THEN the span SHALL end with status ERROR without description and,
  when a server code exists, SHALL carry `db.response.status_code` = that
  code (for a write or bulk-write error the write error with the lowest
  request index, then a write-concern error, then the top-level cause; a code
  of `0` is not a server code) as a decimal string and `error.type` = that
  string. The code, the type and the message SHALL describe the error the caller
  receives, never an error of an earlier batch or attempt that it does not carry.
- WHEN a change stream resumes after a failed `getMore` THEN that `getMore`
  span SHALL be a failure, and the resume `aggregate` a new span.
- WHEN the driver swallows an `abortTransaction` error, or a Go call returns
  `mongo.ErrNoDocuments`, THEN the span SHALL NOT be ERROR and no record
  SHALL be written.
- WHEN an attempt fails and a retry succeeds THEN the span SHALL NOT be
  ERROR and SHALL NOT carry `error.type`.
- WHEN the failure carries no server code THEN `error.type` SHALL be the
  language's D15 default type name, else `_OTHER`.
- WHEN the caller cancels the operation THEN the span SHALL NOT be ERROR
  (status Unset) and no record SHALL be written; a timeout SHALL be a
  failure.
- Upstream values SHALL be mapped as design MG-D2, MG-D4, MG-D5 and MG-D7
  state; a value the application set SHALL be kept; no span attribute SHALL
  carry message text or a stack trace.

### MG5 — Exception detail in a correlated log (ADR-014)

- WHEN a failure of MG4 occurs THEN an `exception` event, if present, SHALL
  carry only `exception.type`, and one ERROR log record SHALL be emitted in
  the span's context with the message as body, `exception.type`,
  `exception.message`, `exception.stacktrace` where the language has one
  (Go errors have none), `db.system.name`, and
  `db.response.status_code` / `error.type` when known, through the helper's
  DB record channel. WHEN the command is a sensitive command (MG3) THEN the
  record SHALL carry no message (body and `exception.message` empty), only
  the type and the codes.
- WHEN the span is not sampled THEN the record SHALL still be written once
  (recorded .NET gap: not while metrics are off or the duration metric is
  disabled, design MG-D7 item 6).
  Its `trace_id` / `span_id` point at a trace the backend does not store, so
  Loki → Tempo navigation does not resolve for such a record (recorded,
  documented in the package README); the same holds for a sampled span
  whose trace the gateway's tail sampler drops.

### MG6 — Metrics and exemplars

- Every language SHALL record `db.client.operation.duration` (histogram, `s`,
  semconv buckets) once per API call, equal to the span's duration,
  sampled or not, with `db.system.name`,
  `db.namespace`, `db.collection.name`, `db.operation.name`, `server.address`
  / `server.port` (the configured address of MG2), and on a failure
  `error.type` and `db.response.status_code`.
- The metric SHALL NOT carry `network.peer.*`, query text, document ids,
  cursor ids or connection ids.
- WHEN the application sets the package's metric-target option THEN the
  metric SHALL omit `db.collection.name` and `db.namespace` (spans keep
  them).
- WHEN the call's span is sampled THEN the point SHALL be recorded in
  that span's context, so the exemplar (where the SDK takes one) carries the
  operation span's `trace_id` and `span_id` — not its parent's (design
  MG-D6). Node.js records no exemplars (the SDK has no exemplar support,
  `nodejs/README.md:221`): a recorded gap. An exemplar resolves only when
  the gateway's tail sampler keeps the trace.

### MG7 — Parity

- The four languages SHALL emit the same span name, keys, values, status,
  scope name (.NET spans excepted: `MongoDB.Driver`, MG8), record and metric for the same API call and server-coded
  failure, including a call recovered by a retry; known differences SHALL be recorded in design MG-D2 / MG-D3 / MG-D7 and the per-case table of MG-D8, and,
  once shipped, in `docs/site/library/overview.md` "Known emitted-telemetry
  gaps".
- The `mongo_command` parity cases (design MG-D8) SHALL pass in Go, Python
  (on the legs design MG-D8 names), Node.js and .NET, against a real MongoDB, with the ≥ 90%
  coverage gate kept per package.

### MG8 — Instrumentation scope names (owner ruling R9)

- Each package SHALL emit the spans it creates, its duration metric and
  its records (owner Q14, 2026-12-07) under **one helper-owned scope name, identical in the four
  languages**
  — **`StaffOps.OtelHelper.Mongo`**, by the convention
  `StaffOps.OtelHelper.<Package>` the owner decided on 2026-12-04 for
  every opt-in package in the four languages (design MG-D9) — stable
  across releases and documented in the package README and the root
  README.
- WHERE an upstream creates the span the README SHALL name that upstream
  scope and state whether the helper re-scopes it. Under design MG-D3 only
  .NET's operation span is upstream-created: its scope SHALL be
  `MongoDB.Driver`, documented (owner Q17, decided 2026-12-04, no mirror
  activity). Python and Node.js create their own spans (contrib unused,
  owner Q18); a contrib span, if ever emitted, SHALL be re-scoped as the
  owner ruled.
- Tests SHALL assert the scope name of the span, the metric and the record
  in every language (parity case `mongo.find_attributes` and the error
  cases).

### MG9 — Demo leg (owner, 2026-12-07)

- In every language the demo backend SHALL make one upsert and one find on MongoDB
  per successful order, through the opt-in package; a failure or a timeout SHALL
  NOT fail the order (design MG-D10).
- `verify.py demo` SHALL find the PostgreSQL and the MongoDB node, each by name, and
  SHALL judge their duration exemplars separately.
- WHEN K8a is judged THEN every language SHALL have both MongoDB operations in every
  judged hour.

## Acceptance checklist

- [x] MG-D7 of r4.4 confirmed 2026-12-07, finding C1 applied in r4.5; ADR-017 accepted (2026-11-30) and ADR-018
      (2026-12-04); owner decisions on the design questions (2026-12-07).
- [ ] Go, Python, Node.js and .NET packages implemented with tests (≥ 90%).
- [ ] `mongo_command` parity cases passing in the four languages.
- [ ] k8s01 validation (`dev-otel-libs`, MongoDB deployed there) observed in
      Tempo, the Collector `servicegraph` connector's database node
      (`otelmongo_probe`), Loki and the metrics backend, scored by an observability reviewer (MT7).
- [ ] Demo leg running in the four backends and checked hourly in the R14 combined
      re-soak (MT11, messaging MX18–MX21).
- [ ] Docs: root README matrix, `CONSUMING.md`, per-language README/HOW-TO,
      package README (scope names, upstream scopes), MkDocs pages,
      CHANGELOG.

## Out of scope

- Query text (`db.query.text`), redacted or not: deferred to after `0.3.0`
  (owner Q3, 2026-12-07; design MG-D4, promotion trigger in tasks.md).
- MongoDB server-side metrics: platform concern.
- Connection-pool metrics (`db.client.connection.*`, Development): promotion
  trigger in tasks.md. (r4 said "Node.js upstream's count is kept as is";
  contrib is not used, so it is not emitted — corrected 2026-12-05, design
  MG-D6.)
- ODMs and libraries that take or build driver types themselves: in Go
  they bypass the wrapper types and emit nothing (documented, owner Q15);
  in Python, Node.js and .NET they are covered when they use the driver's
  patched / native paths.
- Context propagation to the server through the `comment` command field
  (semconv v1.45 MongoDB "Context propagation", Development, SHOULD NOT be
  on by default: semconv v1.45.0 `docs/db/mongodb.md:128-196`, design SC45).
- The community .NET package `MongoDB.Driver.Core.Extensions.DiagnosticSources`
  (not an OpenTelemetry package, `AGENTS.md` principle 1; design MG-D7).
- GridFS in Go and .NET and `ClientEncryption` in Go: no spans, a recorded
  gap (design MG-D3; promotion trigger in tasks.md).
- MongoDB driver v1 (Go) and `MongoDB.Driver` < 3.9 (.NET; was < 3.7 until the owner ruling of 2026-12-11).
