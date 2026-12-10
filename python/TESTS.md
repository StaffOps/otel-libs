# Tests — staffops-otel-helper (Python)

How to run and extend the Python test suite. Audience: contributors changing
`python/staffops_otel_helper/`. Everything runs in Docker; no local Python is needed.

The suite has four layers:

| Layer | What it proves | Where |
|---|---|---|
| Unit tests | resolution rules, shims, lifecycle, logging, health exclusion, packaging | `python/tests/test_*.py` |
| Parity fixture | Go and Python resolve the same inputs to the same outputs (ADR-008) | `parity/cases.json`, run by `tests/test_parity.py` |
| Dependency matrix | the lower and upper ends of the declared OpenTelemetry ranges both work | `python/ci/lower.txt`, `python/ci/latest.txt` |
| e2e smoke | real exports reach a real Collector over gRPC, HTTP with a path prefix, a per-signal endpoint and TLS | `testing/e2e/` |

CI (`.github/workflows/ci.yml`) runs all four; the coverage gate is **≥ 90%
line coverage**, parity child processes included.

## Run the unit and parity tests

From the repository root:

```bash
docker compose -f testing/docker-compose.yml run --rm python-tests
```

This starts the fake OTLP receiver (`fakeotlp-py`), copies `python/` out of the
read-only mount, installs `.[dev,all]` and runs:

```bash
python -m pytest tests/ -p no:cacheprovider -q --cov=staffops_otel_helper --cov=otel_helper --cov-report=term --cov-fail-under=90
```

The receiver records what each `export` parity case sent (destination, protocol,
TLS, path, compression, timeout, headers — never payloads). Without it,
`PARITY_REQUIRE_FAKEOTLP=1` makes those cases fail instead of skipping, so
always use the compose service rather than a bare `docker run`.

The service also starts Redis, PostgreSQL and MySQL (throwaway credentials, no
volume) and installs the database drivers of `python/ci/test-drivers.txt`.
mysqlclient is compiled, so the first minute is `apt-get` and `pip`. The drivers
are test-only: mysqlclient is GPL and psycopg / psycopg2 are LGPL, so they are in
no extra, `[dev]` included (`test_packaging.py` checks it).

Stop the services afterwards:

```bash
docker compose -f testing/docker-compose.yml stop fakeotlp-py redis-test sql-postgres sql-mysql
```

Outside the service, `tests/test_sm8_dbapi.py` and `tests/test_sm15_span_granularity.py`
need `SQL_TEST_POSTGRES` and `SQL_TEST_MYSQL` (the second also `REDIS_TEST_URL`) and
skip without them; with `SQL_TEST_REQUIRE=1` (compose, CI) a missing database or
driver fails.

### MongoDB tests (`[mongo]`, task MT5)

`ci/test-drivers.txt` also installs pymongo (the `[mongo]` range), so every leg
runs the MongoDB tests and counts `staffops_otel_helper/ext/mongo.py` in the
coverage gate (specs/mongodb-instrumentation Q10):

| File | Needs | Covers |
|---|---|---|
| `tests/test_mt5_mongo_unit.py` | pymongo only | configured address, request types, failure-code order, version gate and patch-target checks, `ImportError` hint, options, record scope mapping, and the span / record / metric shape of calls that send no command (a client on a closed port, sync and asyncio, bulks included), cancellation, swallowed abort (and a commit labelled abort, pymongo 4.13/4.14), attempt events, record text without documents, sensitive stacks without source lines, copied contexts, contained helper failures (a stand-in driver) |
| `tests/test_mt5_mongo_server.py` | `PARITY_MONGO_URI` | a real replica set, sync and asyncio: span shape, scope, metric and exemplar; retry recovered (one span, one attempt event); ordered / unordered `insert_many` duplicate key; mixed `bulk_write`; `create_collection(check_exists=True)` (two spans); `getMore` siblings and links; unsampled record and point; cancellation; command, client and deadline errors; sensitive command; commit and swallowed abort; no cleanup spans; client `bulk_write`; change-stream resume; records without documents; exhaust-cursor batches per pymongo version |

The server is a single-member replica set with failpoints: CI's
`.github/actions/mongo` step (`mongod --replSet rs0 --setParameter
enableTestCommands=1`, then `rs.initiate()`) exports `PARITY_MONGO_URI` and
`PARITY_REQUIRE_MONGO=1`. Without the URI the server tests and the
`mongo_command` parity cases skip; with `PARITY_REQUIRE_MONGO` they fail. The
`latest` legs also run both files and `test_parity.py -k mongo` once per line of
`ci/pymongo-minors.txt` (the newest patch of every supported pymongo minor,
without coverage). The tests drop and reuse database `parity_mt5`; the parity
cases use `parity_mongo`.

### Run a subset

```bash
docker compose -f testing/docker-compose.yml run --rm python-tests sh -ec '
  cp -r /src/python /work && cd /work
  pip install -q -e ".[dev,all]"   # the driver tests also need -r ci/test-drivers.txt and its packages
  python -m pytest tests/test_shims.py -k timeout -q'
```

## Lower and latest dependency legs

`PY_VERSION` picks the interpreter (default `3.13`); `PY_DEPS` picks the
constraints file (default `latest`):

```bash
PY_VERSION=3.10 PY_DEPS=lower  docker compose -f testing/docker-compose.yml run --rm python-tests
PY_VERSION=3.11 PY_DEPS=latest docker compose -f testing/docker-compose.yml run --rm python-tests
```

| File | Pins |
|---|---|
| `python/ci/lower.txt` | the oldest declared versions: OpenTelemetry 1.42.0, contrib 0.63b0, `protobuf` 5.26.0, `prometheus-client` 0.20.0, SQLAlchemy 2.0.31, version-dependent `grpcio` floors, and the oldest tested drivers (PyMySQL 1.0.2, mysqlclient 2.1.1, psycopg2 2.9.9 / 2.9.10, psycopg 3.1.18 / 3.2.2, aiomysql 0.2.0, asyncmy 0.2.9 / 0.2.13, asyncpg 0.29.0 / 0.30.0) |
| `python/ci/latest.txt` | nothing: the newest versions allowed by the caps in `pyproject.toml` (`<1.47`, `<0.68b0`) |

CI runs Python 3.10, 3.11 and 3.13 against both files. Raising a cap is a pull
request that runs the `latest` leg.

## Parity fixture

`tests/test_parity.py` runs one test per case in `parity/cases.json`, each in a
fresh process (`tests/parity_driver.py`) so global OpenTelemetry state never
leaks between cases. Status `pass` must pass; `xfail:<task>` must fail on a
behavior mismatch (an unexpected pass fails the suite); `skip:<reason>` is
skipped. Never delete a case to make the suite pass; mark it `xfail` with the
task that will fix it. Format and adapter rules: `parity/README.md`.

## e2e smoke against a real Collector

```bash
testing/e2e/smoke.sh
```

The script starts `otel/opentelemetry-collector-contrib` (debug exporter,
config `testing/e2e/collector.yaml`), runs `example/python-process` once per
combination in `testing/e2e/combos.sh` (gRPC, http/protobuf with an `/otlp`
prefix, a per-signal traces endpoint, TLS with a generated CA), then checks that
every signal reached the expected receiver with the combination's
`service.name`. Each receiver tags its data with the resource attribute
`e2e.receiver`. Output: one `OK` / `MISS` / `LEAK` / `XFAIL` / `XPASS` line per
expectation; any `MISS`, `LEAK` or `XPASS` fails.

The custom-signals example runs against the same Collector; see
[example/README.md](example/README.md#custom-signals).

## Test modules

| Module | Covers |
|---|---|
| `test_config.py` | resolution contract (design D1): service name and environment precedence, env values that warn and fall back, `OTEL_*_EXPORTER`, per-signal "OTLP configured", protocol precedence, code validation, URL redaction |
| `test_exemplar_filter.py` | A33: `OTEL_METRICS_EXEMPLAR_FILTER` known values (contract trim, ASCII case), an unknown value warns once and uses `trace_based` (NBSP, 64-character cut), the warning also with `OTEL_SDK_DISABLED`, the resolved filter reaches the helper `MeterProvider` and decides which exemplars are recorded |
| `test_shims.py` | what the helper passes to the SDK exporters: absolute vs code endpoints, schemeless, portless gRPC, TLS conflicts, timeout ms → s, gzip default, headers, semconv default, `OTEL_PROPAGATORS`, `service.instance.id`, diagnostics channel |
| `test_endpoint_a17.py` | A17 endpoint rulings: RFC 3986 split, port range and leading zeros, host characters and zone ids, IDN punycode, `<unparseable URL>` rendering, `@` in the path, empty query/fragment, INSECURE without an endpoint, empty code `otlp_protocol` / `compression` |
| `test_resource_a16.py` | A16 resource rulings: identity precedence, `OTEL_RESOURCE_ATTRIBUTES` parsing and warnings, `telemetry.sdk.*`, schema URL, `service.instance.id` |
| `test_a18.py` | A18 rulings: TLS files, export deadline, code timeout bound, header bytes (`-bin` keys as bytes), value-length limit 0, batch size above queue size |
| `test_a19.py` | A19 rulings: `OTEL_HELPER_DISABLED_SIGNALS` vs a set standard variable and `metric_exporters`, unknown entries warned once, code list normalization (`["none","none"]`), interval grammar / clamp / code bound (any number of digits), `OTEL_CONFIG_FILE` and `OTEL_EXPERIMENTAL_CONFIG_FILE`, echoed-value truncation |
| `test_sampler_precedence.py` | sampler precedence and decisions (ADR-002) |
| `test_health_a7.py` | health sampler, `health_paths`, `instrument_fastapi`, sync gRPC, client exclusion |
| `test_logging_a5.py` | handler selection, stdout JSON fallback, stderr diagnostics, uvicorn loggers, duplicate handler removal, level rules |
| `test_lifecycle.py` | all-or-nothing setup, idempotence, `shutdown_telemetry()` result and concurrency, setup after shutdown, fork warning |
| `test_metrics_contract.py` | `OTEL_METRICS_EXPORTER` / interval contract, `metrics_app()` status table, dedicated registry |
| `test_a9_deprecations_debug.py` | deprecation warnings, debug marker on entry spans |
| `test_a10_unsupported_instrumentation.py` | unsupported-version warning, `ext` return values |
| `test_a10_db_semconv.py` | `db.system.name` + `db.system` with real SQLAlchemy |
| `test_ext.py` | `staffops_otel_helper.ext` import paths and `ImportError` hints |
| `test_otlp_protocol.py` | exporter selection per protocol |
| `test_propagation.py` | W3C propagation through the global propagator |
| `test_signal_integration.py` | spans created and exported (in-memory exporter) |
| `test_setup.py`, `test_features.py` | setup basics, helpers, `start_root_span`, disabled signals |
| `test_a69_url_bound.py` | A69, the 2048-byte bound on a recorded query: whole parameters only, bytes and not characters, every length around the limit, a second pass, fragments, 1 MB inputs under a time limit; FastAPI with 1 MB queries, requests and httpx with 40 kB, by default and with `http/dup` (the older keys) |
| `test_a71_bounds.py` | A71. **Texts:** `cut_text` at every length around 4096 characters, a percent escape at the cut, a text already cut (also backed off), a scan cut, 100 cuts of 50 MB under 0.5 s; the Redis and AWS texts never end inside an escape and pass the record channel unchanged; `bounded_text` redacts before the cut (a value crossing the cut, a text masking makes shorter); `bounded_stack` masks the tail and drops the joining line; `cut_middle` in bytes and stable; a 1 MB `record_failure` and every `emit_exception_record` path bounded (body, `exception.message`, stack ≤ 12 KiB with its type line); status descriptions and exception events of a CLIENT span. **Paths:** `bound_path` (fits, exactly 2048, one long segment, no leading `/`, the room for `/REDACTED`, multi-byte and percent-encoded segments, twice the same, 1 MB under 0.5 s), URLs with query and fragment next to a cut path, the older keys, ordinary values unchanged; FastAPI and requests in a subprocess, stable and `http/dup`: `url.path`, `http.target`, `url.full`, `http.url` cut, route and span name `GET /files/{rest:path}` unchanged Review 1: the tail window starting inside a parameter name and inside a value, with a later value that masking shrinks (H1); the head window's cut line; `%%` and `%4%%` at the cut; a `://` inside a path and `http.target` never a URL (M1); fail-closed values with bounded paths (L1). `test_a70_contained.py`: unreadable start attributes now also write `url.path`. |
| `test_a37_exception_detail.py` | A37 (ADR-014 decision 4, design D15 amendment 2026-11-19): scope rule and `HelperTracerProvider`; client spans (requests, httpx, ASGI INTERNAL) type-only event once per object, no description, no record; server spans one record with the span ids, `error.type` and `http.*` keys (never URL keys), description-only and gRPC abort bodies, cancellation, unsampled spans through `use_span` and through `record_exception`/`end`; real FastAPI 500 sampled and unsampled, contrib's own 500 path (the description is overwritten up to SDK 1.45, kept from 1.46), requests and httpx failures, sync and aio gRPC raise and abort (one `AbortError` event, one record) sampled and unsampled; review round: records only for failed server spans (gRPC code table, NOT_FOUND none, a handled exception with 200 / 404 none, FastAPI `/handled` and `HTTPException(404)` none), the same `error.type` sampled and unsampled, the `use_span` hook warnings, internal failures warned by type |
| `test_a45_failure.py` | A45 failure rule (R11, D15): `traced` (context manager, sync and `async def` decorators), `record_failure`, `start_root_span`; ERROR without description, `error.type` and override, no event; one record with the span ids and the three attributes; cancellation (incl. gRPC `CANCELLED` and exception groups) and timeouts; one record per span (3 nested spans with built-in and dataclass exceptions); one `traced` object shared by 2 asyncio tasks and 2 threads; failure logger level vs the diagnostics level, `propagate=False`; unsampled and non-current spans; non-`str` name, forbidden kwargs, generator functions, awaitable results; routing through the stdout fallback, `dictConfig` with and without an exporter, before setup; `exception.stacktrace` without the helper frames (with block, sync and async decorators, the propagating traceback unchanged, a traceback of helper frames only kept, module-name match) |
| `test_d16_error_type.py` | D16 / R12 protocol span error attributes (A44, A46). SQL: the `sql_error_code` table on fake driver exceptions (psycopg2 `pgcode` and `diag.sqlstate`, psycopg 3 `sqlstate` and `diag`, asyncpg through `__cause__`, an application code `P0001`, pymysql 1062 / 1064 and the client range 2003 / 2013, range edges, `OSError` candidates (aiomysql 2013 from `ConnectionResetError(104)`, `OSError(32)`, a bare `ConnectionRefusedError`), `EPIPE` and other bad shapes, a raising property, other systems); the end hook (both system keys, the description guard on `sys.exc_info()`, `record_exception` on `connect`, values already on the span kept (a preset `db.response.status_code` becomes `error.type`), Unset/OK untouched, never raises); real SQLite in a subprocess (`_OTHER`, no `db.response.status_code`, no description, a value set on the open span kept, the failed `connect` span, the file-path `db.namespace`/`db.name` and span-name residual). gRPC: the name table (16 names, 0 / 17 / bool / str → `_OTHER`), the end hook on spans (code 0 or none on ERROR → `_OTHER`, preset kept), the sync-client `wrapper_fn` bind / unbind, its warning on another contrib layout, the unbind after `reset_telemetry()` and after a refused or raising `instrument()`, and a seam test on contrib's `wrapper_fn` source; an in-process grpcio server through `setup_telemetry()`: sync unary (client FAILED_PRECONDITION / ALREADY_EXISTS / NOT_FOUND with the SERVER span Unset, INTERNAL on both, OK, a handler-set value kept), `.future()`, `with_call`, unary-stream, stream-unary, one bidi call, aio client + aio server, and the documented SERVER `UNKNOWN` gap (a raising handler) |
| `test_a51_grpc_redirects.py` | A51, an HTTP/2 `3xx` on OTLP/gRPC: the status test against grpcio's text (`UNKNOWN` + `Received http2 header with status: <3xx>` only; `UNAVAILABLE`, a 200, a server's own text, a non-grpc error: none), the built exporters of the three signals report once and raise the same `RpcError`, the SDK export returns FAILURE without a retry, once per signal and status, a raising handler keeps the export error, a reconnect builds a reporting stub, another exporter layout warns once |
| `test_a70_contained.py` | A70, contained helper failures: `warn_contained` once per site and type (module included), the bound with one overflow line, a raising log filter, the reset; and each changed site — SQL exception event and capture, Redis `db.operation.name`, the redis-py reply table and `ResponseError` of another layout (silent when redis-py is missing), grpcio status names, URL redaction failing closed (the fallback values; every span call and the processor with each step failing; an unlistable mapping; the A28 requests/httpx/FastAPI script with every step failing: the requests answer, no part of the query or the secret on any span), the gRPC span name, the gRPC attribute mapping, the AWS span start |
| `test_a52_redis.py`, `test_a53_aws.py` | ADR-014 for Redis (RESP fake and the real Redis) and botocore (fake endpoint), sampled and not: status, type-only event, one record or none, retries, pipelines, timeouts, cancellation, a value a response callback rejects, on every client (single and cluster, sync and asyncio, call, pipeline and transaction), a reply that cannot be parsed (both Python parsers; hiredis when installed, which CI does not), cluster clients with redirects, `3xx`, a quoted response body, a response stream, linked exceptions, size bounds, the helper's own failures, the text vectors of Go and Node.js. `call_records.py`: their helper |
| `test_sm4_semconv145.py` | semantic conventions v1.45 (specs/semconv-v1.45 SV1–SV5, SM2, SM4). The opt-in table of .NET and Go for `rpc` and `messaging` (spacing, case, `/dup`). gRPC on real sync and aio servers: the keys in the three modes; `rpc.status_code` against the code the client received, in the four streaming shapes (raise, `set_code` + raise, OK aborts, `abort_with_status`, a response that does not serialize), and the record equal to the span; abandoned and cancelled streams, a closed channel, a call made inside an `except` block; the failure records in every mode, sampled and not, and no detail lost. botocore against the fake endpoint: `messaging.system.name` with and without `messaging.system`. SQLAlchemy: one pool name on both contrib generations, disabled by either name. `/metrics` label order. The logs modules of 1.46: no deprecated import by the helper, every exporter logger masked, no endpoint path in an SDK line. No-op tracing (traces disabled, `NoOpTracerProvider`, `OTEL_SDK_DISABLED`): 1100 gRPC, SQL, Redis and AWS calls succeed and `trace.INVALID_SPAN` is unchanged; a failure inside the helper's gRPC wrappers does not fail the call A68: the SERVER span is ERROR with the code name for a server-error code, in every shape, sync and aio, also after a raise, and never from the application's own `rpc.status_code` |
| `test_sm8_dbapi.py` (helpers: `sm8_support.py`) | raw drivers on real PostgreSQL and MySQL (specs/semconv-v1.45 SV7, SV-D8, SM8): PyMySQL, mysqlclient, psycopg2, psycopg sync and async. One span and one point per API call and cursor kind, sampled and not; failures with the server's code and one record whose stack shows the application; labels equal to SQLAlchemy's in each opt-in mode; no literal, merged or row value in a span; rejected row values, raw and through SQLAlchemy (also `psycopg_async`, aiomysql, asyncmy and asyncpg), the calls they stop, and the exception chain of another failure; the codes of failed connects; which exceptions have a code; cancellation; SQLAlchemy on top (pre-ping, first connect, streaming, `raw_connection()`, an engine nobody traces, a raising listener, the isolation level, StaticPool and the checkout count, asyncio with `gather`); types, factories, row factories, named cursors; both instrumentation orders and uninstrument; `setup_telemetry()` / `shutdown_telemetry()`; 5,000 calls per driver with traces off, a no-op provider, `OTEL_SDK_DISABLED`, unsampled and an unsampled parent, with failures, checking shared span objects and live objects |
| `test_sm8_dbapi_unit.py` | the same module without a database: every contained failure (the call runs once, its result or exception comes back unchanged, one warning with the type only), the keys of the warnings, interrupts, which exceptions have a code, the functions that mark a rejected row value (`_row_values.py`), socket addresses, missing and unsupported drivers, contrib version skew, another tool's wrapper, no SQLAlchemy, no dbapi package |
| `test_sm15_span_granularity.py` (helpers: `sm8_support.py`) | spans per call (specs/semconv-v1.45 SV12, SV-D12, SM15) on real PostgreSQL, MySQL and Redis, sampled and not: a successful SQLAlchemy call (first connect and a pooled one) has the statement's span and point and no `connect` span, under the caller; a refused connect keeps one ERROR `connect` span (`error.type`, `db.system.name`, a type-only event) and one record in its context, no point; a failed statement one span and one record; the asyncio engine (asyncpg, aiomysql) the same; an application's own `connect` span with `db.system.name` is exported; no pending object outlives a call. redis-py: one span for a warm call, a WRONGTYPE failure (one record), a call retried after the server closed the connection, and a refused connection with two retries (one ERROR span, one record) |
| `test_sm14_scope.py` | opt-in scopes (specs/semconv-v1.45 SV11, SV-D11 r13, SM14): the version is the installed distribution's (equal to `pyproject.toml`), read once; missing metadata gives no version and one warning; `get_tracer` / `get_meter` replace only the name and version (positional and keyword schema URL and attributes kept); `RescopedMeterProvider` follows the global and forwards other members; the SQL, Redis and AWS tracer wrappers and the meter providers each path passes; the SQLAlchemy pool-metric drop rule on the helper's and contrib's scope (an app metric kept); the system-metrics meter declares 1.45.0 and keeps contrib's name and version; real SQLAlchemy on SQLite (a global and an attached engine): spans, pool metric and duration under `StaffOps.OtelHelper.Sql`, one schema URL per metric (duration 1.45.0, pool metric the URL of its spans); a stubbed botocore SQS call under `StaffOps.OtelHelper.AWS`. `test_sm8_dbapi.py` tells SQLAlchemy's spans from a raw driver's through the `requested_scopes` fixture (`sm8_support.py`), since both share the scope |
| `test_sft5_scope_filter.py` | specs/scope-filter (SFT5, design SF-D6.b, SF-D12): the glob (anchored, case-sensitive, `*` across `/`, `?` one code point, brackets literal: not `fnmatch`) and the glob intersection; trim, blank and duplicate rules; name-only matching; `StaffOps.OtelHelper.` protected; no per-name state; validation (`ValueError` naming the option; a tuple accepted); `None`, `[]` and blanks change nothing (no matcher, plain SDK tracers, no line); the disabled span (a new `NonRecordingSpan` per start, never the parent, invalid without a parent or with a foreign span context, explicit context wins, no-op calls leave the parent unchanged); children and the injected `traceparent` under `start_as_current_span`, `use_span`, `set_span_in_context` and an explicit context, local and remote parents; a module-level `ProxyTracer` from before setup with positional arguments; the decorator on an `async def`; log record and exemplar ids = the parent's; decided before the A37 wrap; the gRPC and DB wrappers never patch a remote non-recording parent; the global stays the helper provider (`force_flush`, shutdown); concurrent `get_tracer`; the httpx client span's parent is the caller under a disabled span and the server sees it in `traceparent`; httpx scope listed: no span, no record; FastAPI / ASGI and gRPC scopes listed: the one server failure record kept (owner ruling 2026-12-10), with the inbound parent's ids or invalid ones, off twins in the server span's context; `traced(tracer=<disabled>)` and `record_failure` write one record with the parent's ids, parent unmarked; a subprocess with real SQLAlchemy on SQLite: the SQL wrapper asks the global for `StaffOps.OtelHelper.Sql` and a pattern on `opentelemetry.instrumentation.sqlalchemy` or `StaffOps.OtelHelper.*` keeps the SQL spans; the INFO line and the `*`-only and protected warnings on every setup; silence with traces or the SDK disabled; `OTEL_PYTHON_TRACER_CONFIGURATOR` warned once per process without its value; the foreign-global warning names the option; only the first setup's list applies after a re-setup |
| `test_sm16_system_metrics.py` | system metrics and HTTP client peer keys on semantic conventions v1.45 (specs/semconv-v1.45 SV-D13, SM16, 2026-12-09), on both contrib ends: the attribute rewrite per metric (keys, `irq` → `interrupt`, 0-based `cpu.logical_number`, connection states, no state for `NONE`, no `generation` on `cpython.gc.*`), `system.paging.usage` as an UpDownCounter, an uncallable callback warned once, upstream's real instrumentor through the wrapper (names, units, scope, no `process.runtime.*`), connection counts summed across `family`, a failing rewrite contained and warned per metric and type, `OTEL_PYTHON_SYSTEM_METRICS_EXCLUDED_METRICS` on every name, no connection metric (macOS), no `_DEFAULT_CONFIG`; through `setup_telemetry()` (with a listening socket of its own, so it does not depend on the machine's connections): the `/metrics` names, disabled-metric patterns on the old and the new name (an app metric of the new name kept), `*` patterns, an application that instrumented first (config and labels kept, warned), setup twice and after shutdown, metrics off; httpx and requests in a fresh process: `network.peer.*` only for IP literals, IPv6 included |
| `test_b85_server_address.py` | `server.address` of SERVER spans (specs/semconv-v1.45 B85, SM10 follow-up, 2026-12-10): the `host:port` split table (IPv4, host names, bracketed IPv6 with and without a port; bare IPv6, empty host, non-numeric, 0 and out-of-range ports left alone); the processor on SERVER spans only (a `server.port` already present wins, CLIENT and INTERNAL untouched, never raises); installed by `build_tracer_provider`; the real FastAPI / contrib ASGI path on both CI legs (`TestClient` on port 8080, default and `http/dup`): `server.address=testserver`, int `server.port=8080`, and contrib's server-metric key lists still without `server.address` / `server.port` |
| `test_packaging.py` | `py.typed` shipped, no `opentelemetry.*._internal` imports, no database driver in the package metadata |
| `test_import_compat.py` | the deprecated `otel_helper` import (ADR-011): one `DeprecationWarning`, same objects and submodules as `staffops_otel_helper` |
| `test_parity.py` | the shared fixture. D16 (2026-11-18, A46): `parity_driver.py` answers `input.response_status` from the FastAPI handler, adds FailedPrecondition and Internal to the grpc.aio Echo service and reports `server_span_error_type` / `client_span_error_type`; the four cases `http.server_5xx_error_type`, `grpc.client_failed_precondition_error_type`, `grpc.server_internal_error_type`, `grpc.server_not_found_no_error_type` pass (opentelemetry-sdk 1.45.2, instrumentation-grpc 0.66b2, `ci/latest.txt`, python:3.13-slim). Review round (2026-11-18): the negative cases `http.server_4xx_no_error_type` and `grpc.server_ok_no_error_type` pass; a non-string `error.type` is reported as `<non-string:T>`; `TestHarness.test_response_status_is_an_integer_literal_200_to_599`; without `response_status` the handler is the previous one (returns `"ok"`) |

## Writing tests

- Tests ship with the change and keep coverage at or above 90%.
- Behavior that depends on root logger state or process globals runs in a
  fresh interpreter (see `_run` in `test_logging_a5.py`); the `conftest.py` fixture resets the OpenTelemetry
  globals between in-process tests.
- Assert on public behavior (decisions, emitted attributes, warnings), not on
  private SDK attributes.
- Wire behavior (endpoints, TLS, compression, timeouts) belongs in a parity
  `export` case, checked by the fake receiver.
