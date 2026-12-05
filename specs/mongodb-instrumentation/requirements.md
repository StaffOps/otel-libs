# MongoDB instrumentation — requirements

**Status**: draft r3, 2026-11-30. Review rounds 1 and 2 (task MT1) done
2026-11-30, no blocking or high finding left; independent review required before commit
(`specs/README.md`). Origin: contract task A47
([`../config-contract-v0.3/tasks.md`](../config-contract-v0.3/tasks.md)).
Owner rulings 2026-11-30: write the spec and the versioning ADR now; **code
after `0.3.0` final**, so nothing here changes `0.3.0` (no core code, demo,
soak or parity status before it). Versioning:
[ADR-017](../decisions/ADR-017-ship-new-opt-ins-in-the-next-minor.md)
(Accepted, owner 2026-11-30). Design: [design.md](design.md). Tasks: [tasks.md](tasks.md).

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

The helper's database rules apply in intent: the `OTEL_SEMCONV_STABILITY_OPT_IN`
rule (contract design D1 row "Database semconv opt-in", A25), status ERROR
without description (A25), `error.type` and `db.response.status_code` from
the server's code (D16, R12), exception detail in a correlated log (ADR-014,
A36), cancellation is not a failure (D15, ADR-016).

## Scope

Go, Python and Node.js, one opt-in package each:

| Language | Package | Upstream |
|---|---|---|
| Go | module `github.com/staffops/otel-libs/go/ext/otelmongo` | the helper's own `event.CommandMonitor` for `go.mongodb.org/mongo-driver/v2` (no contrib dependency, design MG-D3) |
| Python | extra `staffops-otel-helper[mongo]` (not in `all`), module `staffops_otel_helper.ext.mongo` | `opentelemetry-instrumentation-pymongo` ≥ 0.65b0 |
| Node.js | `@staffops/otel-helper-mongo` | `@opentelemetry/instrumentation-mongodb` 0.77.0 line |
| .NET | **parked** (A47); feasibility in design MG-D7 | — |

Requirement ids use the prefix `MG`; task MT0 makes `tools/trace_matrix.py`
check them.

## Requirements

### MG1 — Opt-in, core unchanged

- The core package of each language SHALL NOT depend on a MongoDB driver or
  MongoDB instrumentation; MongoDB spans, metrics and records SHALL appear
  only after the opt-in package's explicit call (Go `otelmongo.ClientOptions`
  / `NewMonitor`, Python `instrument_mongo()`, Node.js
  `mongoInstrumentation()` passed to the helper).

### MG2 — Span shape (semconv v1.43 keys)

- WHEN a MongoDB command runs THEN a CLIENT span SHALL carry
  `db.system.name=mongodb`, `db.namespace`, `db.collection.name` when the
  command targets a collection, `db.operation.name` = the command name, and
  the server attributes of design MG-D2 (configured address in
  `server.address`, selected node in `network.peer.*`; Python's recorded
  difference until MT5).
- The span name SHALL follow the semconv fallback of design MG-D2, the same
  in the three languages.
- The legacy key `db.system` SHALL follow the contract rule "Database semconv
  opt-in"; no other legacy MongoDB key SHALL be emitted.

### MG3 — No literal values in query text

- By default the span SHALL carry neither `db.query.text` nor `db.statement`.
- WHEN the application enables the helper's query-text option THEN every
  scalar value SHALL be replaced by `?`, and `lsid`, `$db`, `$clusterTime`,
  `signature` SHALL be absent.
- WHEN the command is a sensitive command (design MG-D4 list) THEN no query
  text and no failure message SHALL be recorded, in any mode.
- The helper SHALL NOT set `db.query.summary` unless the owner rules
  otherwise (design Q6).

### MG4 — Failure status and error attributes

- WHEN a command fails, or its reply has `ok: 1` with `writeErrors` or
  `writeConcernError`, THEN the span SHALL end with status ERROR without
  description and SHALL carry `db.response.status_code` = the (first) server
  error code as a decimal string and `error.type` = that string.
- WHEN the failure carries no server code THEN `error.type` SHALL be the
  language's D15 default type name, else `_OTHER`.
- WHEN the caller cancels the operation THEN the span SHALL NOT be ERROR and
  no record SHALL be written; a timeout SHALL be a failure.
- Upstream values SHALL be mapped as design MG-D2, MG-D4 and MG-D5 state; a
  value the application set SHALL be kept; no attribute SHALL carry message
  text.

### MG5 — Exception detail in a correlated log (ADR-014)

- WHEN a failure of MG4 occurs THEN an `exception` event, if present, SHALL
  carry only `exception.type`, and one ERROR log record SHALL be emitted in
  the span's context with the message as body, `exception.type`,
  `exception.message`, `exception.stacktrace` where the language has one
  (none for Python driver-level failures: recorded), `db.system.name`, and
  `db.response.status_code` / `error.type` when known, through the helper's
  DB record channel. WHEN the command is a sensitive command (MG3) THEN the
  record SHALL carry no message (body and `exception.message` empty), only
  the type and the codes.
- WHEN the span is not sampled THEN the record SHALL still be written once.

### MG6 — Metrics

- Every language SHALL record `db.client.operation.duration` (histogram, `s`,
  semconv buckets) per command, sampled or not, with `db.system.name`,
  `db.namespace`, `db.collection.name`, `db.operation.name`, `server.address`
  / `server.port` (the configured address of MG2, when set; Python omits
  them until MT5 solves the configured address), and on a
  failure `error.type` and `db.response.status_code`.
- The metric SHALL NOT carry `network.peer.*`, query text, document ids or
  connection ids.

### MG7 — Parity

- The three languages SHALL emit the same span name, keys, values, status,
  record and metric for the same command and server-coded failure; known
  differences SHALL be recorded in design MG-D2 and, once shipped, in
  `docs/site/library/overview.md` "Known emitted-telemetry gaps".
- The `mongo_command` parity cases (design MG-D8) SHALL pass in Go, Python
  (latest leg) and Node.js, against a real MongoDB, with the ≥ 90% coverage
  gate kept per package.

## Acceptance checklist

- [ ] Review round 2 clean; ADR-017 accepted (2026-11-30); owner decisions on design Q1–Q10.
- [ ] Go, Python, Node.js packages implemented with tests (≥ 90%).
- [ ] `mongo_command` parity cases passing in the three languages.
- [ ] k8s01 validation (`dev-otel-libs`, MongoDB deployed there) observed in
      Tempo, Loki and the metrics backend, scored by an observability
      reviewer (MT7).
- [ ] Docs: root README matrix, `CONSUMING.md`, per-language README/HOW-TO,
      package README, MkDocs pages, CHANGELOG.

## Out of scope

- .NET (parked; MG-D7).
- MongoDB server-side metrics: platform concern.
- Connection-pool metrics (`db.client.connection.*`): promotion trigger in
  tasks.md; Node.js upstream's count is kept as is (design MG-D6).
- ODMs beyond what the upstream instrumentation covers through the driver.
- Demo and soak changes for `0.3.0`.
