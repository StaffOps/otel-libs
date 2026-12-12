# Tests — otelhelper (Go)

Unit tests plus the shared parity fixture (`parity_test.go` runs every case of
[`parity/cases.json`](https://github.com/StaffOps/otel-libs/blob/main/parity/README.md),
[ADR-008](https://github.com/StaffOps/otel-libs/blob/main/specs/decisions/ADR-008-shared-parity-fixture.md)).
Coverage gate: **≥ 90 %** line coverage, including the parity child processes
(`PARITY_GOCOVERDIR`, merged into the profile). Everything runs in Docker; no
local Go toolchain is needed.

## Unit + parity (the CI gate)

From the repo root:

```bash
docker compose -f testing/docker-compose.yml run --rm go-tests
docker compose -f testing/docker-compose.yml stop fakeotlp-go   # when done
```

This starts `fakeotlp-go` (a fake OTLP receiver on `127.0.0.2`, `127.0.0.3`
and `[::1]`, see [`testing/README.md`](https://github.com/StaffOps/otel-libs/blob/main/testing/README.md))
and runs, in its network namespace, on `golang:1.26`:

```bash
go test -race -count=1 ./... -coverprofile=/tmp/coverage.out -covermode=atomic
# + parity child coverage merged, then:
go tool cover -func=/tmp/coverage.out | tail -1
```

`PARITY_REQUIRE_FAKEOTLP=1` is set, so receiver-dependent `export` cases fail
instead of skipping. The suite and the Python one have separate receivers and
can run at the same time; two Go runs at once need separate compose projects.

### Without the receiver

Quick run of the unit tests only (the parity `export` cases skip). From the
repository root — the whole repo is mounted because the parity tests read
`../parity/cases.json`:

```bash
docker run --rm -v "$(pwd):/src:ro" -w /src/go golang:1.26 go test ./...
```

### One test or one parity case

```bash
docker compose -f testing/docker-compose.yml run --rm go-tests \
  go test -race -count=1 -run 'TestParity/export.http_path_prefix' .
docker compose -f testing/docker-compose.yml run --rm go-tests \
  go test -race -count=1 -run 'TestHealthSampler' -v .
```

Parity case ids, the `pass` / `xfail:<task>` / `skip:<task>` statuses and the
case format are documented in `parity/README.md`. Never delete a case to make
CI green.

## Ext modules

Each `ext/*` module has its own `go.mod` and tests (no network: in-memory
SQLite and a fake `database/sql` driver, `miniredis`, an SQS client on a stub
HTTP transport). `ext/otelsql/mysqltest` is the exception, below:

```bash
docker run --rm -v "$(pwd)/go:/src:ro" -w /src golang:1.26 sh -c '
  for d in ext/otelaws ext/otelredis ext/otelsql; do
    (cd "$d" && go vet ./... && go test -race ./...) || exit 1
  done'
```

`ext/otelsql/mysqltest` tests `ext/otelsql` against real MySQL, PostgreSQL and
SQLite. It is a module of its own, never released, so that the drivers stay out
of `ext/otelsql/go.mod` (go-sql-driver/mysql is MPL-2.0 and approved for tests
only). The `go-tests` service runs it, with the databases it starts; stop them
afterwards:

```bash
docker compose -f testing/docker-compose.yml run --rm go-tests
docker compose -f testing/docker-compose.yml stop fakeotlp-go redis-test sql-mysql sql-postgres
```

`SQL_TEST_MYSQL` and `SQL_TEST_POSTGRES` name the servers; without one its tests
are skipped, or fail with `SQL_TEST_REQUIRE=1`.

`ext/otelmongo` (specs/mongodb-instrumentation MT4) runs its unit tests without a
server; its server tests and the `mongo_command` parity cases (`TestMongoParity`,
the Go runner of that kind: the core runner validates and skips it) need a
single-member replica set started with `--setParameter enableTestCommands=1`, named
by `PARITY_MONGO_URI` (one host on port 27017; `PARITY_REQUIRE_MONGO=1` turns a
missing URI into a failure, as in CI, which starts it with `.github/actions/mongo`):

```bash
docker run -d --name mongo -p 27017:27017 mongo:8.0.40 \
  mongod --replSet rs0 --bind_ip_all --setParameter enableTestCommands=1
docker exec mongo mongosh --quiet --eval \
  'rs.initiate({_id: "rs0", members: [{_id: 0, host: "127.0.0.1:27017"}]})'
docker run --rm --network host -v "$(pwd)/go:/src:ro" -w /src/ext/otelmongo \
  -e PARITY_MONGO_URI='mongodb://127.0.0.1:27017/?replicaSet=rs0' -e PARITY_REQUIRE_MONGO=1 \
  golang:1.26 sh -c 'go vet ./... && go test -count=1 -coverprofile=/tmp/c.out ./... && go tool cover -func=/tmp/c.out | tail -1'
docker rm -f mongo
```

The CI gate is 90 % for this module (the cases run one at a time: the server has one
`failCommand` failpoint, which each case scopes to its own `appName`).

## Examples (build + vet)

```bash
docker run --rm -v "$(pwd)/go:/src:ro" -w /src/example golang:1.26 sh -c '
  for d in go-api go-backend go-process go-custom-signals; do
    (cd "$d" && go vet ./... && go build -o /dev/null .) || exit 1
  done'
```

Running them against a real Collector, with the expected output, is in
[example/README.md](example/README.md).

## End-to-end smoke (real Collector)

```bash
testing/e2e/smoke.sh
```

Starts `otel/opentelemetry-collector-contrib` (profile `e2e`) and runs the Go
smoke program (`testing/e2e/go-smoke`) once per combination: gRPC;
http/protobuf with an `/otlp` path prefix; a per-signal traces endpoint; TLS
with a generated CA. Each span, metric and log must reach the expected
receiver with the combination's `service.name` (the per-signal traces must
*not* reach the default receiver). Output: one `OK` / `MISS` / `LEAK` /
`XFAIL` / `XPASS` line per expectation; non-zero exit on any failure. Stop the
Collector afterwards:

```bash
docker compose -f testing/docker-compose.yml --profile e2e stop collector
```

## Test files

| File | Covers |
|------|--------|
| `config_contract_test.go` | 0.3.0 resolution contract: service name / environment precedence, `service.instance.id`, per-signal "OTLP configured", endpoint shims, TLS conflicts, timeout / compression / header parsing, env warnings vs code errors, redaction |
| `endpoint_parse_test.go` | A17 endpoint rulings: RFC 3986 split, port range and leading zeros, host characters, IDN punycode, `<unparseable URL>` rendering, `@` in the path (name-only warning), empty query/fragment |
| `a18_test.go` | A18 rulings: TLS files (per-signal then generic, client pair → server authentication), export deadline (BSP/BLRP/reader timeout variables not honored), code timeout bound, header bytes, value-length limit 0, batch size above queue size |
| `a19_test.go` | A19 rulings: `OTEL_HELPER_DISABLED_SIGNALS` vs a set standard variable and `WithMetricExporters`, unknown entries warned once, `WithDisabledSignals` normalization, interval grammar / clamp / code bound, `OTEL_CONFIG_FILE` and `OTEL_EXPERIMENTAL_CONFIG_FILE`, echoed-value truncation |
| `otlp_protocol_test.go` | Protocol selection (code > per-signal > generic env > port-4318 inference > grpc) for every signal |
| `options_test.go`, `coverage_test.go` | `With*` options, validation errors naming the option |
| `sampler_test.go` | Sampler precedence (code ratio > `OTEL_TRACES_SAMPLER`/`_ARG` > `OTEL_HELPER_SAMPLE_RATIO` > `parentbased_always_on`), unknown/unsupported names, `_ARG` grammar |
| `health_test.go` | Health sampler: default paths, normalization, `WithHealthPaths`, remote parents, gRPC health service, client-side filters |
| `tracing_test.go`, `signal_integration_test.go` | Spans exported with the configured resource, `StartRootSpan`, debug marker on entry spans only |
| `metrics_contract_test.go` | `OTEL_METRICS_EXPORTER` / `WithMetricExporters` table, export interval, dual OTLP + Prometheus, mounted handler, listener |
| `metrics_status_test.go` | `MetricsHandler()` status: 503 before/after, 200 empty when Prometheus is off |
| `logging_test.go` | Per-record handler switch (before `Setup`, bridge, after `Shutdown`), stdout JSON shape, `exception`, levels |
| `logging_spanctx_test.go` | Stdout `trace_id` / `span_id` for records in a span context: placement after `msg` / `logger`, attributes of either name dropped, held-back `With` ids, `WithGroup` replay, none without a span (A23 amendment, A45) |
| `failure_test.go` | `WithSpan` / `RecordFailure` (R11, design D15): ERROR without description + `error.type`, no event, one record per span with its ids, the three attributes and `logger` otel-helper (stdout and bridge), Unset on success and cancellation (`context.Canceled`, gRPC `Canceled`, `%w`, `http.ErrAbortHandler` panic), deadline and `errors.Join(own, ctx.Err())` = failure, override (an empty one does not hide a deeper one), 3 nested spans = 3 records, `%w` layers, new roots, panics (slice, `error`, nil), `Goexit`, uncomparable values, typed-nil `ErrorType()`, bounded chain walks, nil tracer, level-disabled record, stdout write error reported once, errgroup fan-out under `-race`, `exception.stacktrace` without the leading helper frames (first frame = the caller, also for `RecordFailure` inside a `WithSpan` fn; for a panic with a slice or an `error`, and in both layers of a nested panic, `panic(...)` then the panic site), `trimHelperFrames` table (no helper frames, header only, a later `WithSpan` kept, a frame without its file line, nested re-panics, `created by` trailer), a text of helper frames only kept, the 12 KiB cap cut in the middle on the real 100-frame shape (innermost and outermost frames, `created by` kept, one marker), the runtime marker kept on a short stack, the package prefix |
| `lifecycle_test.go` | Failed `Setup` rollback, idempotent/concurrent `Shutdown`, `Setup` after `Shutdown` |
| `deprecation_test.go`, `extra_test.go` | Deprecated variables warn once; `OTEL_HELPER_EXTRA_INSTRUMENTATION` warns and has no effect |
| `diag_channel_test.go` | Source scan: helper diagnostics only through the stderr diag logger |
| `middleware_test.go`, `otelhelper_test.go` | HTTP/gRPC wrappers, span names, `GetTracer` / `GetMeter` defaults |
| `a67_test.go` | A67, which provider starts an HTTP span. Client: remote parent, context-only local parent, no-op span under an SDK span, sampled and unsampled SDK parent of a second provider, no parent, traces disabled (kind, parent, `traceparent` sent). Server: context-only and second-provider parents with and without a `traceparent` header, the SDK span, context values and baggage in the handler, `SpanContext` unchanged with a no-op global, health path still dropped, parsed `MultipartForm` handed back. Both: a wrapped non-comparable provider keeps its spans whatever the global one is, an unsampled propagated parent exports nothing and sends `-00` |
| `semconv145_test.go` | specs/semconv-v1.45 (SM2, SM3, SM17). **No query value in telemetry:** raw request lines on a real server (the ten names, bare and padded tokens, `;`, `?`, malformed and double escapes, absolute-form targets, `http/dup`), sampled and not, with and without a `traceparent`; every text given to a sampler, a processor, a metric point, the OTel error handler and the diagnostics is searched. The documented exception: the text of a panic. **Size:** `url.query` at most 2048 bytes, cut between parts; 1 MB of `&`, `a&` and `a=1&` through a real server, `Setup` and an OTLP/gRPC receiver with the 4 MiB limit, with 20 neighbouring spans delivered. Also: what an application's own otelhttp handler still exports; start options kept; `io.Copy` status, size and `error.type`; the opt-in metrics order (one process per case, handlers built before and after `Setup`, a variable inherited from a parent helper) and repeated `Setup`, the marker entries ignored by otelhttp; the lines for removed switches; default runtime metrics and `go.memory.used` labels; `rpc.status_code` and 41 boundaries on RPC metrics; schema merge; `errors.Join` of one error; `TracerProvider.Shutdown` with a blocked processor, and the helper's `Shutdown`: queued spans exported despite it, spans ending during it, an ended context, a second call, the errors of either step or both |
| `a68_test.go` | A68, a panicking HTTP handler: for an error, a string, a struct, an error with `ErrorType()`, a 200 or 503 sent before, `http.ErrAbortHandler` (also wrapped, also after a 502) and a cancellation, sampled and not: the type-only event, status, `error.type`, one record or none with its attributes and a stack from the panic on, the same value for the caller; one record per span through `WithSpan` and two handlers; a `RecordFailure` before; `runtime.Goexit`; no-op tracing; a span that panics itself; a real server (net/http's log, recovery middleware, `ReadFrom`, `Flush`, `Hijack`); gRPC with a recovery interceptor |
| `a51_test.go` | A51, an HTTP/2 `3xx` on OTLP/gRPC (an in-process h2c server answering `:status 307` with a token-carrying `Location`, as fakeotlp does): every signal, both compressions — the export fails, one request per export, one ERROR line per signal and status, never the `Location`; a 404 writes no line; `grpcRedirectStatus` against grpc-go's status texts (`Unavailable`, a 503, a 200, a server's own text); the interceptor returns the error as is |
| `a70_test.go` | A70, contained helper failures: one WARN per site and type (`error_type` only, never the text), a distinct line for another type at the same site, at most `containedMax` pairs then one overflow line, the `exclog.Contained` hook set by the core. Also `internal/exclog/exclog_test.go` (a panicking `WithMessage` / `WithErrorAttributes` callback goes through `Contained`, a panicking or nil hook is silent) and `ext/otelsql/d16_test.go` (a panic while reading the code: one line, type only, bounded) |
| `a69_test.go` | A69, the 2048-byte bound: whole parameters only, every length around the limit, a second pass, 1 MB inputs under a time limit, fragments; a reverse proxy that forwards 1 MB of `sig=&` (also behind a raw `#`) with a neighbour span through a 4 MiB OTLP/gRPC receiver |
| `a71_test.go`, `ext/otelredis/a71_test.go` | A71. **Texts:** `cutText` at every length around 4096 bytes, a two- and a four-byte character and a percent escape at the cut, a text already cut (also backed off), a second pass, 100 cuts of 64 MB under 50 ms; a 1 MB text through `WithSpan`, `RecordFailure`, a panicking handler and an instrumentation record (4096 bytes + marker, stack ≤ 12 KiB); the Redis text never cut inside an escape. **Paths:** `boundPath` (fits, exactly 2048, one long segment, no leading `/`, the room for `/REDACTED`, multi-byte and percent-encoded segments, twice the same, 1 MB under 50 ms), `redactURLQuery` with a cut path next to a redacted query and a fragment, a long authority without path; real server (`url.path` cut, `url.query` and span name `GET /files/{rest...}` and the metric's `http.route` unchanged) and client (`url.full`). **Panic point:** sampled and unsampled, two requests each: one point per request on otelhttp's scope, `error.type` (the type, a 503 sent, `RecordFailure` first, a Labeler value first), `http.response.status_code` only when sent, route, method, scheme, protocol; none for `http.ErrAbortHandler` and a cancellation; span named by the route; a panic after a 503 and a 503 that returns share one data point; `Goexit` (no point, span named); no pattern (no route, span `GET`); a handler without the instrument records nothing Review 1: the percent back-off repeats (`%%`, `%4%%`, `%41%4`, also in the Redis text); a `://` inside a path is no scheme (absolute and relative values). |
| `httpclient_test.go`, `a30_test.go` | A56 / A58 on otelhttp's own rules: client span name per method, `error.type` per status on span and metric, client Labeler (status code wins, late attributes kept, never modified), `CloseIdleConnections`; the HTTP opt-in metrics switch and its view |
| `exception_detail_test.go` | A37 (ADR-014 decision 4): otelgrpc CLIENT and SERVER spans carry no status description for INTERNAL, a plain error, FAILED_PRECONDITION, NOT_FOUND, code 99 and OK while the code, `rpc.status_code` (and no `rpc.response.status_code`) and the caller's full status stay; the application's own `SetStatus` on the RPC span is kept when the RPC ends OK and replaced (empty) when it fails with INTERNAL; a bidi stream; `withoutStatusMessage` copies only an End with a message and leaves the original. `urlredact_test.go` adds a failing dial with a presigned URL: ERROR without a description, no credential anywhere on the span (ruling R3) |
| `errortype_test.go` | D16 / R12 (A40, A46): HTTP server `error.type` on span and metric for 500 / 503 / 600 / 999, none for 200 / 404 / 499 / nothing written, implicit 200 on `Write` and on `Flush`, first `WriteHeader` wins, 1xx ignored but 101 counted, `http.response.status_code` agreement; metric `error.type=503` for an inbound `traceparent …-00` and a health path whose span is dropped; `RecordFailure` + 500 keeps the application value on span and metric (also over a Labeler value); a Labeler `app_value` + 500 gives the metric `app_value` with one Labeler entry; `Flusher` / `Hijacker` preserved and not added; a panicking handler gets none; non-SDK spans untouched; gRPC name table; bufconn client/server spans for FAILED_PRECONDITION, ALREADY_EXISTS, INTERNAL, NOT_FOUND, OK, code 99, a plain error (UNKNOWN), a preset server value kept, one failing bidi stream, a filtered health call leaving the caller's span alone, and one made inside a server handler that then returns OK leaving the server span without `error.type` (fix round 1); `RecordFailure` + 500 on an unsampled request (`-00`, health path) gives the metric the application value; a failing `WithSpan` child + 500 gives `500` sampled and unsampled; a mux inside the handler keeps the route on span and metric; fix round 2: traces off (no-op TracerProvider) with an inbound sampled `traceparent` gives `500` for `RecordFailure` and for a failing child, and a parsed `MultipartForm` is handed back |
| `internal/paritytest/` | The fixture loader, format validator, expectation matcher and status helpers, moved out of `parity_match_test.go` (MT4, design MG-D8, owner Q4) so that `ext/otelmongo`'s runner shares them; `paritytest_test.go` holds the schema, matcher, release-gate and response-status tests that moved with them, plus the loader errors, a malformed case and the matcher and validator branches the fixture does not reach (the package counts in the core coverage gate) |
| `ext/otelmongo/parity_test.go` | `TestMongoParity`: the `mongo_command` cases with the shared `go` status (strict xfail), against `PARITY_MONGO_URI`, in the order of `parity/README.md` (seed with an uninstrumented client, failpoint with the case's `appName`, `Setup` with the case's env, the scenario under `parity-parent`, the snapshot: spans in start order with cursor ids numbered, records from the stdout JSON channel, the metric from a manual reader) |
| `ext/otelmongo/unit_test.go` | No server: the configured address (single, default and other port, IPv6, socket, sorted lists of at most five with ports, SRV, R8 errors that never quote the string), `Connect` errors and a lazy client (a ping with no server: an ERROR span without a code, the application's monitor kept), span name fallbacks and keys, the legacy key rule, `classify` and the MG-D5 code order (bulk lowest index, write-concern, client bulk map key, top-level, `[0]`), the D15 type fallbacks, `runCommand` names and sensitive commands, bulk names; synthetic driver events: the attempt event and the final peer, the bulk `txnNumber` retry rule, a coded failure (status, type-only event, one record in the span's context under the package scope, the metric point with the codes and the operation span's exemplar), a sensitive failure without text, cancellation / `ErrNoDocuments` / a client error, unsampled (record and point, no exemplar), `WithoutMetricTarget`, the monitor chain and its panic guard, cursor and change-stream spans (backdated, cursor id, links, resume, retry, `All`, the span of a call that failed before any command), transactions (abort Unset, commit retried, a commit ended by the next command) |
| `ext/otelmongo/integration_test.go` | Against the replica set: every wrapper method once (span names, CLIENT, scope, no cleanup span, the three duplicate-key failures, the `FindOne` miss not ERROR, `getMore` links), transactions (`UseSession`, `WithTransaction` with its INTERNAL span parenting the inserts and the commit, a failed callback's abort, explicit commit / abort, a commit without a transaction, `EndSession` aborting); without a server, a `WithDisabledTracers` pattern on `StaffOps.OtelHelper.*` keeps the spans |
| `ext/otelmongo/reflect_test.go` | The completeness test (owner Q15): each wrapper's method set equals its driver type's (plus `Unwrap`), and no wrapper method returns a command-sending driver type except `Unwrap` and `Database.GridFSBucket`; `Version` equals the core version `go.mod` requires |
| `parity_test.go`, `parity_match_test.go` | Parity fixture runner (the helpers are in `internal/paritytest` since MT4). D16 (2026-11-18, A46): the `http_server` input `response_status`, the snapshot fields `server_span_error_type` / `client_span_error_type` (`paritySpanErrorType`) and the bufconn handler's FailedPrecondition and Internal methods; the four cases `http.server_5xx_error_type`, `grpc.client_failed_precondition_error_type`, `grpc.server_internal_error_type`, `grpc.server_not_found_no_error_type` pass. Review round (2026-11-18): the negative cases `http.server_4xx_no_error_type` and `grpc.server_ok_no_error_type` pass; a non-string `error.type` is reported as `<non-string:T>` (`errorTypeValue`); `response_status` is checked as written (`c.raw` decoded with `UseNumber`, `TestParityResponseStatusLiteral`: integer literals 200–599 only, `500.0` and `5e2` rejected); unset, the handler writes no explicit status, as before |
| `scopefilter_test.go`, `internal/scopefilter/scopefilter_test.go`, `parity_scopefilter_test.go` | specs/scope-filter (SFT4). Empty, nil and blank-only lists install `*sdktrace.TracerProvider` unchanged and write nothing; the matcher (anchored glob, case-sensitive, trimmed, collapsed, `StaffOps.OtelHelper.` protected, case-sensitive protection); glob intersection (symmetric table); the INFO line and the `*`-only and protected warnings once per pattern on every `Setup`, silence with traces or the SDK disabled; `Unwrap` / `ForceFlush` / `Shutdown` / `SDKTracerProvider()` through the filter, the filter removed by a later `Setup` without patterns; the disabled span (local, remote, no parent, `WithNewRoot`): a new non-recording value with the parent's span context, its provider the filter, no-op methods leaving the parent unchanged, children under the original parent; a Kiota-shaped request through `NewHTTPTransport` and `NewHTTPHandler` under SDK, remote and no parent (client span's parent = the caller, server span its child, no Kiota span, no orphan); otelhttp's scope listed (no client or server span with or without an SDK parent, also under an outer middleware's SDK span, the handler's span under the active span through `traceparent`; a handler panic still writes exactly one record, ids zero, owner ruling 2026-12-10; the server metric's `error.type` is the status code); a later traces-off or `OTEL_SDK_DISABLED` `Setup` clears the previous filter; ASCII matching allocates nothing (`AllocsPerRun`, `BenchmarkTracerMatcherASCII`); log record and exemplar ids = the parent's; `exclog` writes no record for a disabled span (off twin: one); `WithSpan` (error and panic) and `RecordFailure` under a disabled tracer: one record each with the parent's ids, parent span and HTTP server `error.type` unmarked; the log handler keeps writing under `*`; the parity code key (nil vs empty, the list reaching `Options.DisabledTracers`) and the `scope_filter` runner |
| `ext/otelsql/scopefilter_test.go` | specs/scope-filter SF10: patterns on the former upstream scope name `github.com/XSAM/otelsql` and on `StaffOps.OtelHelper.*` leave the re-scoped SQL spans recorded |
| `ext/otelsql/scope_test.go`, `ext/otelredis/scope_test.go`, `ext/otelaws/scope_test.go` | specs/semconv-v1.45 SV11 (SM14): every span and metric instrument of a real call (SQLite pool, miniredis client with a failed command, an SQS call) is under `StaffOps.OtelHelper.<Package>` with the module `Version`; one metric name has one schema URL per scope (M3: the duration 1.45.0, XSAM's `db.sql.*` and redisotel's pool metrics none); the wrappers keep the schema URL and scope attributes upstream asks for; `Version` equals the core version the ext `go.mod` requires (otelaws: the one the other two require) |
| `ext/otelsql/sql_test.go` | `db.system.name` mapping, legacy `db.system` and `OTEL_SEMCONV_STABILITY_OPT_IN`, `closeDB` unregistering pool metrics |
| `ext/otelsql/d16_test.go` | D16 / R12 (A38, A44): DSN parse table (PostgreSQL URL and keyword, quoted and escaped values, MySQL with `/` in the password, SQL Server URL / ADO / ODBC, SQLite, garbage), `WithDBNamespace` > DSN > `PGDATABASE` (pgx, pgx/v5, postgres, postgresql; not mysql), the unknown-namespace stderr line (driver only, no DSN) and none for sqlite/sqlite3, legacy `db.name` and `OTEL_SEMCONV_STABILITY_OPT_IN=database`; error getter table (pgx-shaped, wrapped, application SQLSTATE, `EPIPE` and other rejected shapes, MySQL 1062 / value / wrapped / joined, 2003 / 2013 / 2000–2999 bounds, nil pointer, plain error); a fake driver: 23505 / 1062 / code-less on span and `db.client.operation.duration`, no message text in attributes, `driver.ErrSkip` → Unset span and no `error.type` / status code on span and metric; a real SQLite failure through `Open` (`_OTHER`, no namespace); fix round 1: `TestNamespaceNeverLeaksSecrets` (URL userinfo with `/`, `?`, `#`, an empty `dbname=`, MySQL without `/dbname`, ADO/ODBC braces and quotes: no fragment of the secret or the host), pgx `database=` aliases, `service=` skipping `PGDATABASE`, invalid names rejected, the line once per driver name, `FuzzNamespacePassword` (seeds run in every `go test`; `go test -fuzz FuzzNamespacePassword` to explore); fix round 2: `@` in the URL query or fragment (`?password=p@ss/…`, `#frag@x/…`, SQL Server `&password=a@b?database=…`), a base64 `password=abc123==`, MySQL `u:a/b`; round 3: MySQL `/orders`, an empty `?dbname=` / `?database=`, the `%2F` socket host (with and without a password) |
| `ext/otelsql/server_test.go` | `server.address` / `server.port` (specs/semconv-v1.45 B84, SM10 follow-up, 2026-12-10): the endpoint table (PostgreSQL URL with port, default port, IPv6, `?host=` / `?port=` winning, `?host=` socket directory, the `%2F` socket host with and without a port, host lists, no host with and without `PGHOST` / `PGPORT`; keyword form with `port=`, default port, `hostaddr=` ignored (pgx), socket directory (cleaned: `/tmp//`, `/var/run/./pg`), host list, a non-numeric and an out-of-range port, `PGHOST` fallback and list, `service=` and `PGSERVICE` skipping `PGHOST`, a `RegisterConnConfig` key, a malformed string; go-sql-driver/mysql `tcp` with and without a port, bracketed IPv6 with and without a port, `unix`, a password with `@ / ( )`, no address, the default network, a registered dialer, a password-only string; SQLite, SQL Server and other drivers: none); `WithServerAddress` precedence, empty host, port 0 and 65536; no userinfo, password or query value reaches the host or the port, and none for a password with an unencoded `/`, `?` or `#` (review H1, URL and `%2F` socket forms); through `Open`: the query span and both duration points (success and 23505) carry both keys, the `db.sql.*` pool points carry neither; without an endpoint neither key. `mysqltest/db_test.go` allows the two keys on real MySQL / PostgreSQL duration points |
| `ext/otelsql/spans_test.go`, `ext/otelsql/opname_test.go` | specs/semconv-v1.45 SV-D7, SV-D12 (A43). A table of calls on a scripted driver, sampled and under an unsampled remote parent: spans, points by `error.type`, records, and the span each point is recorded in; `driver.ErrSkip` (driver `mysql`, another driver, wrapped, from a statement, errors the driver returns before it would skip), failed prepare, fetch and connect (also for a driver without `DriverContext`), `ErrBadConn`, cancellation; the exemplar is the statement's span; unit, buckets, labels and scope of the instrument; the span in the driver's context for connect, exec, prepare and stmt; a late span covers its call; driver panics, and where they are seen; the driver's error values unchanged; 20,000 calls with a flat heap; concurrent use; the order of XSAM's calls (`TestXSAMContract`: a failure there means the layer needs a review for a new XSAM) |
| `ext/otelsql/mysqltest/` | Real databases (SV12 measurement, SM15): for each call of an application the histogram's count, the spans and the records (MySQL with and without `interpolateParams`, PostgreSQL, SQLite; sampled and not); MySQL errors that come before the skip; the drivers' error types and results; the exemplar in an OTLP request; `scan_test.go`: a value `Scan` cannot convert gives no failed span and no record, on every Go version; `scan_go1.27_test.go` (Go 1.27 only): after such an error a server error, a lost connection, a deadline and a cancellation are still reported, a statement that fails inside a Scanner too, and every `ScanColumn` error of an unknown driver; 20,000 calls with traces disabled, `OTEL_SDK_DISABLED=true`, unsampled, and the application's no-op providers |
| `ext/otelsql/corequery_test.go`, `ext/check-core.sh` | The core this module requires redacts `url.query` (`NewHTTPHandler`); the script runs the module's tests without the `replace`, against the required core version. Run it before pushing a `go/ext/<module>/v*` tag |
| `ext/otelredis/redis_test.go` | Spans without command values, `db.system.name=redis`, pool metrics |
| `ext/otelredis/a52_test.go` | ADR-014 (A52): a table of calls, sampled and not, on miniredis and the real Redis: span status, type-only event, one record or none; dial retries, the handshake, a panic, thousands of calls without a recording span, the text rules (the vectors of Python and Node.js) |
| `ext/otelredis/cluster_test.go` | the cluster rule of design D16: one record if and only if the call fails, with its error. Single commands, `Pipelined`, `TxPipelined`, a missing key before a failure, redirects that are followed or run out, no reachable node, `Ring`, `Watch`, a panic, another client used inside a call; `code.*` attributes name the application's frame |
| `ext/otelredis/corequery_test.go` | As `ext/otelsql/corequery_test.go` |
| `ext/otelredis/sm15_test.go` | specs/semconv-v1.45 SV12 (SM15): the CLIENT spans, failed spans and records of one call on miniredis and the real Redis: a first call on a new connection (Q15: its dial and the command; the handshake dropped), a first call that fails (dial and handshake exported with it, one record), a warm call, a failed call, a call go-redis retries after `LOADING` (one span), every attempt failing, a refused dial (failed dials and the command); `TestSV12DeferredConnectionSpans` (the cap of 16 ended spans, oldest first out, unended spans never dropped, replay with the start time, a dropped span, a span exported before it ends); `TestSV12ConnectionWorkOutsideACommand` (review M1: a failing `MinIdleConns` background fill and a refused Pub/Sub dial export their ERROR `connect`, no record); `TestSV12ConnectionSpansBelongToTheirCommand` (review M2, run with `-race`: two goroutines, a failed command exports its own handshake only) |
| `ext/otelaws/aws_test.go`, `ext/otelaws/messaging_test.go` | AWS SDK v2 middleware spans (semconv v1.45); `messaging.system.name` / `messaging.system` per `OTEL_SEMCONV_STABILITY_OPT_IN`, a messaging span recognized by either key and spelling, `aws.sns.topic.arn`, DynamoDB `db.operation.name` |
