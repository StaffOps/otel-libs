# MongoDB instrumentation — design

**Status**: draft r3.1, 2026-11-30. Review rounds 1 and 2 (task MT1:
`spec-refuter`, `observability`) done 2026-11-30; round 2 left no
blocking or high finding. Requirements: [requirements.md](requirements.md).
Tasks: [tasks.md](tasks.md). Contract row: A47. Code after `0.3.0` final
(owner ruling 2026-11-30).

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

Upstream facts were read on 2026-11-30 at the tag or commit in each link;
review round 2 re-checks them. Abbreviations:

- **SC43** / **SC45** = `https://raw.githubusercontent.com/open-telemetry/semantic-conventions/v1.43.0/docs/db` / `…/v1.45.0/docs/db`
  (the helpers pin v1.43: schema URL `1.43.0`, `go/config_contract_test.go:37,805`, `python/staffops_otel_helper/setup.py:200`)
- **MS** = `https://raw.githubusercontent.com/mongodb/specifications/master/source/command-logging-and-monitoring/command-logging-and-monitoring.md`
- **GOV2** = `https://raw.githubusercontent.com/open-telemetry/opentelemetry-go-contrib/049bbbff335b296fc511be8a070f50fe7dbba0e7/instrumentation/go.mongodb.org/mongo-driver/v2/mongo/otelmongo`
- **GOV1** = `https://raw.githubusercontent.com/open-telemetry/opentelemetry-go-contrib/0c76f6137a2ceea80984d55e3de165924d823f71/instrumentation/go.mongodb.org/mongo-driver/mongo/otelmongo` (v0.72.0)
- **PY** = `https://raw.githubusercontent.com/open-telemetry/opentelemetry-python-contrib/v0.66b2/instrumentation/opentelemetry-instrumentation-pymongo/src/opentelemetry/instrumentation/pymongo`
- **PYM** = `https://raw.githubusercontent.com/mongodb/mongo-python-driver/4.20.2/pymongo`
- **NODE** = `https://raw.githubusercontent.com/open-telemetry/opentelemetry-js-contrib/instrumentation-mongodb-v0.78.0/packages/instrumentation-mongodb`
  (latest; the release on the core's `@opentelemetry/instrumentation ~0.300.0` line is **0.77.0** — MT6 re-checks every NODE line at 0.77.0)
- **CS** = `https://raw.githubusercontent.com/mongodb/mongo-csharp-driver/v3.14.1/src/MongoDB.Driver`

## Semantic conventions for MongoDB (reference)

| Item | Rule | Source |
|---|---|---|
| Stability | page and MongoDB span **Development**; the attributes used are Stable | SC43/mongodb.md:7,26 |
| Span | CLIENT; `db.system.name` MUST be `mongodb`, set at creation | SC43/mongodb.md:30-33 |
| Span name | `{db.query.summary}` if any, else `{db.operation.name} {target}`, target = collection > namespace > `server.address:server.port`; else `{target}`; else `{db.system.name}`. Example `findAndModify products` | SC43/database-spans.md:52-75; SC43/mongodb.md:115-121 |
| `db.collection.name`, `db.operation.name` | Required; operation = the command name | SC43/mongodb.md:41-48 |
| `db.namespace` | Cond. Required if available: database name | same |
| `db.response.status_code` | Cond. Required on failure with a code: the code number as a string; every MongoDB error code is an error | SC43/mongodb.md:44,53,55 |
| `error.type` | Cond. Required iff failed: SHOULD match `db.response.status_code`, else the canonical exception name, else `_OTHER` | SC43/mongodb.md:45,57 |
| `server.address` | v1.43: "Name of the database host", Recommended. **v1.45: the address in the client configuration** — seed list endpoints, `mongodb+srv://host` for DNS SRV, never credentials; not derived from the selected server | SC43/mongodb.md:48; SC45/mongodb.md:49,91-96; SC45/database-spans.md:82-152 |
| `server.port` | v1.43: Cond. Required off the default port. v1.45: only for a single configured endpoint with a non-default port; with several endpoints the ports go into `server.address` | SC43/mongodb.md:46,61; SC45/mongodb.md:47,64,66; SC45/database-spans.md:125-127 |
| `db.query.text`, `db.query.summary` | not in the MongoDB table; example leaves text unset. General: non-parameterized text not collected by default unless every literal is replaced by `?`; summary MAY be `{op} {collection}` for higher-level APIs | SC43/mongodb.md:115; SC43/database-spans.md:221-226,367-386,404-416 |
| Status | Unset on success; on error ERROR + `error.type`, description = message | SC43/../general/recording-errors.md:44-58 |
| `db.client.operation.duration` | Histogram, `s`, Stable, buckets `[0.001,…,10]`; attributes as MG6. The metrics page says the value SHOULD equal the span duration; the migration guide calls the metric required | SC43/database-metrics.md:61 ("recommended": the rule followed), :60-95; SC43/../non-normative/db-migration.md:141-145 (calls it required) |
| `db.client.connection.*` | Development | SC43/database-metrics.md:423-441 |
| Migration | `database`/`database/dup` covers instrumentations that emitted ≤ v1.24 keys | SC43/../non-normative/db-migration.md:12-34 |
| Command events | a reply with `ok: 1` and `writeErrors` / `writeConcernError` MUST produce a **succeeded** event; sensitive commands (`authenticate`, `saslStart`, `saslContinue`, `getnonce`, `createUser`, `updateUser`, `copydbgetnonce`, `copydbsaslstart`, `copydb`, `hello`/legacy hello with `speculativeAuthenticate`) have command and reply redacted | MS:74-76,131-166 |

## Upstream instrumentations (reference)

| | Go contrib v2 | Python pymongo 0.66b2 | Node.js instrumentation-mongodb | .NET MongoDB.Driver 3.14.1 (native) |
|---|---|---|---|---|
| Release | **no tag**: pseudo-version, `excluded-modules` (`versions.yaml:101-110` at 049bbbff); driver-v1 module tagged v0.72.0 | 0.63b0–0.66b2, one per SDK minor (PyPI) | 0.78.0 latest; 0.77.0 on `instrumentation ~0.300` | native since 3.7.0 (CSHARP-3124) |
| Driver range | mongo-driver v2.10.1 (`go 1.25`) | `pymongo >= 3.1, < 5.0` (PY/package.py:5) | `mongodb >=3.3.0 <8` (NODE/src/instrumentation.ts:110-126) | 3.7+ |
| Stable keys | yes, semconv v1.45 (GOV2/mongo.go:20-21,41-56) | from **0.65b0** via the opt-in variable (contrib CHANGELOG.md:202-204) | stable only since 0.74.0; variable ignored (NODE/CHANGELOG.md:71-77) | yes |
| Server | `network.peer.address/port`, no `server.*` | `server.*` / `net.peer.*` from the connection (selected node) (PY/__init__.py:171-181) | `server.*` from the connection (NODE/src/instrumentation.ts:937-946) | `server.*` |
| Span name | `<collection>.<command>` (GOV2/config.go:37-44) | `<database>.<command>`, span started **without attributes** via `start_span`, kept in private `self._span_dict` (PY/__init__.py:143-182,187) | `<op> <collection>` (NODE/src/instrumentation.ts:975-981) | operation span + child command span (CS/MongoTelemetry.cs:94,178) |
| Query text | off; when on, unsanitized (GOV2/mongo.go:159-164) | **always**: the command name when `capture_statement` is off, the raw document when on (PY/__init__.py:144,161-165,239-249) | **always**, default serializer replaces every value with `?`; `enhancedDatabaseReporting` = raw (NODE/src/instrumentation.ts:950-1004) | off (`QueryTextMaxLength=0`); on = unredacted |
| Failed command | `SetStatus(Error, err.Error())`, no event (GOV2/mongo.go:152-154) | `Status(ERROR, errmsg)`, `error.type=codeName` set **before** `failed_hook`, which runs only if the span is recording; no event (PY/__init__.py:216-238) | `setStatus(ERROR, error.message)` only (NODE/src/instrumentation.ts:1052-1056) | Error + `exception.*` attributes, `db.response.status_code`; Ok on success (CS/MongoTelemetry.cs:135,196,222) |
| Write error (`ok:1` + `writeErrors`) | succeeded path | `succeeded()` sets no status (PY/__init__.py:195-215) | ERROR only on an Error in the callback (NODE/src/instrumentation.ts:1046-1063) | `db.response.status_code` not set for write errors |
| Metrics | `db.client.operation.duration`, `error.type` = Go error type, no collection (GOV2/mongo.go:81-124,190-192) | none | `db.client.connection.count` (NODE/src/instrumentation.ts:73-91) | none |
| Other | — | listener copied into a client at construction (PYM/monitoring.py:1418-1427) | `requireParentSpan` default true (NODE/src/instrumentation.ts:55-57) | `TracingOptions.Disabled` |

No upstream meets MG2–MG6; each language needs a helper layer, as for SQL.

## MG-D1 — Versioning and release of the opt-in packages → [ADR-017](../decisions/ADR-017-ship-new-opt-ins-in-the-next-minor.md)

Delegated to ADR-017 (**Accepted**, owner 2026-11-30): option (d). Go
`go/ext/otelmongo` mirrors the core version and is tagged with a core
release; `go/**` tags gain a CI trigger with a release gate (task MT10);
Python `[mongo]` ships in a minor (`0.4.0`); Node.js `-mongo` joins the
lockstep set in the next minor. Its Consequences list the CI, `verify.sh`,
release-skill and Node.js tooling changes this package needs.

## MG-D2 — One span shape

**Choice.**

- **Name** (semconv fallback, SC43/database-spans.md:52-75):
  `{op} {collection}` → `{op} {namespace}` →
  `{op} {server.address:server.port}` → `{op}`; `mongodb` only without an operation. Python renames in
  `request_hook` with `span.update_name` (contrib's span carries no
  attributes at start); Node.js renames database-level commands in the
  wrapper; Go sets it in its monitor.
- **Stable keys**: `db.system.name`, `db.namespace`, `db.collection.name`,
  `db.operation.name`; `db.operation.batch.size` where the driver gives it.
- **Collection extraction**: the command document's first value when it is a
  string (`find: "orders"`); `getMore` → its `collection` field;
  `aggregate: 1` and other database-level commands → none.
- **Server**: adopt the **v1.45 value rule** while keeping the v1.43 keys
  and schema URL — `server.address` = the configured address (comma-joined
  seed endpoints, `mongodb+srv://host` for SRV, no credentials),
  `server.port` only for a single configured endpoint on a non-default port,
  the selected node in `network.peer.address` / `network.peer.port`
  (Opt-In/Recommended in v1.43 too), on **spans only** — never on the metric
  (semconv lists `network.peer.*` there as Recommended "if applicable"; it
  would bring back the per-node series this rule avoids). Go: from the URI
  given to `otelmongo.ClientOptions(uri, ...)`; `NewMonitor(...)` wired into
  the application's own options has no URI, so it takes an optional
  `WithServerAddress(uri)` and **without it sets no `server.address` /
  `server.port`** (the selected node stays in `network.peer.*`; a test covers
  both forms; owner Q2). Node.js: from the `MongoClient` options the
  instrumentation can reach (MT6 spike). Python: **mechanism open** — a
  process-wide listener does not see the client's seeds; MT5 spikes
  `instrument_mongo(client)` registration or the topology events; until it
  is solved Python uses the selected node (v1.43 reading) on **spans** as a
  recorded difference and **omits `server.*` from the metric** (no per-node
  series; the alternative, per-node series accepted, was not chosen).
- **Legacy keys**: `db.system=mongodb` only, by the contract rule "Database
  semconv opt-in" (present unless the variable holds `database` without
  `database/dup`). Python strips contrib's other legacy keys (`db.name`,
  `db.mongodb.collection`, `net.peer.*`, `db.statement`); Go and Node.js
  emit none of them. This is a **deliberate MongoDB choice, not the repo's
  SQL rule**: Go `ext/otelsql` also emits `db.name` (`go/ext/otelsql/sql.go:126-129`)
  and Python SQL emits the full legacy set in dup mode (contract design D1
  row "Database semconv opt-in", L-f). Reason: the MongoDB legacy keys are
  only reachable in Python and Node.js's `dbTracerProvider` supports only
  `db.system` and `db.statement` (`nodejs/packages/otel-helper/src/db.ts:103-149`);
  `db.system` is the one legacy key dashboards group by. Recorded
  difference from SQL; owner Q9 offers the full set instead.
- **No `db.query.summary`** (owner question Q6 offers `{op} {collection}`).
- **Parity scope**: identical for server-coded failures; client-side
  `error.type` values follow each language's D15 default and are
  language-specific (recorded).

**Justification.** The contract rules the opt-in variable for every DB
client (A25, A26, A30). Per-node `server.address` multiplies metric series
and moves the service-graph peer between nodes; the configured address is
what v1.45 clarifies and is stable per client. The name is what span-metrics
queries group by.

**Trade-offs.** Python's `server.*` differs until MT5 solves it. Adopting a
v1.45 value rule ahead of the v1.43 pin is a deliberate mix (keys unchanged).
The MongoDB page is Development.

**When it would be wrong.** The repo stays on v1.43 for a long time and a
consumer's dashboard expects the selected node in `server.address` (v1.43's
looser text); or semconv makes the MongoDB span Stable with other keys.

**Reversal action.** Switch `server.*` to the selected node (v1.43 reading)
in the three wrappers, drop `network.peer.*`, record a CHANGELOG migration
note; or follow a new semconv in all three at once.

**Alternatives.** Upstream output as is: rejected (three names, three key
sets). v1.43 per-node `server.address`: kept as the fallback (owner Q2).
Full legacy set in dup mode (Python contrib's): rejected for parity with Go,
Node.js and the repo's SQL rule.

## MG-D3 — Upstream choice per language

**Choice.**

- **Go**: the helper's own `event.CommandMonitor` for driver v2 in
  `go/ext/otelmongo`, only `go.opentelemetry.io/otel` APIs, no contrib
  dependency. Entry points: `otelmongo.ClientOptions(uri, ...)` (sets the
  monitor and knows the configured address) and `otelmongo.NewMonitor(...,
  WithNext(m))`, which **chains** an application monitor (`SetMonitor`
  replaces the previous one). Driver v1 unsupported (contrib's tagged v1
  module remains available, GOV1). Size: unmeasured.
- **Python**: contrib pymongo, extra
  `mongo = ["opentelemetry-instrumentation-pymongo>=0.65b0,<0.67b0"]`, **not
  in `all`** (the lower CI leg pins `opentelemetry-instrumentation==0.63b0`,
  `python/ci/lower.txt:8`); installing it resolves the SDK to ≥ 1.44
  (contrib `==` pins). Plus the helper's own `CommandListener` (metric,
  unsampled records, write errors). pymongo copies registered listeners into
  a client **at construction** (PYM/monitoring.py:1418-1427): `instrument_mongo()`
  must run before clients are created — requirement, documented, warned when
  detectable; it registers the helper's listener **before** contrib's
  (MG-D5: contrib pops its span first); a pymongo already instrumented by
  other code is kept and warned once (the `warn_foreign` pattern of `ext/sql`, contrib
  PY/__init__.py:294-315).
- **Node.js**: contrib instrumentation-mongodb **0.77.0** (the release on
  `@opentelemetry/instrumentation ~0.300.0`, the core's line,
  `nodejs/packages/otel-helper/package.json:156`), `requireParentSpan:
  false` (as `-redis`, `otel-helper-redis/src/internal/redis-instrumentation.ts:66`),
  the helper's serializer, `responseHook` and error capture (MG-D4, MG-D5).

**Justification.** Go's v2 contrib module is untagged (a library cannot pin a
pseudo-version of an excluded module) and lacks `server.*`, error codes and
sanitization. Python and Node.js upstreams are released; wrappers fix the
rest, as for SQL and Redis. The Go monitor is written from the driver's
`event` API and the semconv text, not from contrib's source
([`AGENTS.md`](../../AGENTS.md) principle 1, official APIs only).

**Trade-offs.** Go owns code contrib may later provide. Python runs two
listeners and depends on contrib internals (MG-D5). Node.js lags contrib
releases by the core's instrumentation line.

**When it would be wrong.** Go contrib tags v2 with MG2–MG6 behavior, or users
need driver v1.

**Reversal action.** Go: replace the monitor by a wrapper over tagged contrib
v2, same entry points, CHANGELOG notes attribute changes. Python/Node.js:
replace the upstream and port the wrapper.

**Alternatives.** Go contrib v1 (driver v1 only) or v2 pseudo-version:
rejected. Python own listener without contrib: possible fallback if the
private-dict pin (MG-D5) breaks; it would make the helper own the spans too.

## MG-D4 — Query text: none by default, redacted when enabled

**Choice.** By default **no** `db.query.text` and no `db.statement`:

- Python: the wrapper drops both keys (contrib always sets them, at least to
  the command name); contrib's `capture_statement` is never enabled.
- Node.js: the bound serializer returns `undefined` by default, so the key is
  not set; `enhancedDatabaseReporting` is refused (warned once).
- Go: the monitor sets none.

With the helper option (Go `WithQueryText()`, Python `query_text=True`,
Node.js `queryText: true`) the command document is recorded with every
scalar replaced by `?`, keys and nesting kept, without `lsid`, `$db`,
`$clusterTime`, `signature`, cut at a fixed limit (proposed 2 KiB, owner
Q3). **Sensitive commands** (MS:131-166) get no text and no failure detail
in any mode, in all three languages (Node.js contrib patches
`Connection.command`, below the driver's own redaction). Never on the metric.
Tests assert properties — no literal, keys kept, the four fields absent,
both keys absent by default — not byte equality.

**Justification.** semconv leaves MongoDB text unset (SC43/mongodb.md:115);
A25/ADR-014 keep values out of spans. Node.js Redis records redacted text by
default (`-redis` `sanitizedStatement`) because a Redis command line has a
fixed, short shape; a MongoDB document can be large and nested, and semconv
asks for no default text here.

**Trade-offs.** Less detail when debugging; redacted text still shows field
names (schema, not data).

**When it would be wrong.** Field names are sensitive for a consumer.

**Reversal action.** Remove the option (breaking for its users) or relax the
default after an owner ruling recorded here.

**Alternatives.** Upstream defaults: rejected (Python command name + raw on
opt-in; Go raw on opt-in). Redacted text by default: rejected (semconv).

## MG-D5 — Failure: ERROR without description, numeric code, write errors, cancellation

**Choice.**

1. **What is a failure**: a failed command event, **and** a succeeded reply
   with `ok: 1` carrying `writeErrors` or `writeConcernError` (MS:74-76) —
   duplicate key on `insert`, `insertMany`, bulk write. The first error's
   code is used.
2. **Span**: status ERROR, **empty description**; `db.response.status_code`
   = the code as a decimal string (`11000`); `error.type` = the same string;
   without a server code, `error.type` = the D15 default of the language
   (contract design D15 table: Go `semconv.ErrorType`/`%T`, Python
   `_db_status._qualified`, Node.js `name`/`constructor.name`), else
   `_OTHER`. Upstream values are **mapped**, not kept (Python contrib's
   `codeName` is overwritten); a value the application set is kept.
3. **Record** (ADR-014): one ERROR record in the span's context, body = the
   message, `exception.type`, `exception.message`, `exception.stacktrace`
   where the language has one, `db.system.name`, `db.response.status_code`,
   `error.type`, through the helper's DB channel (Go `internal/exclog`
   scope, Python `_failure.emit_exception_record`, Node.js core
   `internal/db` `exceptionRecords`), so the demo Loki selectors on
   `db_system_name != ""` find it. A duplicate-key message quotes the key
   value: it moves to the log, as ADR-014 accepts.
4. **Per language**:
   - **Go**: the monitor's `Failed` handles command failures; `Succeeded`
     parses `evt.Reply` for `writeErrors` / `writeConcernError`. The server
     code: `driver.Error` has **no** code-list method, only the exported field
     `Code int32` (mongo-go-driver v2.10.1 `x/mongo/driver/errors.go:275-283`),
     so the typed path is `errors.As(err, &driver.Error{})`, importing the
     **experimental** `x/mongo/driver` package (no compatibility promise;
     contrib leaves the code open, a comment citing GODRIVER-3690,
     GOV2/mongo.go:120-122). Risk recorded. A `go.mod` require is only a
     minimum (minimal version selection; `exclude` works only in the main
     module), so the helper **cannot cap** the driver a consumer builds with.
     The risk is caught by a test pinned to the driver minor in repo CI, and
     by a compile failure for consumers if `driver.Error.Code` disappears.
     Reversal: fall back to `error.type` = the D15 default and no
     `db.response.status_code` (owner Q1).
     `internal/exclog` records only a Go `error` (`go/internal/exclog/exclog.go:73-136`):
     for a write error the ext synthesizes an error value (type
     `otelmongo.WriteError`) or the core gains an additive API (core tag
     first, ADR-017) — owner Q7.
   - **Python**: two paths, **exactly once**:
     - *Recording spans*: the wrapper's `set_status` keeps the code and drops
       the description (A25 `_db_status`); `failed_hook` / `response_hook`
       set the codes and write the record with the contrib span current.
     - *Unsampled spans and write errors the hooks do not see*: the helper's
       own listener writes the record and never for a recording span (the
       hooks own those). It finds contrib's span in the **private
       `_span_dict`**, keyed by `(request_id, connection_id)`, or by plain
       `request_id` when `connection_id` is `None` (contrib
       `_get_span_dict_key`, PY/__init__.py ~259-265), pinned to the tested
       contrib versions (as A36 pinned `_otel_span`), with a fallback to a
       record without span ids and one diagnostics line if the attribute is
       missing. Contrib's `succeeded()` / `failed()` **pop** the span before
       ending it (PY/__init__.py ~204, ~220) and pymongo calls listeners in
       registration order, so `instrument_mongo()` registers the helper's
       listener **before** contrib's (it instruments contrib itself; a
       pymongo already instrumented by other code gets the fallback path and
       a warning).
     - The listener's failure dict has only `errmsg` and
       `errtype=__class__.__name__` (PYM/message.py:130-132): **no stack
       trace for driver-level failures** (recorded difference).
   - **Node.js**: contrib gives only `setStatus({ERROR, message})`; the
     core's `dbTracerProvider` gets a code only from a description, a
     recorded exception or a pending error (`nodejs/packages/otel-helper/src/db.ts:158-204`).
     The package captures the driver error itself — wrapping the
     `Connection.command` callback/promise as `-sql` does for mysql2, or the
     driver's `commandFailed`/`commandSucceeded` events (`monitorCommands`) —
     and passes it as the pending error; write errors through a
     helper-owned `responseHook` that chains the application's. MT6 picks
     one after a spike.
5. **Cancellation**: caller cancellation (Go `context.Canceled`, Node.js
   `AbortError`, Python `asyncio.CancelledError`, and on the sync client
   `KeyboardInterrupt` / `SystemExit`, which D15 counts as cancellation) →
   span Unset, no record, metric without `error.type`. A timeout (code 50
   `MaxTimeMSExpired`, context deadline) is a failure. Python: pymongo
   4.20.2 publishes a failed event on `CancelledError` with
   `errmsg` "operation interrupted by CancelledError"
   (PYM/asynchronous/command_runner.py:221-231, message at :226-228), and
   contrib then calls `set_status(ERROR, errmsg)`, `set_attribute(error.type,
   codeName or "UnknownError")`, then `failed_hook` (recording only)
   (PY/__init__.py:216-238). Discriminator: the listener's `errtype`
   (`CancelledError`, `KeyboardInterrupt`, `SystemExit`), with the `errmsg`
   prefix as a second check pinned by a test to the pymongo minor. The
   wrapper drops **both** contrib's status and its `error.type` for such a
   span; the helper's listener skips the record and leaves `error.type` off
   the metric.

**Justification.** semconv (SC43/mongodb.md:44-57); MS:74-76; A25 (server
text quotes values); D15 cancellation rule; numeric codes are bounded.

**Trade-offs.** Python depends on a private contrib attribute; `11000` is
less readable than `DuplicateKey`; write errors need parsing the reply.

**When it would be wrong.** semconv moves `error.type` to the code name, or
treats write errors in an `ok: 1` reply as success.

**Reversal action.** Switch the mapping to `codeName` / drop the write-error
rule in the three wrappers, with a migration note.

**Alternatives.** Upstream behavior: rejected (no parity, duplicate key
invisible).

## MG-D6 — `db.client.operation.duration` recorded by the helper

**Choice.** Every language records the histogram on the helper's
MeterProvider, sampled or not, with the semconv buckets and MG6 attributes
(`OTEL_HELPER_DISABLED_METRICS` can drop it). Timing source: Go the monitor's
`evt.Duration`; Python the listener's `duration_micros` (not contrib's span
times — recorded); Node.js the wrapper's own clock around the command
(recording or not). The command-monitoring view counts **each command**:
retries and `getMore` are separate observations, server selection and pool
checkout are **not** included (recorded gap; pool-metrics promotion
trigger). Node.js upstream's `db.client.connection.count` is kept (owner
Q5). Tests run with the `always_off` sampler and the traces exporter `none`.

**Justification.** Stable metric, recommended by the rule
(SC43/database-metrics.md:61; db-migration.md:141-145 calls it required); no upstream emits it with the right
attributes; gateway span metrics see only sampled spans.

**Trade-offs.** More series per (database, collection, command, server,
code); timing differs slightly from the span in Python.

**When it would be wrong.** Collection-per-tenant schemas make
`db.collection.name` unbounded: then an option drops it from the metric.

**Reversal action.** Stop recording or drop the attribute, CHANGELOG note.

**Alternatives.** Span metrics only (sampling bias): rejected.

## MG-D7 — .NET: parked, feasible on the native driver source

**Choice.** No .NET package now. When unparked: `StaffOps.OtelHelper.Mongo`
= `AddSource("MongoDB.Driver")` (≥ 3.7, CS/MongoTelemetry.cs:63-65) plus the
sanitizing processor: Ok → Unset; `exception.message`/`stacktrace`
attributes → correlated record; `error.type` from `db.response.status_code`;
the bare command-span name (`find`) renamed per MG-D2; non-semconv
`db.command.name` and the per-request keys `db.mongodb.lsid`,
`db.mongodb.txn_number`, `db.mongodb.cursor_id`,
`db.mongodb.driver_connection_id` dropped; write errors handled as MG-D5
(the driver sets no code for them); query text left off. The two-span shape
stays a recorded difference. The parity fixture gives .NET a recorded skip
(MG-D8).

**Justification.** The native source exists and is on when a listener is
attached; the .NET processor already rewrites DB spans (C14a).

**Trade-offs.** Two spans per operation; no metric upstream.

**When it would be wrong.** A .NET consumer needs MongoDB first.

**Reversal action.** Unpark MT9 and write the .NET section here.

**Alternatives.** Community `MongoDB.Driver.Core.Extensions.DiagnosticSources`
3.0.0: rejected, superseded by the native source.

## MG-D8 — Parity and validation

**Choice.**

- **Kind** `mongo_command` in `parity/cases.json`, against a real MongoDB
  (`MONGO_TEST_URI`; CI service image pinned to a patch tag, e.g.
  `mongo:8.0.<n>`), failures made deterministic with `failCommand`
  failpoints. Cases: `mongo.find_attributes` (name, keys, `db.system` per
  opt-in value), `mongo.command_error_status` (failpoint code, ERROR, empty
  description, code twice, one correlated record), `mongo.write_error_status`
  (duplicate key on insert), `mongo.query_text_redacted` (properties),
  `mongo.sensitive_command_blank`, `mongo.cancel_not_error`,
  `mongo.unsampled_record_and_metric`, `mongo.operation_duration_metric`.
- **Go runner**: not the core's `go/parity_test.go` (core CI runs in `go/`;
  a mongo kind there would make the core require `ext/otelmongo` and the
  driver, violating MG1 and creating a cycle). Instead a parity test inside
  `go/ext/otelmongo` that reads `../../../parity/cases.json` and runs only
  the `mongo_command` kind. Both runners share one `go` status per case, so
  the **core runner skips by kind** (a `mongo_command` case is never run
  there, whatever its status) and the ext runner applies the status. The Go
  matcher and harness are core `_test.go` files that another module cannot
  import, so the ext runner **duplicates** the parts it needs (or they move
  to a shared non-test package): a maintenance cost named in the trade-offs.
- **Validators**: every language's fixture validator rejects an unknown kind
  even when the case is skipped (Go `go/parity_test.go:8-9`, `validateCase`
  `go/parity_match_test.go:91`; likewise Python, Node.js and .NET), so the
  `mongo_command` schema is added to **all four** validators in MT3, .NET
  included.
- **Python**: the cases run on the **latest** leg only; statuses use the
  `python@sdk>=1.44` override (parity/README.md:122-124), plain `python`
  = `skip:mongo-extra-needs-sdk-1.44` for the lower leg.
- **.NET**: `skip:no-dotnet-mongo-package` — an accepted-difference skip;
  it must not be `xfail` (the .NET release gate fails on `xfail:*`). .NET
  accepted skips are a **hard-coded list in code**
  (`dotnet/StaffOps.OtelHelper.Tests/ParityHarness.cs:91`, tested in
  `ParityTests.cs:307`) and must be D-NET15 rows (`parity/README.md:286-293`),
  so MT3 changes that list, its test and `specs/dotnet-otel-helper/design.md`
  D-NET15 — code in the parked .NET line, done only as part of MT3 (owner
  Q4).
- **Python coverage gate**: CI installs `.[dev,all]` on every leg
  (`ci.yml:266`) with `--cov-fail-under=90` (`ci.yml:269-275`) and no omit,
  so an untested `ext/mongo.py` would lower coverage on the legs without the
  extra. The latest leg installs `.[dev,all,mongo]` (pymongo test-only in
  `dev`'s latest constraints); the lower legs omit `ext/mongo.py` from
  coverage (owner Q10 offers measuring the gate on the latest leg only).
- **Gate**: without the URI the cases skip at runtime; `PARITY_REQUIRE_MONGO`
  (set in CI, like `PARITY_REQUIRE_FAKEOTLP`, parity/README.md:166-168)
  turns a missing URI into a failure. `PARITY_RELEASE` still checks statuses
  only (parity/README.md:135-146).
- **k8s01** (MT7, `dev-otel-libs`): single-node MongoDB, a probe per
  language. Assertions: Tempo span shape; service graph gets a database node
  per `db.namespace` (`admin` included for admin commands; demo design
  `specs/demo-environment/design.md:189-193`); span metrics by
  `db_system_name` feed `dashboards/demo/04-db-errors.json`; the
  `db_client_operation_duration` histogram; Loki records found by the
  dashboards' selector `db_system_name != ""` (`00-start.json`,
  `04-db-errors.json`; .NET uses scope `StaffOps.OtelHelper.Database`);
  observability reviewer scores per language. No demo or soak change for
  `0.3.0`.

**Justification.** The fixture is the parity mechanism (ADR-008); a fake wire
server would not exercise Node.js contrib, which patches driver internals.

**Trade-offs.** A MongoDB container per job (time unmeasured); a separate Go
runner that duplicates core test helpers; four validators and the .NET
harness list change for a kind only three languages run.

**When it would be wrong.** CI time becomes a problem: one shared mongo job.

**Reversal action.** Replace the kind by per-language integration tests and
record parity by review.

**Alternatives.** Synthetic events: unit tests only (Node.js cannot).

## Backend impact (reference)

A service gains: a `database` service-graph edge per `db.namespace`; span
metrics series with `db_system_name="mongodb"`; a
`db_client_operation_duration` histogram; ERROR log records with
`db_system_name`. Dashboards in `dashboards/demo/` pick these up without
change for Go, Python and Node.js (selectors on `db_system_name`).

## Owner questions

- **Q1** Go: own command monitor for driver v2, no driver v1; server codes
  via `errors.As` on the experimental `x/mongo/driver` `driver.Error.Code`
  (no cap possible: caught by a pinned test in repo CI and a compile failure
  for consumers; fallback = D15 `error.type`, no status code) — accept?
- **Q2** `server.address` = configured address (v1.45 value rule on v1.43
  keys); Go `NewMonitor` without `WithServerAddress` sets none; Python on the
  selected node until MT5 solves it — or keep the v1.43 per-node reading
  everywhere?
- **Q3** Query-text opt-in with redaction and a 2 KiB cap — or none at all?
- **Q4** A MongoDB container in each language's CI job; a Go parity runner
  inside `ext/otelmongo` that duplicates core test helpers; the `mongo_command`
  schema in all four validators; the .NET accepted-skip list and D-NET15
  changed in the parked .NET line — accept?
- **Q5** Node.js upstream `db.client.connection.count`: keep (recorded) or
  drop?
- **Q6** `db.query.summary = {op} {collection}` (semconv suggestion for
  higher-level APIs; the .NET driver sets it) — set it, or none?
- **Q7** Go write errors: synthesized error inside the ext, or an additive
  `internal/exclog` API (needs a core tag first)?
- **Q8** Python: depend on contrib's private `_span_dict` (pinned, listener
  registered before contrib's, fallback without ids) for unsampled and
  write-error records, or let the helper start the spans itself?
- **Q9** Legacy keys: `db.system` only (a deliberate difference from the SQL
  rule) — or the full legacy set in dup mode as Python SQL does?
- **Q10** Python coverage: omit `ext/mongo.py` on the lower legs, or measure
  the 90 % gate on the latest leg only?
