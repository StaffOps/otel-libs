# OTel Helper — Python

OpenTelemetry helper for Python services. One call configures traces, metrics
and logs with the shared cross-language contract: standard `OTEL_*` variables
first, export through an OpenTelemetry Collector, sampling and resource
enrichment at the Collector.

Audience: developers instrumenting a Python service. The practical guide is
[HOW-TO.md](HOW-TO.md); runnable examples are in [example/](example/README.md);
how to test the library is in [TESTS.md](TESTS.md).

## Requirements

- Python 3.10 or newer (CI tests 3.10, 3.11 and 3.13; the examples use 3.11).
- OpenTelemetry Python API/SDK `>=1.42,<1.47` and contrib `>=0.63b0,<0.68b0`.
  The two ranges move together (contrib betas pin one SDK minor), so pip
  resolves a matched pair: 1.46.1 with 0.67b1 for a new install. What changes
  with that pair: ["OpenTelemetry 1.46"](#opentelemetry-146-and-semantic-conventions-v145).
- **Go services that receive traces from Python need Go OpenTelemetry ≥
  v1.42.0** (the Go helper 0.3.0). Every supported Python SDK (1.42 and newer,
  so also the released Python helper 0.2.0) sets the W3C random-trace-id flag
  on the traces it starts: `traceparent` ends in `03` when sampled. Go
  OpenTelemetry up to v1.41.0, which includes the Go helpers 0.2.0 and 0.2.1,
  rejects `03` and starts a new trace without an error.

## Installation

The package is **not on PyPI** (the name is not registered there, so never
install it by name). Install the release wheel, or pin its URL with a hash —
see [CONSUMING.md](../CONSUMING.md#python-github-release-assets):

```bash
pip install ./staffops_otel_helper-<version>-py3-none-any.whl
# requirements.txt, hash-pinned:
# staffops-otel-helper @ https://github.com/StaffOps/otel-libs/releases/download/<tag>/staffops_otel_helper-<version>-py3-none-any.whl#sha256=<digest>
```

> **Renamed in 0.3.0rc3 (ADR-011; `0.2.x` and `0.3.0rc2` are `otel-helper`).**
> Distribution `otel-helper` → `staffops-otel-helper`, import `otel_helper` →
> `staffops_otel_helper`, helper loggers `otel_helper.*` → `staffops_otel_helper.*`.
> `import otel_helper` keeps working during 0.3.x with one `DeprecationWarning`
> and one log line on `staffops_otel_helper.compat` (same objects, same
> submodules such as `otel_helper.ext.sql`, `.pyi` stubs for type checkers);
> it is removed in 1.0. Log filters on the old logger names must move: they
> are not aliased. Never keep both distributions installed — uninstall
> `otel-helper` first.

FastAPI, HTTPX, requests, gRPC (sync and `grpc.aio`), system metrics and the
`logging` bridge are part of the core install. SQL (SQLAlchemy and the drivers
PyMySQL, mysqlclient, psycopg2, psycopg 3), Redis and botocore live in extras: `[sql]`, `[redis]`, `[aws]` or `[all]`, requested on the wheel
(`pip install "staffops-otel-helper[sql] @ file://$(pwd)/staffops_otel_helper-<version>-py3-none-any.whl"`).
MongoDB is the `[mongo]` extra (pymongo 4.17 to 4.20), **not** part of `[all]`: see
[MongoDB (`[mongo]`)](#mongodb-mongo).

## Quick start

```python
import staffops_otel_helper  # isort: skip  (see "Import order" below)

from staffops_otel_helper import setup_telemetry, shutdown_telemetry

setup_telemetry()
try:
    run_app()
finally:
    shutdown_telemetry()  # flush; also runs at exit, but not on an unhandled SIGTERM
```

Configure through the environment:

```bash
export OTEL_SERVICE_NAME=checkout-api
export OTEL_RESOURCE_ATTRIBUTES=deployment.environment.name=PRD
export OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector:4317
```

Or in code (code values win over the environment):

```python
from staffops_otel_helper import setup_telemetry, TelemetryOptions

setup_telemetry(TelemetryOptions(
    service_name="checkout-api",
    resource_attributes={"app.component": "gateway"},
))
```

### Import order

`import staffops_otel_helper` must run before any `opentelemetry.*` import. The helper
makes unsupported `OTEL_PROPAGATORS` values (`b3`, `jaeger`, `xray`) warn and
be skipped; imported later, the OpenTelemetry API has already read the variable
and raises `ValueError` for them. isort sorts `opentelemetry` before
`staffops_otel_helper`, so keep the line first with `# isort: skip`.

## Environment variables

Precedence everywhere: **code (`TelemetryOptions`) > standard `OTEL_*`
variable > deprecated / `OTEL_HELPER_*` variable > helper default**. An
invalid environment value logs a warning on the `staffops_otel_helper` logger and falls
back to the next level; an invalid value passed in code raises `ValueError`
naming the field. Warnings never print header values, client keys or URL
credentials.

### Service identity

| Variable | Default | Notes |
|---|---|---|
| `OTEL_SERVICE_NAME` | _(unset)_ | Wins over `OTEL_RESOURCE_ATTRIBUTES` and `SERVICE_NAME`. Unset everywhere → SDK `unknown_service` + one warning. Whitespace-only = unset |
| `OTEL_RESOURCE_ATTRIBUTES` | _(unset)_ | Any resource attribute, e.g. `deployment.environment.name=PRD`. Never overwritten by a helper default. Parsed by the helper: values percent-decoded then trimmed; an item without `=`, with an empty key or a bad `%` escape is warned by position (never by value); a blank identity value (`service.name=`) counts as unset; `telemetry.sdk.*` are ignored (the SDK sets them). `OTEL_EXPERIMENTAL_RESOURCE_DETECTORS` is ignored (warned) |
| `SERVICE_NAME` | _(unset)_ | **Deprecated** (removed in 1.0) → `OTEL_SERVICE_NAME`. Used only when nothing else sets `service.name` |
| `ENVIRONMENT` | _(unset)_ | **Deprecated** alias → `OTEL_RESOURCE_ATTRIBUTES=deployment.environment.name=<value>`. Unset → attribute absent + one warning; unknown values are emitted verbatim |

`service.instance.id`: the SDK adds one per process on sdk ≥ 1.45; on 1.42–1.44
the helper adds a UUID per process. An id from code or the environment is never
rewritten (see HOW-TO, pre-fork servers).

### OTLP export

| Variable | Default | Notes |
|---|---|---|
| `OTEL_EXPORTER_OTLP_ENDPOINT` | _(unset)_ | Generic endpoint. For `http/protobuf`, `/v1/<signal>` is appended (a path prefix such as `/otlp` is kept). gRPC: a path (other than `/`) is ignored and warned once, naming the variable only — `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=http://c:4317/v1/traces` sends to `c:4317` (A29). |
| `OTEL_EXPORTER_OTLP_<SIGNAL>_ENDPOINT` | _(unset)_ | `TRACES`, `METRICS`, `LOGS`. Used as-is (no path appended). Configures that signal only |
| `OTEL_EXPORTER_OTLP[_<SIGNAL>]_PROTOCOL` | `grpc` | `grpc` or `http/protobuf`. Unset and endpoint port `4318` → `http/protobuf`. `http/json` is warned and ignored |
| `OTEL_EXPORTER_OTLP[_<SIGNAL>]_INSECURE` | `false` | Only for schemeless endpoints. `true` (any case) = plaintext; any other value = false, warned unless it is `false` |
| `OTEL_EXPORTER_OTLP[_<SIGNAL>]_TIMEOUT` | `10000` | **Milliseconds** (OTel spec; the Python SDK alone would read seconds). Plain decimals only, clamped to [1 ms, 24 h]; values below 100 warn "looks like seconds" |
| `OTEL_EXPORTER_OTLP[_<SIGNAL>]_COMPRESSION` | `gzip` | `gzip` or `none` (any case); anything else warns and uses `gzip` |
| `OTEL_EXPORTER_OTLP[_<SIGNAL>]_HEADERS` | _(unset)_ | `key=value,...`, values percent-decoded. Keys must match `[A-Za-z0-9._-]+`, are lowercased, last one wins; malformed items are skipped with a warning naming only their position. Values of 4 characters or more, and each space-separated part of 4 or more (the token of `Bearer <token>`), are masked as `<redacted>` in the SDK exporters' log records (HTTP reason phrase, gRPC status details; A29). The exporters never log a response body. |
| `OTEL_EXPORTER_OTLP[_<SIGNAL>]_CERTIFICATE`, `_CLIENT_CERTIFICATE`, `_CLIENT_KEY` | _(unset)_ | Read by the SDK. A certificate with a plaintext endpoint is warned |

Each per-signal variable falls back to the generic one, then to the default; an
invalid per-signal value is warned and falls back the same way. A signal is
"OTLP configured" when code, the generic endpoint or its own endpoint sets
one; with only `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`, traces are exported,
metrics use the Prometheus fallback and logs stay local.

> **Redirects are refused** (0.3, task A31). The OTLP/HTTP exporters never follow a `3xx`: the export is dropped (not retried) and the helper logs one ERROR per signal and status code on `staffops_otel_helper.export` (`otelhelper: the OTLP endpoint for traces answered HTTP 307 (a redirect); redirects are not followed, … signal=traces status=307`), never the `Location` value. Before A31, with `opentelemetry-exporter-otlp-proto-http` 1.42, the exporters followed redirects: a 307/308 replayed the POST, its body and the custom OTLP headers to the `Location` host (requests drops only `Authorization` and `Cookie` when the host changes, so other headers, API keys included, were forwarded), and a 301/302/303 turned it into a GET without a body; 1.45 already does not follow, but writes no helper line. A credential-provider session (`OTEL_PYTHON_EXPORTER_OTLP_HTTP[_<SIGNAL>]_CREDENTIAL_PROVIDER`) is refused the same way. The export is reported to the processor as a **failure** on both exporter bounds (1.42 and 1.46): the helper's session raises a `requests` exception that is not a connection error, so the exporter does not retry it, logs its own export error (`Failed to export … batch code: None, reason: OTLP export answered HTTP 307, a redirect; not followed (signal=traces status=307)`) for every refused batch (the logs exporter's own errors pass through the SDK `DuplicateFilter`: one per message template per 20-second window), and the SDK self-metrics (`OTEL_PYTHON_SDK_INTERNAL_METRICS_ENABLED`) count it as failed. Left alone, both bounds would count a `3xx` as a success (1.42 checks `Response.ok`, 1.45 `200 <= status < 400`). The response body is never read. If the SDK's private credential-provider loader is missing (an SDK outside 1.42–1.46), the helper warns once, naming the variable, and that provider's session keeps the SDK's redirect handling. On OTLP/gRPC an HTTP/2 `3xx` is a failed export too (grpcio never follows it) and writes the same line, once per signal and status (task A51). Configure the final endpoint URL.

### Signals, sampling, propagation

| Variable | Default | Notes |
|---|---|---|
| `OTEL_SDK_DISABLED` | `false` | `true` installs propagators only (one INFO line): no providers, exporters, `/metrics` listener or log handlers |
| `OTEL_CONFIG_FILE` / `OTEL_EXPERIMENTAL_CONFIG_FILE` | _(unset)_ | Declarative configuration is **not supported**: ignored with one warning per process naming the variable (never the path) |
| `OTEL_TRACES_EXPORTER` / `OTEL_LOGS_EXPORTER` | `otlp` | `otlp`, `console`, `none` or a list (`otlp,console`). `logging` is a deprecated alias of `console` (variables only: in `metric_exporters` it raises) |
| `OTEL_METRICS_EXPORTER` | _(inferred)_ | `otlp`, `prometheus`, `console`, a list, `none`. Unset: `otlp` when a metrics endpoint is configured, else `prometheus` |
| `OTEL_METRICS_EXEMPLAR_FILTER` | `trace_based` | `always_on`, `always_off`, `trace_based` (contract trim, ASCII case-insensitive), parsed by the helper at every setup (also with metrics off), which always passes the filter to the `MeterProvider`; any other value warns once per setup, naming the variable and the value (cut to 64 characters), and uses `trace_based` (task A33) |
| `OTEL_METRIC_EXPORT_INTERVAL` | `30000` | Milliseconds (the SDK default is 60000): ASCII digits with an optional `+` (any number of digits; leading zeros ignored), > 0, else warned and 30 000; above 2 147 483 647 clamped with a warning |
| `OTEL_TRACES_SAMPLER` / `OTEL_TRACES_SAMPLER_ARG` | `parentbased_always_on` | Spec names, case-insensitive. Unknown name → warning + default; invalid `_ARG` → warning + 1.0 |
| `OTEL_PROPAGATORS` | `tracecontext,baggage` | `tracecontext`, `baggage`, `none`. Other values are warned and skipped (needs the import order above) |
| `OTEL_SEMCONV_STABILITY_OPT_IN` | `http,database/dup` | Set by the helper when unset, before any instrumentation: stable HTTP metrics/attributes and both DB attribute generations. Your value wins for HTTP (`http/dup` = both HTTP generations); for the DB keys it is ASCII-folded and gets `database/dup` appended when it names no database mode, so only `database` without `/dup` drops the legacy `db.system` (A25, as Go and Node.js). gRPC and AWS RPC keys: `http,rpc` for the current keys, `http,rpc/dup` for both. SQS and SNS: `http,messaging` leaves out the old `messaging.system`. Spaces and case do not matter and `/dup` wins over the plain token, as in Go and .NET. Always keep `http` in the value, or contrib falls back to the old HTTP conventions (warned) |
| `OTEL_PYTHON_LOG_CODE_ATTRIBUTES` | `false` | Upstream variable: `true` adds `code.*` attributes to log records |

### Helper variables

| Variable | Default | Notes |
|---|---|---|
| `OTEL_HELPER_DEBUG_LEVEL` | `false` | DEBUG logs, every extension instrumentor, and `debug=true` on entry spans |
| `OTEL_EXPORTER_PROMETHEUS_PORT` | _(unset)_ | Standalone `/metrics` listener port; beats `OTEL_HELPER_METRICS_PORT`, code (Python: `prometheus_metrics_port`) still wins. Same grammar; `0` = no listener; invalid → warned, next level (A29) |
| `OTEL_EXPORTER_PROMETHEUS_HOST` | every interface | Listener bind address: an IPv4/IPv6 literal (brackets allowed, no zone id) or `localhost` (= `127.0.0.1`); `::` = every interface. Unset binds every interface — **not** the spec default `localhost`, so other pods can scrape. Other values (host names, `*`) are warned and every interface is used; no code option (A29) |
| `OTEL_HELPER_METRICS_PORT` | `9464` | Standalone Prometheus `/metrics` listener (dual-stack, `GET`/`HEAD /metrics` only: other paths 404, other methods 405); ASCII digits with an optional `+`, in [0, 65535] (`9_464` and non-ASCII digits warn and use 9464); `0` disables it (serve `metrics_app()` from the app instead: `app.add_route("/metrics", metrics_app())`). Used when `OTEL_EXPORTER_PROMETHEUS_PORT` is unset or invalid. |
| `OTEL_HELPER_DISABLED_METRICS` | _(unset)_ | Comma list of patterns, each a case-sensitive glob on the instrument name (`*` any run of characters, `.` and `/` included; `?` one character; everything else literal, no `[...]` classes); items trimmed, blank items ignored; matching instruments are dropped from every exporter. The SDK lower-cases instrument names, so use lower-case patterns. The SQLAlchemy pool metric is dropped by a pattern on either of its names (`db.client.connections.usage`, `db.client.connection.count`) |
| `OTEL_HELPER_HTTP_OPT_IN_METRICS` | `false` | `true` keeps contrib's `http.server.active_requests` and the HTTP body-size histograms (both semconv generations), dropped by default (semconv opt-in metrics; A30). `TelemetryOptions(http_opt_in_metrics=...)` wins. The drop applies to the contrib instrumentations the helper installs (FastAPI, ASGI, requests, httpx): an application's own instrument of those names is kept |
| `OTEL_HELPER_SAMPLE_RATIO` | `1.0` | **Deprecated** → `OTEL_TRACES_SAMPLER=parentbased_traceidratio` + `OTEL_TRACES_SAMPLER_ARG`. Used only while `OTEL_TRACES_SAMPLER` is unset |
| `OTEL_HELPER_DISABLED_SIGNALS` | _(unset)_ | **Deprecated** → `OTEL_{TRACES,METRICS,LOGS}_EXPORTER=none`. A standard variable with a valid entry wins for its signal, and `metric_exporters` wins for metrics; unknown entries warn once |
| `OTEL_HELPER_EXTRA_INSTRUMENTATION` | `SQL` | **Deprecated** → call `staffops_otel_helper.ext.*` before setup. Still effective; warns whenever set (also when empty, which turns the `SQL` default off) |

Deprecated variables warn once per process, naming the replacement (never the
value), also when a standard variable or code wins. Behavior is unchanged
until 1.0.

## Endpoint and TLS rules

| Endpoint | Transport |
|---|---|
| `https://host:4317` | TLS (system CA store) |
| `http://host:4317` | Plaintext |
| `host:4317` (schemeless) | TLS; plaintext only with `OTEL_EXPORTER_OTLP_INSECURE=true` (or `TelemetryOptions(insecure=True)`). Deprecated for `http/protobuf` |

- The scheme always wins over `INSECURE`; a contradiction is warned (and in
  code raises).
- gRPC URL without a port → `:4317` with a warning; `http/protobuf` URL without
  a port → 443/80.
- URL user info, query and fragment are stripped (warned, redacted): put
  credentials in `OTEL_EXPORTER_OTLP_HEADERS`.
- `unix://`, `ftp://` and other schemes leave the signal unconfigured.

## What is configured automatically

| Signal | Captured |
|---|---|
| Traces | FastAPI server, HTTPX and requests clients, gRPC client and server (sync and aio). Health probes produce no server span |
| Metrics | HTTP server/client duration (stable semconv, seconds), system/process metrics, your instruments; exemplars with the default `trace_based` filter (`OTEL_METRICS_EXEMPLAR_FILTER`); every 30 s |
| Logs | Standard `logging` records with trace/span ids, exported when a logs exporter is active; single-line JSON on stdout otherwise |

Without any OTLP endpoint: metrics on `http://<pod>:9464/metrics`, traces
in-process only (propagation still works), logs as JSON on stdout.

### gRPC and AWS keys (semantic conventions v1.45)

| Span | Always | Also by default and with `/dup` | With `http,rpc` / `http,messaging` |
|---|---|---|---|
| gRPC CLIENT and SERVER | `rpc.status_code` (`OK`, `NOT_FOUND`), `rpc.system.name=grpc` | `rpc.grpc.status_code` (a number), `rpc.system`, `rpc.service` | the old keys are gone |
| gRPC, value of `rpc.method` | — | `Method` by default, `pkg.Service/Method` with `rpc/dup` | `pkg.Service/Method` |
| gRPC SERVER | `network.peer.address`, `network.peer.port`, `user_agent.original` | `net.peer.ip`, `net.peer.port` (text), `net.peer.name`, `rpc.user_agent` | the old keys are gone |
| SQS, SNS (`[aws]` extra) | `messaging.system.name` (`aws.sqs`, `aws.sns`), `messaging.operation.name`, `messaging.destination.name`, SQS `aws.sqs.queue.url` | `messaging.system` (`aws_sqs`, `aws.sns`) | `messaging.system` is gone |

Every AWS span carries `http.response.status_code`; botocore's
`http.status_code` and `aws.queue_url` are no longer written.

On a server `rpc.status_code` is the status the server ended the call with:
`UNKNOWN` when a handler raises, the code of `abort_with_status()`, `CANCELLED`
when a response stream is cancelled. The client can have seen another one after
a deadline, a cancel or a response that does not serialize. A client failure
without a gRPC status (a closed channel) has no `rpc.status_code`. Details and
limits: HOW-TO §4 and §9.

### System and process metrics (semantic conventions v1.45)

The helper runs contrib's `SystemMetricsInstrumentor` with v1.45 names, units
and attribute keys (specs/semconv-v1.45 SV-D13, 2026-12-09):

| Before (`/metrics`) | Now |
|---|---|
| `system_network_connections` | `system_network_connection_count` |
| `system_network_packets_total` | `system_network_packet_count_total` |
| `system_network_dropped_packets_total` | `system_network_packet_dropped_total` |
| `system_disk_time_seconds_total` | `system_disk_operation_time_seconds_total` |
| `system_swap_usage_pages` (the values were bytes) | `system_paging_usage_bytes` |
| `system_swap_utilization_ratio` | `system_paging_utilization_ratio` |
| `process_open_file_descriptor_count` | `process_unix_file_descriptor_count` |

Labels: `state` → `cpu_mode` (`irq` → `interrupt`), `system_memory_state`,
`system_paging_state` or `network_connection_state` (`established`, `listen`, …);
`cpu` → `cpu_logical_number`, now 0-based; `device` → `system_device_name` or
`network_interface_name`; `direction` → `disk_io_direction` or
`network_io_direction`; `type` → `cpu_mode` or `process_context_switch_type`;
`protocol` → `network_transport`. The connection count has no `family` or
`type` label any more (IPv4 and IPv6 are added up), and UDP sockets (psutil's
`NONE`) have no `network_connection_state`. `cpython_gc_*` lose the `generation`
label (`cpython_gc_generation` stays). The
`process_runtime_cpython_*` metrics are gone: use `process_memory_usage_bytes`,
`process_cpu_time_seconds_total`, `process_thread_count`,
`process_context_switches_total`, `process_cpu_utilization_ratio`, and
`cpython_gc_collections_total` as the closest to the GC count (it counts
collections; the old metric was the current allocation count per generation).
`OTEL_HELPER_DISABLED_METRICS` and
`OTEL_PYTHON_SYSTEM_METRICS_EXCLUDED_METRICS` accept the old and the new names.
Details, the memory states and the limits: HOW-TO §10.

HTTPX and requests client spans carry `network.peer.address` and
`network.peer.port` only when the URL's host is an IP address; a host name is in
`server.address` only. FastAPI (ASGI) server spans carry the host only in
`server.address` and the port in `server.port` (contrib writes `host:port`;
the helper splits it at span start, B85, 2026-12-10; HOW-TO §2).

### Error attributes on protocol spans (contract D16)

Written when the span ends with status ERROR and has no `error.type` yet;
a value the instrumentation or your code set is never overwritten, and
message text never reaches these attributes.

| Span | Attributes | Value |
|---|---|---|
| Failed SQLAlchemy or driver span (`[sql]` extra), PostgreSQL | `db.response.status_code`, `error.type` | the SQLSTATE (`23505`) from `pgcode` / `sqlstate` / `diag.sqlstate`, on the exception or its `__cause__`; only `^[0-9A-Z]{5}$` with a digit |
| Failed SQLAlchemy or driver span, MySQL / MariaDB | `db.response.status_code`, `error.type` | the server error number (`1062`) from `args[0]`; 1–65535 outside the client range 2000–2999 |
| Failed SQLAlchemy or driver span, no accepted code (connection refused, a client error, an `OSError` errno, SQLite, another database) | `error.type` | `_OTHER`; an upstream `db.response.status_code` without `error.type` gives `error.type` = that value |
| gRPC CLIENT span, status ERROR | `error.type` | the code name (`FAILED_PRECONDITION`); `_OTHER` for a code above 16 or a sync-channel failure that is not an `RpcError` |
| gRPC SERVER span, status ERROR (`UNKNOWN`, `DEADLINE_EXCEEDED`, `UNIMPLEMENTED`, `INTERNAL`, `UNAVAILABLE`, `DATA_LOSS` only; a handler that raises is `UNKNOWN`) | `error.type` | the code name |

Query strings in `url.full` and `url.query` have the values of known signature and token
parameters redacted and at most 2048 bytes; paths have at most 2048 bytes, cut between
segments (task A71; [HOW-TO](HOW-TO.md#query-strings-on-spans)). The text of every failure
record has at most 4096 characters and its stack 12 KiB (task A71).

Limits: SQLite spans keep
contrib's file path in `db.namespace` / `db.name` and the span name; Redis
keeps its A26 rule and AWS spans are not covered; on a `grpc.aio` channel a
unary-response call (unary-unary, stream-unary) whose failure is not an
`AioRpcError` (a cancel included) exports no CLIENT span (upstream), while
aio streaming-response calls get `_OTHER` as sync calls do; with another contrib layout of the sync gRPC client: warned
once, no `error.type` and no v1.45 keys on sync client spans. Details: HOW-TO §4 and §9.

A failed SQLAlchemy span (`[sql]`) never carries the database's error text or
a stack trace: statement spans have no `exception` event, the `connect`
span's event keeps only `exception.type`, and one ERROR record on the
`staffops_otel_helper.failure` logger, in the span's context, carries the
message, `exception.type`, `exception.message` and `exception.stacktrace`
(task A36, [ADR-014](https://github.com/StaffOps/otel-libs/blob/main/specs/decisions/ADR-014-exception-detail-in-correlated-logs.md); HOW-TO §9).
The `connect` span exists only for a connect that fails: a successful
`Engine.connect()` exports no span (one span per call, specs/semconv-v1.45 SV12;
HOW-TO §9).

### Raw database drivers (`[sql]`)

`instrument_sql()` and the default `SQL` path of `setup_telemetry()` also
instrument each of these drivers that is installed. One `execute`,
`executemany` or `callproc` gives one CLIENT span and one
`db.client.operation.duration` point, sampled or not, with the attributes, error
codes and correlated failure record of a SQLAlchemy statement. A statement that
SQLAlchemy runs has SQLAlchemy's span only.

Legacy keys on the duration metric (gap note, 2026-12-10): the legacy keys are guaranteed on spans only. On `db.client.operation.duration` the languages differ (measured on k8s01, SM11 runs sm11a and sm11b, 2026-12-10): Go and Python also write `db.system` and `db.name` (Prometheus `db_system`, `db_name`), Node.js only `db.system`, .NET neither. Select the metric by `db_system_name` (and `db_namespace`).

| Driver | Versions (tested) | Connections traced | Cursors traced |
|---|---|---|---|
| PyMySQL | `< 2` (1.0.2, 1.2.4) | `pymysql.connect()` | cursors from the connection's `cursor()`, of any class |
| mysqlclient | `< 3` (2.1.1, and the newest 2.x) | `MySQLdb.connect()` | cursors from the connection's `cursor()`, of any class |
| psycopg2 / psycopg2-binary | `>= 2.7.3.1` (2.9.9, 2.9.10, 2.9.13) | `psycopg2.connect()` | cursors from the connection's `cursor()`, of any class, named too |
| psycopg 3, sync and async | `>= 3.1` (3.1.18, 3.2.2, 3.3.10) | `psycopg.connect()`, `Connection.connect()`, `AsyncConnection.connect()` and subclasses | `cursor_factory` and `server_cursor_factory` as they are when `connect()` returns |

The extra installs no driver. MariaDB servers are reported as `mysql`. Not
traced: a failed connect, `commit` / `rollback`, `COPY`, psycopg's `stream()`,
a connection or cursor class called directly (`psycopg.ClientCursor(conn)`).
A statement passed as text is written to the span as it is, **also the `str` that
`mogrify()` or `as_string()` returned, with its values**. Details and limits:
HOW-TO §9 "Raw database drivers".

### MongoDB (`[mongo]`)

`staffops_otel_helper.ext.mongo.instrument_mongo()` traces pymongo, sync and
asyncio (specs/mongodb-instrumentation, task MT5). Call it **after**
`setup_telemetry()` (or pass `tracer_provider=` / `meter_provider=`) and
**before** creating clients:

- **One CLIENT span per API call** (`find {collection}`, `insert {collection}`,
  `bulkWrite {collection}`, `bulkWrite admin` for a client `bulk_write`,
  `commitTransaction admin`), scope `StaffOps.OtelHelper.Mongo`, retries,
  server selection and pool checkout inside it. A cursor batch your iteration
  requests is its own `getMore {collection}` span, a sibling of the cursor's
  span, with `db.mongodb.cursor_id` and a link to that span; iterating a
  buffered batch sends nothing and has no span. `killCursors` and `endSessions`
  have none. `create_collection(check_exists=True)` is two spans
  (`listCollections`, `create`).
- **Keys**: `db.system.name=mongodb` (and `db.system` unless
  `OTEL_SEMCONV_STABILITY_OPT_IN` holds `database` without `database/dup`),
  `db.namespace`, `db.collection.name`, `db.operation.name` = the command the
  call sends (`aggregate` for `count_documents`, `count` for
  `estimated_document_count`, `findAndModify` for `find_one_and_*`, the first key
  of `db.command(...)`; for a bulk: `insert` / `update` / `delete` when every
  request has one type, else `bulkWrite`), `db.operation.batch.size` for a
  `bulk_write` of two requests or more (never for `insert_many`),
  `server.address` = the client's configured address (seeds sorted and
  comma-joined, at most five, `mongodb+srv://<host>` for SRV; `server.port` only
  for one endpoint on another port than 27017), the last attempt's server in
  `network.peer.address` / `network.peer.port`. No query text.
- **Failures**: status ERROR without a description; `db.response.status_code` =
  `error.type` = the server code (for a bulk the write error with the lowest
  request index, then the write-concern error), else the exception's qualified
  class name (`pymongo.errors.AutoReconnect`). The server's message (never a
  document) and the stack go to one
  ERROR record in the span's context on `staffops_otel_helper.failure.mongo`,
  exported under scope `StaffOps.OtelHelper.Mongo` (the stdout fallback's
  `logger` field says the same); a sensitive command (`createUser`,
  `saslStart`, …) records no text. A retried attempt is a span event
  `otelhelper.db.attempt_failed` (code, type, peer; no message). The caller's
  cancellation (`asyncio.CancelledError`, `KeyboardInterrupt`) and an
  `abortTransaction` error the driver swallows are not failures.
- **Metric** `db.client.operation.duration` (s) once per call, equal to the
  span's duration, recorded in the span's context (its exemplar is the
  operation span), sampled or not; `metric_target=False` drops
  `db.namespace` and `db.collection.name` from the metric only.

Recorded gaps: a call that sends no command (server selection fails) has no
`db.namespace` / `db.collection.name` / `network.peer.*` and is named
`{op} {server.address}` from pymongo's operation label; namespace and collection
come from the first command, after the span starts; a client created before
`instrument_mongo()` has none of the command facts (one diagnostics line);
pymongo outside 4.17–4.20 is not patched (one diagnostics line); later exhaust-cursor
batches have no span before pymongo 4.20.1; commands of pymongo's internal
encryption clients count toward the application call. The record of
an unsampled call, or of a trace the gateway drops, does not resolve from Loki
to Tempo. Details, the full rules and examples: HOW-TO §9 "MongoDB".

### Instrumentation scopes of the opt-ins (semantic conventions v1.45)

The spans and metrics of `instrument_sql()`, `instrument_redis()` and
`instrument_aws()` (and of the deprecated `SQL` / `REDIS` / `AWS` flags) are
under `StaffOps.OtelHelper.Sql`, `StaffOps.OtelHelper.Redis` or
`StaffOps.OtelHelper.AWS`, the same names as Go and Node.js, with this
distribution's version as the scope version (`0.3.0rc3`; specs/semconv-v1.45
SV11, task SM14):

| Before (`otel_scope_name`, TraceQL `instrumentation:name`) | Now |
|---|---|
| `opentelemetry.instrumentation.sqlalchemy` (spans, pool metric), contrib's raw-driver names (spans) | `StaffOps.OtelHelper.Sql`, contrib's schema URL kept |
| `staffops_otel_helper.ext.sql` (`db.client.operation.duration`, no schema URL) | `StaffOps.OtelHelper.Sql`, schema URL `https://opentelemetry.io/schemas/1.45.0` |
| `opentelemetry.instrumentation.redis` | `StaffOps.OtelHelper.Redis` |
| `opentelemetry.instrumentation.botocore.<service>` (spans), Bedrock `gen_ai` metrics | `StaffOps.OtelHelper.AWS` (the per-service names are gone) |

One metric name never has two schema URLs under one scope. A
`disabled_metrics` pattern on either SQLAlchemy pool-metric name still drops it,
under the helper's scope and under contrib's (an application that runs
`SQLAlchemyInstrumentor` itself keeps contrib's scope). The system metrics keep
contrib's scope name and version; their schema URL is now `1.45.0`. Contrib
instrumentations you run yourself keep their upstream names.

HTTP and gRPC spans follow the same rule (task A37): every FastAPI / ASGI,
requests, httpx and gRPC span keeps status ERROR without a description and a
type-only `exception` event (once per exception object); server spans
(FastAPI / ASGI, gRPC server) write one correlated ERROR record per failed
span (a 5xx or an escaping exception; a gRPC server-error code or an
exception without a code) with the message, type, stack, a sampling-independent
`error.type` and the `http.*` / `rpc.*` attributes, sampled or not; client
spans write none. `uvicorn.error`'s own uncorrelated
traceback record stays (HOW-TO §2, "HTTP and gRPC exception detail").

### Disabled tracers (`disabled_tracers`)

For a library that traces through the global provider with no switch of its
own, such as a Kiota client (specs/scope-filter, task SFT5; example in HOW-TO
§6, "Spans of a library you do not control"):

```python
setup_telemetry(TelemetryOptions(disabled_tracers=[
    "com.microsoft.com:microsoft-kiota-http-httpx",
    "microsoft-python-kiota-abstractions",
]))
```

- **Matching.** A pattern matches the tracer name (the instrumentation scope
  name): `*` any run of characters (`.` and `/` included), `?` exactly one
  character, every other character literal (`[` too: this is not `fnmatch`),
  anchored at both ends, case-sensitive. The version, schema URL and
  attributes do not count. Items are trimmed, blank items ignored, duplicates
  collapsed; a value that is not a list (or tuple) of strings raises
  `ValueError`. `None`, `[]` or only blank items: no effect. No environment
  variable; `OTEL_PYTHON_TRACER_CONFIGURATOR` is not honored (one warning per
  process, the name only).
- **What a disabled tracer does.** It records and exports nothing, also when
  it was obtained before `setup_telemetry()` (a module-level
  `trace.get_tracer(...)`). Each `start_span` returns a new non-recording span
  carrying the parent's span context (the `context=` passed, else the current
  one; invalid without a parent). Under it, through `start_as_current_span`,
  `use_span` or `set_span_in_context`, a span of another tracer gets the
  original parent (local or remote), an injected `traceparent` carries the
  parent's span id and flags, and log records and metric exemplars carry the
  parent's ids. Calls on the span change nothing, the parent included.
- **The helper's HTTP spans.** The httpx client span the helper records under
  a disabled Kiota span has the caller's span as parent, and the server sees it
  in `traceparent`. Listing a contrib scope (`opentelemetry.instrumentation.httpx`,
  `opentelemetry.instrumentation.asgi`, `opentelemetry.instrumentation.grpc`, ...)
  disables those spans.
- **Failure records.** A disabled client scope writes no record (the client
  rule writes none anyway). A disabled FastAPI / ASGI or gRPC server scope still
  writes the one correlated record of a failed call, the only trace of the
  failure once the span is gone (owner ruling, 2026-12-10, as Go's handler
  panic); its ids are the inbound parent's, invalid without one. The record
  therefore hangs off the inbound caller's span, which may belong to another
  service, not off a local server span.
  `traced(..., tracer=<disabled>)` and `record_failure()` on a disabled span
  still write their one record, with the parent's ids, and do not mark the
  parent span.
- **Protected names.** Tracers whose name starts with `StaffOps.OtelHelper.`
  (the opt-ins' scopes, above) are never disabled. A pattern that can match one
  (`*`, `StaffOps.*`) is warned at setup (`helper scope stays enabled`), and a
  pattern made only of `*` gets a second warning (`disables every tracer`). A
  pattern on an opt-in's former upstream scope name
  (`opentelemetry.instrumentation.sqlalchemy`, `opentelemetry.instrumentation.redis`,
  `opentelemetry.instrumentation.botocore*`) has no effect on the opt-in's
  spans; it still disables an application's own use of that instrumentation.
  Upstream scopes the core installs (httpx, requests, ASGI, gRPC) and the
  default `otel-helper` scope are not protected.
- **Diagnostics.** With a usable pattern and traces on, every setup that
  installs the helper's TracerProvider writes one INFO line,
  `[OtelHelper] disabled tracers: "<pattern>", ...`, and the warnings above. With
  traces or the SDK disabled the option is validated and silent.
- **Scope.** Traces only: meters and loggers of a matching name are unaffected.

Limitations (design SF-D6.b):

- Only the first setup's list ever applies: after `shutdown_telemetry()` a new
  setup leaves traces off (OpenTelemetry Python sets the global provider once).
- No effect when another TracerProvider was already the global: the existing
  warning then ends with `and disabled_tracers has no effect`.
- A library given an explicit `tracer_provider` that is not the global is not
  filtered.

### OpenTelemetry 1.46 and semantic conventions v1.45

Measured with the same program on 1.45.3 / 0.66b3 and 1.46.1 / 0.67b1. The
resource schema URL is `https://opentelemetry.io/schemas/1.45.0` on every
version; the rest depends on the OpenTelemetry version you install:

- **Pool metric.** contrib 0.67 renames `db.client.connections.usage` to
  `db.client.connection.count` (`/metrics`:
  `db_client_connections_usage_connections` → `db_client_connection_count`), and
  its attributes `pool.name`, `state` to `db.client.connection.pool.name`,
  `db.client.connection.state`.
- **A full span drops new attributes**, not the oldest ones
  (`OTEL_SPAN_ATTRIBUTE_COUNT_LIMIT`, 128). On a span that is already full,
  the attributes written at its end (`error.type`, `rpc.status_code`) are lost;
  the status and the correlated record are not.
- **The first ERROR description stays.** A second `set_status(ERROR, ...)` no
  longer replaces it, and a bare ERROR no longer clears it. So a description
  *you* set on your own span stays when `traced` or `record_failure` marks it.
- **Baggage.** A space is sent as `%20`, not `+`, and `+` is no longer read as a
  space: `a b` from a Python service on ≤ 1.45 arrives as `a+b`. Keys are sent
  as they are; one that is not a valid token is left out with a warning. All
  `baggage` headers of a request are read, not only the first.
- **HTTP server `error.type`.** An exception after the response started (a
  stream that breaks after a 200) now has the exception's class name as
  `error.type` on the span and on `http.server.request.duration`.
- **Console log exporter** (`OTEL_LOGS_EXPORTER=console`): a new
  `instrumentation_scope` object. The stdout JSON of the helper is unchanged.
- **`opentelemetry._logs`, `opentelemetry.sdk._logs`** are deprecated aliases of
  `opentelemetry.logs`, `opentelemetry.sdk.logs`, and the SDK's `LoggingHandler`
  is gone: use the one of `opentelemetry.instrumentation.logging.handler`.
- **SQLAlchemy 2.1** is instrumented with contrib 0.67 (`< 2.2.0`).

## Public API

| Name | Purpose |
|---|---|
| `setup_telemetry(options=None)` | Configure everything; later calls return the first resolved options |
| `shutdown_telemetry(timeout_ms=30000)` | Flush and shut down; raises `RuntimeError` on failure or timeout |
| `TelemetryOptions` | Code configuration (fields in HOW-TO §12) |
| `get_tracer(name=None)` / `get_meter(name=None)` | Tracer / Meter from the global providers (default scope name `otel-helper`, shared with Go) |
| `start_root_span(tracer, name, **kwargs)` | Context manager starting a new trace; applies the failure rule below (0.3: no message, stack or description on the span) |
| `traced(name, *, tracer=None, root=False, **span_kwargs)` | Context manager and decorator (plain and `async def` functions): a span that gets status ERROR without description and `error.type` when the work raises, stays Unset on success, never Ok; the message and stack go to one correlated ERROR log record per helper span the failure crosses, no deduplication (HOW-TO §6 "Failures in your own spans") |
| `record_failure(exc, *, span=None)` | Applies the same rule to a span you hold (default: the current span), for handled failures; every call writes a record |
| `instrument_fastapi(app)` | Instrument an app whose `FastAPI` class was imported before setup |
| `metrics_app()` | ASGI app serving `/metrics` from the app's own server |
| `DEFAULT_HEALTH_PATHS` | `/health /healthz /ready /readyz /live /livez /ping /metrics` |
| `staffops_otel_helper.ext.{sql,redis,aws}` | `instrument_sql(engine=None)`, `instrument_redis()`, `instrument_aws()` → `bool` |
| `staffops_otel_helper.ext.mongo` | `instrument_mongo(*, metric_target=True, tracer_provider=None, meter_provider=None)` → `bool` (`[mongo]` extra) |

## Upgrading from 0.2

See [HOW-TO.md, "Migrating from 0.2 to 0.3"](HOW-TO.md#migrating-from-02-to-03)
and the root `CHANGELOG.md`. The biggest changes: stable HTTP metric names,
`OTEL_SERVICE_NAME` beats `SERVICE_NAME`, no `LOCAL` default environment,
timeouts in milliseconds, a parent-based sampler, no OTel log handler
without a logs exporter, and `start_root_span` no longer puts the exception
message and stack on the span (they go to a correlated log record).

## Architecture

```text
[ Python app ] --OTLP gRPC :4317 or HTTP :4318--> [ OTel Collector ] --> traces / metrics / logs backends
```

- The SDK samples parent-based always-on; tail sampling happens at the Collector.
- The SDK sets `service.name`, `deployment.environment.name` and
  `service.instance.id`; the Collector (`k8sattributes`) adds the rest.
- Nothing is exported directly to a backend; the only exception is the
  Prometheus `/metrics` fallback.
