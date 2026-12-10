# Tests — @staffops/otel-helper (Node.js)

How to run and extend the Node.js test suite. Audience: contributors changing
`nodejs/packages/`. Everything runs in Docker; no local Node.js is needed.

The suite has five layers:

| Layer | What it proves | Where |
|---|---|---|
| Unit tests | resolution rules, exporters, sampler, `/metrics`, logging, lifecycle, instrumentation, each opt-in package | `nodejs/packages/*/test/*.test.{cjs,mjs}` (`node:test`) |
| Parity fixture | Node.js resolves the shared inputs to the same outputs as Go and Python (ADR-008) | `parity/cases.json`, run by `nodejs/test/parity/runner.test.cjs` |
| Package checks | the published tarballs: `publint`, `attw` (type resolution under `node16`), the pack contents, an install next to the newest `@opentelemetry/api` the peer range admits | `npm run check`, `ci/check-pack.mjs`, `ci/api-range-install.sh` |
| Real services | the opt-in packages against PostgreSQL, MySQL and Redis containers, and the AWS SDK against an in-process fake endpoint | `testing/docker-compose.yml` (`sql-postgres`, `sql-mysql`, `redis-test`), `packages/otel-helper-aws/test/fixtures/aws-fake.cjs` |
| e2e smoke | real exports reach a real Collector over gRPC, HTTP with a path prefix, a per-signal endpoint and TLS | `testing/e2e/` (`node-smoke`) |

CI (`.github/workflows/ci.yml`) splits them across jobs: `node-test` runs the
unit tests, the parity fixture and the package checks on Node 22.15.0 (the
`engines` floor), 22, 24 and 26 with the database services;
`node-api-range` runs `ci/api-range-install.sh` once, on Node 24 (it needs
the npm registry); `e2e-smoke-node` runs the Collector smoke's Node rows on
Node 24 and 22.15.0 (`e2e-smoke` keeps Go and Python); `build-lib-node`
runs the release version tool's tests (`ci/version.test.mjs`), packs the six
tarballs, records their sha256 sums and runs `npm publish --dry-run` on the
versions not yet on npmjs. The
compose `node-tests` service below runs the first two jobs' steps in one
container. Coverage gates (c8, every
line of `dist/` and `esm/`): **≥ 90%** lines for the core and for `-sql` and
`-redis`, **99%** lines, branches, functions and statements for `-aws`,
`-pino` and `-winston`. The core's gate counts the parity runner's child
processes.

## Run everything

From the repository root:

```bash
docker compose -f testing/docker-compose.yml build fakeotlp-node   # once, and after fakeotlp changes
docker compose -f testing/docker-compose.yml run --rm node-tests
```

`node-tests` (`node:${NODE_VERSION:-24}-slim`) starts the fake OTLP receiver
(`fakeotlp-node`), PostgreSQL, MySQL and Redis, copies `nodejs/` out of the
read-only mount (without `node_modules`, `dist`, `coverage`), and runs:

```bash
for p in packages/*; do cmp /src/LICENSE "$p/LICENSE"; done   # every package ships the root LICENSE
npm ci --ignore-scripts
npm ls --all            # the installed tree is valid
npm run lint            # eslint
npm run build           # tsc → dist/ (CommonJS) + the esm/ wrappers
npm run typecheck       # including the type tests in packages/otel-helper/test/types
npm run check           # publint --strict + attw per package
node ci/check-pack.mjs  # every exports target, LICENSE, README.md and package.json in each tarball; no src/, test/ or *.map
npm test                # every package, with its coverage gate
sh ci/api-range-install.sh
```

`testing/verify.sh --only node` runs the same, rebuilding the receiver image
first, plus `node --check` on the e2e smoke program.

Stop the services afterwards (they keep no data: tmpfs only):

```bash
docker compose -f testing/docker-compose.yml stop fakeotlp-node sql-postgres sql-mysql redis-test
```

### Other Node.js versions

```bash
NODE_VERSION=22.15.0 docker compose -f testing/docker-compose.yml run --rm node-tests
NODE_VERSION=26      docker compose -f testing/docker-compose.yml run --rm node-tests
```

### Variables

| Variable | Default (compose) | Effect |
|---|---|---|
| `NODE_VERSION` | `24` | The `node:<version>-slim` image |
| `NODE_TESTS_OFFLINE` | _(unset)_ | `1` skips `ci/api-range-install.sh` (it needs the npm registry). CI always runs it |
| `SQL_TEST_POSTGRES`, `SQL_TEST_MYSQL` | the compose databases | Connection URLs of the `-sql` database tests (throwaway credentials) |
| `SQL_TEST_REQUIRE` | `1` | A missing database URL fails the suite instead of skipping |
| `REDIS_TEST_URL`, `REDIS_TEST_REQUIRE` | the compose Redis, `1` | The same for `-redis` |
| `MONGO_TEST_URL` (else `PARITY_MONGO_URI`), `MONGO_TEST_REQUIRE` (or `PARITY_REQUIRE_MONGO`) | _(unset)_ | The `-mongo` server tests: a replica set started with `--setParameter enableTestCommands=1` (failpoints; CI: `.github/actions/mongo`). Unset: they skip; the `-mongo` coverage gate then needs them, so run them where a replica set exists |
| `PARITY_MONGO_URI`, `PARITY_REQUIRE_MONGO` | _(unset)_ | The `mongo_command` parity cases (parity/README.md); without the URI they skip |

### Run a subset

```bash
docker compose -f testing/docker-compose.yml run --rm node-tests sh -ec '
  mkdir -p /work && tar -C /src/nodejs --exclude=node_modules --exclude=dist -cf - . | tar -C /work -xf -
  cd /work && npm ci --ignore-scripts && npm run build
  cd packages/otel-helper && node --test --test-name-pattern "shutdown" test/setup.test.cjs'
```

## Parity fixture

`test/parity/runner.test.cjs` (run by the core package's `npm test`) runs one
test per case in `parity/cases.json`, each in a fresh process
(`test/parity/driver.cjs`) so global OpenTelemetry state never leaks between
cases. Status `pass` must pass; `xfail:<task>` must fail on a behavior
mismatch; `skip:<reason>` is skipped. Node.js today: every case `pass` except
ten upstream gaps recorded in design D-JS14 —
`skip:no-upstream-rpc-metrics` (2, no gRPC RPC metrics, as Python),
`skip:no-upstream-node-http-opt-in-metrics` (3),
`skip:no-upstream-node-exemplar-filter` (3),
`skip:no-upstream-node-bin-padding` (1) and
`skip:no-upstream-resource-proto-key` (1), plus the two `scope_filter`
accepted differences (`skip:case-sensitive-languages`, `skip:python-only-variable`;
the 20 `scope_filter` cases with the code key pass since task SFT6, 2026-12-10), and
the two `mongo_command` accepted differences (`skip:no-upstream-node-exemplars`, and
`skip:mongo-helper-span-scope` on the .NET-only twin; the other 33 `mongo_command` cases
pass since task MT6, 2026-12-10, against `PARITY_MONGO_URI`, one at a time).
Never delete a case to make the
suite pass. The `export` cases need the fake receiver (`PARITY_REQUIRE_FAKEOTLP=1`
fails them instead of skipping); the Node.js legs reach it by DNS name
(`fakeotlp`, `fakeotlp-tls`) because Node 26 refuses an IP literal as the TLS
server name — see [testing/README.md](https://github.com/StaffOps/otel-libs/blob/main/testing/README.md).
Format and adapter rules: [parity/README.md](https://github.com/StaffOps/otel-libs/blob/main/parity/README.md).

D16 (2026-11-18, A46): `harness.cjs` knows the `http_server` input `response_status` and the snapshot
fields `server_span_error_type` / `client_span_error_type`; `driver.cjs` answers the status from the
express handler and adds FailedPrecondition and Internal to the grpc-js Echo service. The four cases
`http.server_5xx_error_type`, `grpc.client_failed_precondition_error_type`, `grpc.server_internal_error_type`, `grpc.server_not_found_no_error_type` pass on Node 22.15.0 (no receiver needed). Review round (2026-11-18): the negative cases
`http.server_4xx_no_error_type` and `grpc.server_ok_no_error_type` pass; a non-string `error.type` is reported as `<non-string:T>`;
`parseFixture` keeps a `response_status` number that is not an integer literal (`500.0`, `5e2`) as its
source text, so the schema rejects it (runner test `response_status is an integer literal from 200 to
599`); without `response_status` the handler calls `res.send('ok')` as before.

## e2e smoke against a real Collector

```bash
testing/e2e/smoke.sh
```

The script starts `otel/opentelemetry-collector-contrib` and runs the Go,
Python and Node.js smoke programs once per combination in
`testing/e2e/combos.sh`. The Node.js program (`testing/e2e/node-smoke/smoke.cjs`,
run by `run-node.sh` in the `node-smoke` service) emits the shared markers
(`e2e-smoke-span`, `e2e.smoke.runs`, `e2e-smoke-log`); 16 expectation rows per
language check each signal reached the expected receiver, no per-signal leak,
and that the log record carries the marker span's trace id. Output: one `OK` /
`MISS` / `LEAK` / `XFAIL` / `XPASS` line per expectation. One language on
another Node line, as the CI floor leg:

```bash
SMOKE_LANGS=node NODE_VERSION=22.15.0 testing/e2e/smoke.sh
```

The example apps run against the same Collector: see
[example/README.md](example/README.md).

## Test modules

### Core (`packages/otel-helper/test`)

| Module | Covers |
|---|---|
| `resolve.test.cjs` | resolver building blocks: trim set, booleans, `OTEL_RESOURCE_ATTRIBUTES`, log levels, code-option validation |
| `setup.test.cjs` | identity resolution, deprecations, diagnostics and the DiagLogger (forwarded SDK text: response bodies dropped, OTLP header values masked, end to end against a server echoing the headers in a 400/500 body); the lifecycle — rollback at every install step, foreign globals, `replaceGlobals`, re-setup, the shutdown deadline |
| `otlp.test.cjs` | endpoints, protocol, TLS settings, IPv6, host rules |
| `exporters.test.cjs` | exporter construction: env masking, headers, timeout and export deadline, compression, BSP/BLRP and limits, gRPC credentials, TLS files; the A31 wrapper; A51 — `grpcRedirectStatus` (grpc-js `UNKNOWN` + `Received HTTP status code <3xx>` only), the gRPC wrapper once per signal and status, and a real OTLP/gRPC exporter against an in-process HTTP/2 server answering `:status 307` (fails, one line, never the `Location`) |
| `signals.test.cjs` | `OTEL_{TRACES,METRICS,LOGS}_EXPORTER`, console exporters, `OTEL_SDK_DISABLED`, `OTEL_CONFIG_FILE`, the metric interval |
| `tracing.test.cjs` | sampler, health sampler, propagators, debug marker |
| `instrumentation.test.cjs` | http, undici, express and gRPC instrumentation, health exclusion, the gRPC status rule and the D16 gRPC `error.type` (fake spans and a real in-process grpc-js server: unary, client stream, server stream, bidi, deadline, cancel, code 17, handler and client errors without a code), the loaded-before-setup report, an instrumentation built before `setup()` with OTLP over gRPC and `http/protobuf` (A39), an opt-in factory built before the helper, express and grpc-js are required (all patched, one trace), the app's own instrumentation built first (each unpatched module reported once), no core build without a factory call or under a foreign API registry, `OTEL_SDK_DISABLED=true` leaving every instrumentation disabled, an inactive copy building nothing, a failed factory-time build that is silent and retried by `setup()`, a copy without a `package.json` version counted as seen, and the debug line when the detection is unavailable (A41; fixture `fixtures/instrumentation-first.cjs`); `fetch` spans without `http.request.method_original` when the method is unchanged (SM16) |
| `metrics.test.cjs` | the `/metrics` listener, `metricsHandler()` status table, unit suffixes, busy port |
| `exit.test.cjs` | the `beforeExit` flush of a process that ends on its own: exported once, no loop, no repeat after an app `shutdown()`, no stacking on re-setup, none after a failed setup or in a worker thread, removed by `reset()`, a failure reported |
| `logging.test.cjs` | `createLogger()`: OTel path vs stdout (with `trace_id`/`span_id` in a span context), levels, attribute conversion, the bridges' flushes |
| `forwarding.test.cjs` | the forwarding providers and propagator across re-setups |
| `cluster.test.cjs` | `cluster` workers: instance ids, the explicit-id warning, per-worker ports, re-fork on a slot, the flush of a worker the primary disconnects. Each run has a 20 s deadline that kills every worker and fails |
| `hooks.test.cjs` | the `/hooks` and `/register` entries, worker threads, the ESM-without-hooks warning |
| `opt-in.test.cjs` | `setup({ instrumentations })`, name conflicts, the `OTEL_SEMCONV_STABILITY_OPT_IN` HTTP warning |
| `api.test.cjs` | `getTracer`, `getMeter`, `startRootSpan` (settlement, root trace, the failure rule on the span) |
| `failure.test.cjs` | `withSpan`, `recordFailure` and `startRootSpan` failure rule (contract R11, design D15): ERROR without description, `error.type` and its override, no event, cancellation Unset (an `AbortError` caused by a `TimeoutError` is a failure), one correlated record per marked span (3 nested spans give 3 records), `recordFailure` always records and rejects `undefined`/`null`, `root` validation, unsampled and non-current spans, marking without a log pipeline, the OTLP record (event name, attributes, ids), stdout `trace_id`/`span_id` (A23 amendment) |
| `exception-detail.test.cjs` | task A37: HTTP, express and gRPC spans keep a type-only `exception` event and no description or `grpc.error_message`; server spans write one correlated record (sampled or not, none for a cancellation), client spans none — unit cases on SDK spans and real express, `node:http`, `fetch` and grpc-js; review round: records only for failed server spans (gRPC code table sampled and unsampled, NOT_FOUND none, express 404 none, a handled exception none), the deterministic `error.type` Task A68: gRPC handlers that throw on a real grpc-js server (the four shapes, a string, an `AbortError`, a callback or `end()` after the throw, a throw after the callback), sampled and not; a `node:http` listener that throws |
| `scope-filter.test.cjs` | specs/scope-filter (task SFT6), `disabledTracers`: the matcher (anchored, case-sensitive, code points, `*` across `/`, `?` one code point, brackets and regex characters literal, linear time, `undefined`/`null` names as `""`, the protected `StaffOps.OtelHelper.` prefix), item rules and validation (holes, non-strings, each index read once), the glob intersection; the disabled tracer (new span with the parent context, active or explicit, `root`, the API's `startActiveSpan` forms, calls that change nothing); the forwarder's `{delegate, matcher}` state (same delegate, new list); setup: no usable item, snapshot, Kiota-shaped spans with a real `fetch` and server (off: the client span's parent is a Kiota span; on: the caller), a tracer obtained before setup, re-setup with another list, a failed setup restoring the matcher, the INFO line and warnings once per setup, traces or SDK off silent (also with a foreign provider), a foreign provider, no environment variable, log ids, the explicit failure APIs (one record, parent ids, parent unmarked), undici listed (no record either way), the server record kept under a listed express, http or gRPC scope and for a throwing `node:http` listener or gRPC handler (owner ruling of 2026-12-10), the health-path limitation, a pattern on the former upstream SQL scope name |
| `url-query.test.cjs` | task A69, the 2048-byte bound on a recorded query: the text of before for every short query of a token set and around the limit, whole parameters only, 1 MB inputs under a CPU limit; a long query is taken off the URL and put back before the span starts; real `node:http` servers and clients and `fetch` with up to 1 MB; a bound that throws (the URL is put back, the request served, one diagnostics line, and since the A70 coordinator decision of 2026-12-09 the query recorded as `REDACTED`); `closedUrl` and `closedAttributes`. `instrumentation.test.cjs` A70: with the query redaction failing, `node:http`, `fetch` and the server answer and record no part of the query Task A71, the path: `boundPath` (fits, exactly 2048, one long segment, no leading `/`, the room for `/REDACTED`, two-, three- and four-byte characters, percent-encoded segments, twice the same, 1 MB and 10 MB under 0.5 s), `boundUrlPath` (query, fragment, `http.target`, a long authority without path, an ordinary URL), the start attributes (`url.full`, `url.path`, `http.target`, `http.url` cut, the query rule after it), a real server and `node:http` / `fetch` clients (the handler gets the whole path, the span name stays `GET`) Review 1: a `://` inside a path (M1); fail-closed `url.full`, `http.url`, `http.target`, `url.path` with bounded paths, an unreadable `url.path` (L1). |
| `text-bound.test.cjs` | task A71, failure texts: `cutText` at every length around 4096, a surrogate pair and a percent escape at the cut, a text already cut (also backed off), a scan cut, 100 cuts of 50 MB under 0.5 s; the A52 `safeText` never ends inside an escape and passes the record channel; `exceptionRecord` of a 1 MB error (body, `exception.message`, a stack that keeps its header and frames) and of an ordinary one (unchanged); `boundStack` (8 KiB of frames, a custom stack without the message, 5 MB under 2 s); `recordFailure` and `withSpan` records through the helper Review 1: `%%` and `%4%%` at the cut (L5); a 1 MB near-miss message in a 5 MB stack under 1 s and a message quoted far from the start (L4); an extension's 84 KB stack bounded at the record channel (L6). |
| `semconv145.test.cjs` | semantic conventions v1.45 (specs/semconv-v1.45 SV2–SV4, SM2, SM5): the opt-in table of Go, Python and .NET; gRPC on a real grpc-js server in the three `rpc` modes and the four streaming shapes, `rpc.status_code` on both spans and the failure record against the status the client received, the documented differences (deadline, cancel, serialization, a throwing handler); an application's own RPC span untouched; failures of the helper's rules contained and reported once; trailing metadata kept, with the `_patchServer` seam; a no-op span shared by an application's provider never modified (20 000 calls per wrapper); unsampled failures under a span of a second API copy or of an application's own class keep their record; the status is the handler's answer whatever the application wrote on the span; a refused duplicate registration; the renamed pool metric and the disabled-metrics patterns; the `traceparent` flags on the wire |
| `credentials.test.cjs` | credentials in the text of a Redis or AWS failure record: the vectors of Go and Python, the size and time bounds |
| `db.test.cjs`, `contrib.test.cjs` | the internal entries the opt-in packages share (including the D16 status-code hooks `exceptionStatusCode` / `pendingStatusCode`); SM14 (specs/semconv-v1.45 SV11): the registry re-scopes every child's tracer and meter provider to the package scope and version next to the provider `setup()` passes (the meter schema URL replaced only when the package declares one), the wrappers keep the options and are idempotent; `semconv145.test.cjs`: the `.max` → `.limit` drop rule keys on `StaffOps.OtelHelper.Sql`, not on instrumentation-pg's scope (an application's own pg metrics are matched by name) |
| `dual-load.test.cjs`, `esm-wrapper.test.mjs`, `state.test.cjs`, `version.test.cjs`, `diagnostics.test.cjs` | one implementation and one state for `require` and `import`, the ESM wrappers, the shared state, the version, the diagnostics sink and redaction; A70 `reportContained` (once per site and error type, type only, a hostile value, the bound, the reset, a throwing sink) |
| `types/` | type-level checks (`tsc`) of the public API |

### Opt-in packages

| Package | Modules |
|---|---|
| `-sql` | `sql.test.cjs` (no database: options, detection, statements, errors; the D16 code tables, the pg sanitized-message and mysql2 `_patchCallbackQuery` seam tests, the missing-seam WARN, the real instrumentations on stub drivers, real pg and mysql2 against a closed local port), `wire.test.cjs` (real pg and mysql2 against an in-process PostgreSQL wire stub and mysql2's own `createServer()`: SQLSTATE and MySQL error numbers on callback, promise, execute and pool queries and on connect, no database needed), `db.test.cjs` (real PostgreSQL and MySQL, including the D16 codes `22P02`, `42P01`, `23505`, `1062`, `1064` and the streaming `_OTHER`; the A36 records' stacks, pg's included), `duration.test.cjs` (SV8: `db.client.operation.duration` of both drivers on a fake meter — context, error labels, a shared no-op span, a lost point, a second copy of the API — and on real MySQL and PostgreSQL: points and spans per call form, labels compared with instrumentation-pg's, buckets, disabled-metrics patterns, 3000 queries of each driver with traces, metrics, the provider or the SDK off), `row-values.test.cjs` (real pg and mysql2 on in-process servers, no database: row values a converter rejects against malformed rows, later failures and lost connections; the check of pg's internals; the stack of pg's error on the A36 record of a failed query in the callback, config-callback and promise forms, and its text-free copy after a rejected row value (SM10 follow-up, 2026-12-10); mysql2 pool queries with several statements; Unix sockets), `sm15.test.cjs` (specs/semconv-v1.45 SV12, SM15: spans, records and points per call on real PostgreSQL and MySQL — pg `client.connect()`, client and pool queries on a new and a pooled connection, a failed statement, a refused client connect, `pool.query()` and `pool.connect(callback)`, an unknown database; mysql2 connection, `execute()`, pool and refused forms; an application's own `pg.connect` span; a refused `pool.query()` unsampled (one record, review L2); mysql2 pool queries that get no connection (Q17: one helper ERROR span, record and point, promise, callback and `execute()`, sampled and not; a pool that connects keeps the one upstream span; the application's `getConnection()` untraced); the pending connect span on a fake tracer: start time, parent, attributes, the one-failure-one-span rule, another pool failure, a failure after the end (reported, L3), a child whose span could not start (L1)), `package.test.cjs`, `esm.test.mjs` |
| `-redis` | `redis.test.cjs` (RESP fake; also the real factory with OTLP over gRPC: created inside `setup()`, A39, and before the helper, express and grpc-js are required, A41 — http, express, gRPC and Redis spans in one trace), `server.test.cjs` (real Redis; also one span per command issued before ioredis is `ready`), `records.test.cjs` (ADR-014, A52: failed calls, sampled and not, fake and real Redis; cluster clients of both libraries on two fakes, with redirects that are followed or run out, pipelines (also on a client that is closed before or while they wait), commands sent to every shard and no reachable node; `redis` 4, installed as the test-only alias `redis-4`; the report of a lost cluster seam; ioredis's own commands against the same ones of the application), `sm15.test.cjs` (SV12, SM15, real Redis: CLIENT spans and records per call of node-redis and ioredis — connect, success, WRONGTYPE, the server closing the connection, a refused connect or retried command; Q16: ioredis connection spans dropped after a successful command, exported with a failed first command, an explicit `connect()` kept, a wrong password exported at once; the per-client buffer of 16 and the replay on a fake tracer), `package.test.cjs`, `esm.test.mjs` |
| `-aws` | `aws.test.cjs` (no SDK), `sdk.test.cjs` (real `@aws-sdk/client-*` against the fake endpoint, the secrets sweep; every span under `StaffOps.OtelHelper.AWS`, SM14), `records.test.cjs` (ADR-014, A53: failed calls, sampled and not; a response body is in no record), `package.test.cjs`, `esm.test.mjs` |
| `-pino` | `pino.test.cjs` (real pino; OTLP records decoded from a local receiver), `package.test.cjs` (package contract), `esm.test.mjs` |
| `-winston` | `winston.test.cjs` (real winston; the same receiver), `package.test.cjs`, `esm.test.mjs` |
| `-mongo` | `helpers.test.cjs` (no server: the configured address, operation names and collections, bulk request types, failure codes and record texts, the version gate, the bounded cursor map), `patches.test.cjs` (no server: the patch points on driver-shaped fakes — one span per call, inner calls of bulks, client bulks and commit / abort without spans, attempt events, cursor ids and links, failures, records, cancellation, sensitive commands, the metric and its target option, copied contexts of ended calls, the patched `Connection.prototype.command`, contained helper failures), `instrumentation.test.cjs` (options, the shared instance, the patch targets per driver file and their unpatch, the version gate, scope and buckets), `server.test.cjs` (real replica set: a retried find, an ordered bulk with a duplicate key, a large `insertMany`, a client `bulkWrite`, a retried commit, a network error inside a bulk, `getMore`, `always_off` with the traces exporter `none`, cancellation and cleanup commands), `package.test.cjs`, `esm.test.mjs`. CI also runs the package's tests and the `mongo_command` parity cases on the newest patch of every supported driver minor (7.0 to 7.10, `ci/mongodb-minors.txt`), one `node-mongo` leg each |

## Writing tests

- Tests ship with the change and keep each package at or above its gate.
- Behavior that depends on process globals (the API registry, signal
  handlers, `cluster`, preloads) runs in a child process; in-process tests
  call `@staffops/otel-helper/testing` `reset()` between cases.
- Assert on public behavior — resolved values, emitted attributes, the
  diagnostics sink — not on private SDK fields. Where the helper must read a
  private field (the G1 rollback), the test names it, so an API bump fails
  loudly.
- Never wait on an event a real server can drop. Await `subscribe()` before
  publishing on another connection: Redis gives no order across connections,
  and a PUBLISH that arrives first is lost (2026-11-16: 19 of 500 against the
  compose-image Redis; it hung `server.test.cjs` until the 30-minute CI job
  timeout, sockets open, no output).
- Every test script runs `node --test --test-timeout=300000` (measured
  2026-11-16). On Node 22 the timeout bounds each test **file**: a file still
  running after 5 minutes fails as `not ok - test/<file>` (`test timed out
  after <ms>ms`) and its process is killed — with a 180 s value the old
  pub/sub race failed this way in 182 s instead of hanging. On Node 24 and 26
  it bounds each **test**: the test is named, but the file's process stays up
  while it holds open sockets or timers, so close clients in a `finally`; the
  CI test step's `timeout-minutes: 10` covers that case. 180 s was too short
  on Node 22: the parity runner file (`test/parity/runner.test.cjs`) took
  longer on a CPU-starved pod (50m request, four test pods in parallel). The
  slowest single test took 31 s in CI (Node 22.15.0).
- Wire behavior (endpoints, TLS, compression, timeouts) belongs in a parity
  `export` case, checked by the fake receiver.
- Never print a secret in a test's output; the AWS suite sweeps every
  attribute, event, status, diagnostic line and `/metrics` line for the fake
  credentials.
