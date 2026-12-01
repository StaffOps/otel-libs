# MongoDB instrumentation — tasks

**Status**: draft r3.1, 2026-11-30. Spec: [requirements](requirements.md),
[design](design.md). Contract row: A47. Versioning: ADR-017 (Accepted, owner 2026-11-30).
**Nothing here starts before `0.3.0` final** (owner ruling 2026-11-30),
except MT1 and MT2.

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
| MT1 | Adversarial review (`spec-refuter` + `observability`) of the spec set and ADR-017 | — | all | ◐ rounds 1 and 2 done 2026-11-30 (r2, r3 written; no blocking or high finding left); spot check of r3 pending |
| MT2 | Owner decisions: ADR-017 questions 1–4 (answered 2026-11-30: (d), Python minor `0.4.0`, Go mirrors the core version, `go/**` CI trigger with a release gate); design Q1–Q10 | MT1 | MG1 | ◐ ADR-017 answered 2026-11-30; design Q1–Q10 open |
| MT0 | Add the `MG` prefix to `tools/trace_matrix.py` `ID_PATTERN` and its tests, in the same change as the first package task (MT4–MT6), with `tools/trace-allow.txt` entries for the `MG` ids not yet cited, removed as tests cite them | MT2, `0.3.0` final | MG7 | ☐ |
| MT3 | Parity: `mongo_command` kind and cases (design MG-D8); Go runner inside `go/ext/otelmongo`, core runner reports the kind as an accepted skip; Python `python@sdk>=1.44` statuses, lower leg skip; .NET `skip:no-dotnet-mongo-package` recorded in `parity/README.md`; `mongo_command` schema in all four validators (Go, Python, Node.js, .NET); core Go runner skips the kind, ext runner applies the shared `go` status (duplicated core test helpers); .NET accepted-skip list `ParityHarness.cs:91`, its test `ParityTests.cs:307` and D-NET15 in `specs/dotnet-otel-helper/design.md` (parked .NET line, owner Q4); `PARITY_REQUIRE_MONGO`; MongoDB service (patch-pinned image) in the Go, Python latest and Node.js CI jobs; `failCommand` failpoints; language statuses `xfail:MT4`, `xfail:MT5`, `xfail:MT6` until each passes | MT0 | MG7 | ☐ |
| MT4 | Go `go/ext/otelmongo` (MG-D3): own `event.CommandMonitor`, `ClientOptions(uri)` and `NewMonitor(WithNext)`; name, keys, configured `server.address`, `network.peer.*`, `db.system` rule; `Failed` + `Succeeded` write-error parsing; server code via `errors.As(err, &driver.Error{})` (experimental `x/mongo/driver`, test pinned to the driver minor, owner Q1); `NewMonitor` without `WithServerAddress` sets no `server.*` (tested); record (Q7 decides synthesized error vs additive `internal/exclog`); query-text option + sensitive commands; metric; CI: ext loops, coverage gate for Go ext, govulncheck, `verify.sh` go-ext list (ADR-017 Consequences); tests incl. duplicate key on insert / insertMany / bulk write, unsampled; ≥ 90% | MT3 | MG1–MG6 | ☐ |
| MT5 | Python `[mongo]` (not in `all`) + `ext/mongo.py` (MG-D3): `instrument_mongo()` before client creation (warned when late, foreign instrumentation kept and warned), helper listener registered before contrib's, exactly once (listener skips recording spans); cancellation by listener `errtype` (`CancelledError`, `KeyboardInterrupt`, `SystemExit`) + pinned `errmsg` check, contrib status and `error.type` dropped; coverage: latest leg `.[dev,all,mongo]`, lower legs omit `ext/mongo.py` (owner Q10); rename in `request_hook`; strip legacy keys but `db.system` and both query-text keys; `codeName` → numeric code; cancellation `set_status` interception; recording path via hooks, unsampled / write-error path via the listener and contrib's pinned `_span_dict` (Q8); spike for the configured `server.address`; metric from `duration_micros`; sync and async client tests incl. duplicate key, unsampled, cancellation; ≥ 90% | MT3 | MG1–MG6 | ☐ |
| MT6 | Node.js `@staffops/otel-helper-mongo` (MG-D3): contrib 0.77.0 (re-check every cited line at that tag), `requireParentSpan: false`, serializer returning `undefined` by default, `enhancedDatabaseReporting` refused, driver-error capture (spike: `Connection.command` wrap vs `monitorCommands` events) as pending error, helper `responseHook` for write errors chaining the app's, rename for database-level commands, `db.system` legacy key, metric with its own clock; `ci/version.mjs` list and `verify-sums` six → seven, `check-pack.mjs` README; tests with `always_off` and traces exporter `none`; ≥ 90% | MT3 | MG1–MG6 | ☐ |
| MT7 | k8s01 validation (`dev-otel-libs`): single-node MongoDB, probe per language (find, duplicate-key insert, failpoint error, cancelled find, `maxTimeMS` timeout, sensitive command); assertions of design MG-D8 (Tempo, service graph per `db.namespace`, span metrics → `04-db-errors.json`, histogram, Loki via `db_system_name != ""`); observability reviewer scores per language; report in this spec | MT4, MT5, MT6 | MG7 | ☐ |
| MT8 | Docs (last): root README matrix, `CONSUMING.md`, per-language README/HOW-TO/TESTS, package READMEs, MkDocs library pages, known-gaps rows (Python `server.*` until solved, no Python driver-level stack, metric timing, .NET parked), CHANGELOG; release skill and `ci.yml` per ADR-017 | MT7 | MG7 | ☐ |
| MT10 | CI: add `go/**` tags to the `ci.yml` push trigger (today `v*`, `dotnet/v*`, `nodejs/v*`, `ci.yml:8`) with a release gate on a `go/ext/*` or `go/v*` tag — the Go and Go-ext tests, the ext coverage gate and the core-compatibility step for the tagged module, `PARITY_RELEASE` for the Go statuses — and update the release skill (ADR-017 owner ruling 4) | MT2, `0.3.0` final | MG1 | ☐ |
| MT9 | .NET (parked, MG-D7): reopen per its promotion trigger | promotion trigger | — | ☐ parked |

## Promotion triggers (deferred work)

- **MT9 .NET:** a .NET service needs MongoDB visibility.
- **Connection-pool metrics:** an incident where pool exhaustion or server
  selection time was not visible (the operation metric excludes them,
  MG-D6), or upstream instrumentations emit `db.client.connection.*` with
  stable keys.
- **Go contrib v2:** contrib tags the v2 module with MG2–MG6 behavior → swap
  the monitor for a wrapper (MG-D3 reversal).
- **Demo/soak coverage:** after the first release that ships MongoDB, decide
  on a demo MongoDB leg (separate demo-environment task).
