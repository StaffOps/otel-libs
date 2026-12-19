# Parity fixture

`cases.json` is the shared, language-neutral contract for the helper libraries
([ADR-008](../specs/decisions/ADR-008-shared-parity-fixture.md),
[design D2](../specs/config-contract-v0.3/design.md)). Every language's test
suite runs every case. **`cases.json` is hand-maintained**: edit it directly
(there is no generator). **Never delete a case to make CI green** — mark it
`xfail:<task>`.

## Case format

```json
{
  "id": "export.http_path_prefix",
  "kind": "export",
  "requirement": "R1",
  "note": "optional free text",
  "env": {"OTEL_EXPORTER_OTLP_ENDPOINT": "http://{receiver}:4318/otlp"},
  "code": {},
  "input": {},
  "expect": {"received": {"traces": {"port": 4318, "path": "/otlp/v1/traces"}}},
  "status": {"go": "pass", "python": "xfail:A3", "dotnet": "xfail:phase-c", "nodejs": "pass"}
}
```

| Field | Meaning |
|---|---|
| `env` | Environment for the case. The runner first removes every `OTEL_*`, `SERVICE_NAME` and `ENVIRONMENT` variable and sets `OTEL_HELPER_METRICS_PORT=0` (cases may override it). |
| `code` | Options set in code, snake_case: `service_name`, `environment`, `otel_endpoint`, `otlp_protocol`, `metric_exporters`, `sample_ratio`, `debug`, `export_interval_ms`, `resource_attributes` (also `traces_endpoint`, `metrics_endpoint`, `logs_endpoint`, `insecure`, `compression`, `export_timeout_ms`, `health_paths`, and `disabled_signals` since A19; `prometheus_metrics_port` since A29; `http_opt_in_metrics` since A30; `disabled_tracers` since scope-filter SFT3, below). A key an adapter can't map is an adapter error (hard failure), so a case for an API that doesn't exist yet is `skip:<task>-…` until that task adds the API and the mapping. |
| `input` | Kind-specific parameters (schema below). |
| Placeholders | `{receiver}` (plain + TLS ports), `{receiver_tls}` (TLS on the standard port 4317), `{receiver_ipv6}`, `{receiver_ca}`. |

### Kinds

| Kind | `input` | Does | Snapshot fields (`expect` keys) |
|---|---|---|---|
| `resolve` | — | Setup, read what it installed | `resource` (all attributes of the installed resource), `metric_exporters` (the **effective** list: `[]` when metrics are disabled — `OTEL_HELPER_DISABLED_SIGNALS`, code disabled signals — or the SDK is, `OTEL_SDK_DISABLED=true`; defined 2026-10-29, A19 fix round), `metric_export_interval_ms`, `log_level`, `prometheus_metrics_port` (the resolved `/metrics` listener port; added 2026-11-02, A21), `prometheus_metrics_host` (the resolved bind address from `OTEL_EXPORTER_PROMETHEUS_HOST`: `""` = every interface, else the IP literal without brackets, `localhost` → `127.0.0.1`, an IPv4-mapped address (`::ffff:a.b.c.d`, any spelling) → its IPv4 literal; added 2026-11-05, A29), `http_opt_in_metrics` (the resolved HTTP opt-in metrics switch, a boolean; added 2026-11-07, A30), `exemplar_filter` (`always_on`, `always_off` or `trace_based`: the filter of the **installed** SDK MeterProvider, absent when none is installed — Go reads the SDK's unexported pipeline field by reflection, Python the provider's `_sdk_config`, .NET the `MeterProviderSdk` member by reflection, Node.js has none (`skip:no-upstream-node-exemplar-filter`); added 2026-11-10, .NET C9 fix round 1, task A33) |
| `export` | — | Setup, emit one span + counter + log, shut down, read the receiver | `received{traces,metrics,logs}` → records `{proto, tls, port, path, raw_path, encoding, headers, timeout_ms}` (`path` decoded, `raw_path` as sent with escapes kept; `timeout_ms` from the gRPC `grpc-timeout` header) |
| `sampler` | `scenario`: `root`, `remote_sampled`, `remote_unsampled`, `remote_sampled_debug_tracestate`, `remote_sampled_debug_baggage`, `local_child_of_root`, `local_child_of_remote_unsampled` | Start one span | `sampled`, `attributes` |
| `propagation` | `traceparent`, `tracestate` (an inbound context, strings; added 2026-11-19, A49; read by the Go, Python and Node.js drivers, no case uses them yet — the first one waits for .NET task C22) | Extract the inbound context with the configured propagator (none without `input`), then inject inside `parity-span`, started under it, with baggage `parity=1`. .NET does not read the input yet (task C22 of `specs/dotnet-otel-helper/tasks.md`, parked). *Updated 2026-11-30 (C22):* the .NET driver reads it too; case `propagation.traces_disabled_inbound_passed_unchanged` uses it, in every language | `headers` (sorted names), `traceparent`, `tracestate` (the injected values; absent when not injected; added 2026-11-19, A49; no case asserts them yet) |
| `http_server` | `requests`, `traceparent`, `child_span`, `allow_server_error` (fix round 2 of C10, 2026-11-10: without it a 5xx response is an adapter error in every driver, so a failing request cannot satisfy `server_spans: 0` or `requests_counted`), `response_status` (a JSON integer literal from 200 to 599 — `500.0` and `5e2` are rejected, 1xx is undefined: the status the handler answers, without an exception; a 5xx also needs `allow_server_error`; unset, the handler answers as before; added 2026-11-18, design D16) | Serve the requests through the helper's HTTP server instrumentation; optionally the handler starts `handler-child` | `response_statuses` (each request's HTTP status), `server_spans`, `server_continues_inbound` (a SERVER span exists and every SERVER span is in the inbound `traceparent`'s trace; added 2026-11-10, C10 fix round 1), `handler_child_spans`, `requests_counted` (HTTP server duration `_count` from the helper's `/metrics`), `scrape` (that `/metrics` text; added 2026-11-02, Node B7), `server_span_error_type` (the `error.type` attribute of the first SERVER span, when it is a string; a value of another type is reported as `<non-string:T>` with T `bool`, `int64`, `float64` or `slice`, so it never matches a string; `none` without a SERVER span; left out of the snapshot when the span has no `error.type`, so `{"absent": true}` asserts "a span, no attribute"; added 2026-11-18, design D16, R12), `server_span_attrs` (below), `resource_schema_url` (the schema URL of the installed provider's resource; left out when it has none; assert `server_spans` ≥ 1 with it, because Go reads it from a recorded span; both added 2026-12-07, semconv SM1) |
| `grpc_server` | `method` | One call on an instrumented server (`/parity.v1.Echo/NotFound` answers NOT_FOUND; added 2026-11-02, A22; `/parity.v1.Echo/FailedPrecondition` and `/parity.v1.Echo/Internal` answer FAILED_PRECONDITION and INTERNAL; added 2026-11-18, design D16) | `server_spans`, `rpcs_counted`, `call_ok`, `server_span_status` (status code of the first SERVER span: `UNSET`, `ERROR`, `OK`, or `none`; added 2026-11-02, A22), `server_span_name` (name of the first SERVER span, or `none`; added 2026-11-05, A30), `client_span_name` (the same for the first CLIENT span; added 2026-11-08, A30), `server_span_error_type` / `client_span_error_type` (the `error.type` of the first SERVER / CLIENT span, with the `http_server` rule: `none` without the span, left out when the span has none; added 2026-11-18, design D16, R12), `server_span_attrs` / `client_span_attrs` (below; added 2026-12-07, semconv SM1) |
| `logging` | optional `attributes` (an object of strings: the record's attributes, emitted in key order — Go `Warn(msg, k, v, …)`, Python `extra=`, Node.js `warn(msg, attributes)`, .NET the record state; added 2026-11-11, .NET C13), optional `in_span` (a boolean: the record is emitted inside a valid, non-recording span context with the fixed ids trace `4bf92f3577b34da6a3ce929d0e0e4736`, span `00f067aa0ba902b7`, whatever tracer is installed — Go `trace.ContextWithSpanContext` + `WarnContext`, Python `trace.use_span(NonRecordingSpan(…))`, Node.js `context.with(trace.setSpan(…, trace.wrapSpanContext(…)))`, .NET an `Activity` whose parent is the fixed span (its own span id cannot be set); added 2026-11-11, .NET C14a round 3, fixed ids round 4) | Emit one WARN record `parity-console-record` through the helper's logger | (common fields) |
| `metrics_scrape` | — | Increment `parity.requests` and `parity.payload` (unit `By`, by 5; added 2026-11-02, Node B7), record the Gauge `parity.utilization` (unit `1`, 0.5) and add 1 to the UpDownCounter `parity.inflight` (unit `1`; both A21), scrape the helper's `/metrics` | `scrape`, `scrape_status` (HTTP status of the mounted handler: 503 before/after/failed setup, 200 when Prometheus is deliberately inactive — design "Mounted /metrics handler status") |
| `metrics_listener` | `requests` (`"METHOD /path"` strings); optional `connect_host`: `"127.0.0.1"` (the default) or `"localhost"` (the runner connects to every address the resolver returns and sends `Host: localhost`; added 2026-11-11, .NET C12 fix round 1) | Set `OTEL_HELPER_METRICS_PORT` to a free port, set up, send each request to the helper's own listener (added 2026-11-02, A21) | `listener_statuses` (HTTP status per request) |
| `fork` | — | Python: import the helper, `os.fork()` twice, set up in each child (gunicorn `post_fork` model). Node.js: `cluster.fork()` twice, set up in each worker (design D-JS13). Go: `skip:no-prefork-model` | `instance_ids`, `instance_ids_distinct` |
| `scope_filter` | all optional: `scope` (non-empty string, `parity.lib`), `obtain` (`before_setup` \| `after_setup`, default `after_setup`), `parent` (`local` \| `remote` \| `none`, default `local`), `explicit_context` (boolean, `false`), `subscribe` (boolean, `true`; read by .NET only), `library_meter` (boolean, `false`) | Design SF-D8 of [`specs/scope-filter`](../specs/scope-filter/design.md) (added 2026-12-10, task SFT3): obtain the library tracer named `scope` (before or after setup); create the parent (`local` = span `parity-parent` from tracer `parity.app`; `remote` = a sampled remote context with the `logging` kind's fixed ids; `none` = empty context); start `parity-library` from the library tracer (with the parent context passed explicitly while the current context is empty when `explicit_context`), make it current, inject `traceparent`, start and end `parity-child` from `parity.app` under it; end the spans; with `library_meter` add 1 to counter `parity.lib.calls` from a meter named `scope` | `span_names` (sorted names of the recorded spans; the expectation is a sorted list of `parity-child`, `parity-library`, `parity-parent`), `child_parent` (`not_recorded` when `parity-child` is not recorded, else what its parent span id equals, tested in order: the recorded `parity-library` → `library`, a valid `parity-parent` → `parent`, the remote id → `remote`, invalid → `root`, else `other`), `injected_parent` (the same test on the injected `traceparent`'s parent id; `root` when nothing was injected), `metric_names` (sorted instrument names of the meter `scope`; needs `library_meter`) |
| `mongo_command` | `scenario` (required, one of the scenarios below); optional `failpoint` (`{"mode": {"times": n} or "alwaysOn", "data": {…}}`, `data.failCommands` a non-empty list of strings, no `appName`), `client_timeout_ms` (positive integer), `retry_reads` (boolean, default `true`), `metric_target` (boolean, default `true`: the package's metric-target option), `parent` (`app` \| `none`, default `app`) | Design MG-D8 of [`specs/mongodb-instrumentation`](../specs/mongodb-instrumentation/design.md) (added 2026-12-10, task MT3): against the replica set of `PARITY_MONGO_URI`, run the scenario through the language's MongoDB package, under the application span `parity-parent` (tracer `parity.app`) unless `parent` is `none`; details below | `span_names`, `spans`, `app_span_attribute_keys`, `records`, `record_count`, `metric`, `operation_names` (below) |
| `kafka_message`, `amqp_message` | `scenario` (required, one of the scenarios below) and the options of "Messaging cases" below | Design MQ-D21 of [`specs/messaging-instrumentation`](../specs/messaging-instrumentation/design.md) (added 2026-12-12, task MX4): against the broker of `PARITY_KAFKA_BOOTSTRAP` / `PARITY_RABBITMQ_URI`, run the scenario through the language's Kafka or RabbitMQ package; details below | `span_names`, `spans`, `records`, `record_count`, `metrics`, `message_headers`, `handler_baggage`, `dump` (below) |

`scope_filter` (SFT3, 2026-12-10). The four validators reject, as fixture errors:
an input value of the wrong type or outside its set; a `span_names` or
`metric_names` expectation that is not a sorted list (an unsorted one could never
match the sorted snapshot and would satisfy an `xfail` silently) or names a span
other than the three; a `child_parent` / `injected_parent` value outside its set;
`metric_names` without `library_meter`; and, in any kind, a code key
`disabled_tracers` that is not a list of strings. Seams, per driver:

| Driver | Span reader | Meter reader |
|---|---|---|
| Go | in-memory exporter registered on the installed SDK provider through the exported `SDKTracerProvider()` (SF-D6.a; the filter wraps the global). *Updated 2026-12-10 (SFT4):* until SFT4 this was the stub `paritySDKTracerProvider()`, which type-asserted the global | the installed `MeterProvider`'s first pipeline reader, reached by reflection and collected with the public `sdkmetric.Reader.Collect` |
| Python | in-memory exporter added to the installed provider after setup (the `sampler` / `http_server` seam) | an `InMemoryMetricReader` appended to the `metric_readers` of the SDK `MeterProvider` the helper builds (`MeterProvider.__init__` wrapped in the driver process, `library_meter` cases only) |
| Node.js | the `spanProcessors` setup option (the `http_server` seam) | `/testing` `getProviders().meterProvider._sharedState.metricCollectors[0].collect()` (SDK 3.0 internals: readers are accepted only at construction and the helper has no reader option) |
| .NET | the driver's in-memory processor; `parity.app` and, with `subscribe`, `scope` are added to `AdditionalActivitySources` before the code options (so `on_*` cases test the filter, not a missing subscription) | a `BaseExportingMetricReader` added with `ConfigureOpenTelemetryMeterProvider`, collected on demand; `scope` added to `AdditionalMeters` |

Go context is always explicit, so `explicit_context` changes nothing there; .NET has
no ambient remote context, so a `remote` parent is always passed explicitly.

*Until SFT4–SFT7 (2026-12-10):* no language has the option yet. Each adapter maps
the code key `disabled_tracers` and, while its language's API is missing, reports a
setup `error` naming the task (Go `parityDisabledTracersOption`, Python a
`TelemetryOptions` field lookup, .NET a reflection lookup of
`TelemetryOptions.DisabledTracers`; Node.js passes `disabledTracers` and the helper
rejects the unknown key itself). A case with the key is then a behavior mismatch,
so its strict `xfail:SFT4` (Go), `xfail:SFT5` (Python), `xfail:SFT6` (Node.js) or
`xfail:SFT7` (.NET) holds, and none can pass without the option, the
negative-control cases (`anchored_*`, `case_mismatch_kept`) included. Python and
.NET forward the key as soon as the member exists; Go's task replaces the stub.
This departs from the rule above (a key an adapter cannot map is an adapter error
and needs a `skip`), which would hide these cases until each task lands: **owner
ruling of 2026-12-10** (SFT3 review), which applies only where the owner rules it, as
here. The negative controls flip to XPASS (strict, so the build fails until their
status is flipped) as soon as the Python field or the .NET property exists, even
before the behavior is right. The Go stub does not forward by itself: until SFT4
replaces it, the Go cases stay `xfail:SFT4`, and only the `PARITY_RELEASE` gate
(`TestParityNoTaskSkipsAtRelease`) stops a release that forgot to. *Updated
2026-12-10 (SFT4):* Go now maps the key to `WithDisabledTracers(list)` and its
cases pass; the adapter's pending-error path is removed. *Updated 2026-12-10
(SFT5):* Python's `TelemetryOptions.disabled_tracers` exists; the adapter forwards
the key, its pending-error path (`PendingCodeKey`) is removed and the Python cases
pass. *Updated 2026-12-10 (SFT6):* Node.js `setup({ disabledTracers })` exists; the
adapter already passed the key, the helper no longer rejects it, and the 20 Node.js
cases with the key pass (seams unchanged). *Updated 2026-12-10 (SFT7):* .NET
`TelemetryOptions.DisabledTracers` exists; the adapter maps the key directly (its
reflection lookup and `PendingCodeKeyException` are removed) and the 20 .NET cases with the key
pass (seams unchanged); no `xfail:SFT*` status is left in the fixture. The `off_*`
twins carry no code key and pass in every language. A malformed value is still an
adapter error, and so is a .NET `DisabledTracers` member that is not a writable
`List<string>` (checked at map time).

`server_span_attrs` / `client_span_attrs`: the attributes of the first SERVER /
CLIENT span, each with its own JSON type (an integer `5` never matches `"5"`);
an attribute without a value is `null`, not absent; the object is
left out without such a span. The expectation maps attribute names to values or
matchers (`{"rpc.status_code": "OK", "rpc.system": {"absent": true}}`) and is
partial: attributes it does not name are not checked. An empty object, or a
matcher on the whole object (`{"not_contains": …}`), is a fixture error: the
runners disagree on an object's text form, so a case cannot sweep every
attribute: it names the keys that can carry the value
(`http.server_url_query_redacted`). `{"absent": true}` also holds without a span: assert a present
attribute of the same span (or `server_spans`) with it.

Common fields, every kind: `error` (present only when setup failed),
`diagnostics` (structured capture: Go — otel error handler, otel internal
logger, `slog`/`log` default; Python — every WARNING+ record and
`warnings.warn`), `helper_log` (the **helper's own** diagnostics only — Go:
`log`/`slog` records whose call site is a non-test file of the helper package;
Python: records from the `staffops_otel_helper` logger hierarchy; Node:
diagnostics-sink records with origin `helper`; helper diagnostics must use those
channels), `console` (process stdout + stderr) and `log`
(diagnostics + console). Redaction is asserted on `helper_log`: the SDKs echo
raw values in their own messages (Go `parse headers input`, Python's invalid
header warning), which R8 scopes out. Fixture errors fail the case whatever its status (both runners, plus a
well-formedness test in each suite): unknown or missing top-level keys
(allowed: `id kind requirement note env code input expect status`; required:
`id kind env code expect status`), unknown kind, an `expect`/`input` key
outside the kind's schema or with the wrong type, an object mixing matcher ops
with other keys (`{"regex": …, "contians": …}`), a non-compiling regex, an
invalid status or `python@sdk>=X.Y` override.

The fake receiver records only request headers whose name starts with
`x-parity` (plus `grpc-encoding` / `content-encoding` and `grpc-timeout`):
cases and probes that assert `headers` must use that prefix.

A request carrying `x-parity-echo-error` (any value) is answered with an error
that echoes its `x-parity-*` headers, as a collector or proxy echoing the
request would: OTLP/HTTP `400` with a JSON body, OTLP/gRPC `INVALID_ARGUMENT`
with them in the status message (added 2026-11-05, A29; cases
`export.http_error_body_header_values_not_logged`,
`export.grpc_error_details_header_values_masked`). The request is still
recorded. *A29 fix round (2026-11-05):* the 400 body also carries the
body-only marker `parity-body-marker` (a case asserts it is never logged), and
`x-parity-echo-error: token` echoes only the last space-separated part of each
other `x-parity-*` value (the credential of `Bearer <token>`): in the HTTP
reason phrase (`400 Rejected invalid token <t>`, HTTP/1.1) and in the gRPC
status message.

An OTLP/HTTP request whose path starts with `/parity-redirect-<letter>/`
(`a`=301, `b`=302, `c`=307, `d`=308) is answered with that status and a
`Location` on `/redirected/<rest>?token=parity-redirect-token` (A31, case
`export.http_redirect_refused_warned`). An OTLP/gRPC request carrying
`x-parity-grpc-redirect: <3xx code>` is answered with that HTTP/2 `:status` and
the same kind of `Location`, without a gRPC body or trailers (added 2026-11-18,
task A51; case `export.grpc_redirect_status_warned`).

Protocol, URL and TLS are asserted only by `export` cases (per signal, from
what reached the wire), never from resolved options.

### `expect`

| Form | Meaning |
|---|---|
| `"field": value` | exact (numbers compare as floats, lists in order) |
| `{"prefix": "…"}` / `{"regex": "…"}` | prefix / regex search (Go `regexp`, Python `re.search`, JS `RegExp` with the `u` flag). Dialect: the common subset of RE2, Python `re` and JS — no inline flags (`(?i)`), lookaround or backreferences |
| `{"absent": true}` | field not present |
| `{"not_contains": "…"}` | **extension**: substring must not appear (RE2 has no lookahead); holds when the field is absent |
| `{"all": [m1, m2]}` | **extension**: every matcher must hold |
| `{"lte": n}` / `{"gte": n}` | **extension**: numeric bounds. For a gRPC `timeout_ms` bound, `lte` is the configured value plus one encoding unit: `grpc-timeout` is rounded up to its unit (10 ms for 1–10 s in gRPC core) |
| nested object | matched key by key (partial) |
| `"error": "substr"` | setup fails with an error containing it; without an `error` key any error fails the case |
| `"warning": "substr"` | `log` contains it |
| `"warning_count": {"substr": n}` | **extension**: exactly `n` `diagnostics` lines contain it ("warned once") |
| `"received": {"<signal>": {...}}` | ≥ 1 record for the signal and **every** record matches; `{"absent": true}` = none |

Wire records are classified by signal from the gRPC service name or the HTTP
path. Only records sent to the receiver's addresses count. Records are not
filtered by port on purpose: a case expecting 443 must see the record that
went to 4317 to fail for the right reason.

### `status`

`pass` | `xfail:<task-or-phase>` | `skip:<reason>`. Node.js statuses waiting
for a Phase B task are `skip:B<n>-<reason>`, `B<n>` being the task in
`specs/nodejs-otel-helper/tasks.md` that flips them; the Node suite fails on a
skip that names no task and is not a recorded D-JS14 difference. **Strict**: an `xfail`
case that passes fails the build; only a behavior mismatch satisfies an
`xfail` — fixture and adapter errors never do. `python@sdk>=X.Y` overrides
`python` when the installed `opentelemetry-sdk` is at least X.Y (the highest
matching key wins).

Go accepted-difference skips (no task flips them; they stay at release):
`skip:no-prefork-model` (`fork.*`), `skip:no-logger-name`
(`logging.stdout_logger_field`, added 2026-11-11 with .NET C13: Go's
`NewLogger` / `NewSlogHandler` take no name, so its stdout line has no `logger`
field unless the record carries one — contract design D1 row "Stdout fallback
fields" (b), root README "Known emitted-telemetry gaps"), and the
`skip:no-upstream-go-*` / `skip:go-sdk-*` / `skip:no-detector-variable`
rows named in their cases' notes.

Accepted differences of the `scope_filter` cases (design SF-D8, SFT3,
2026-12-10), on the recorded lists below: `skip:dotnet-case-insensitive`
(.NET, `scope_filter.case_mismatch_kept`: .NET matches tracer names
case-insensitively, as its SDK subscribes sources, SF-D4) and
`skip:case-sensitive-languages` (Go, Python, Node.js,
`scope_filter.case_mismatch_disabled_dotnet`), the letter case twice; and
`skip:python-only-variable` (Go, Node.js, .NET,
`scope_filter.python_tracer_configurator_warned`: `OTEL_PYTHON_TRACER_CONFIGURATOR`
exists only in the Python SDK).

`mongo_command` (MT3, 2026-12-10; design MG-D8 of
[`specs/mongodb-instrumentation`](../specs/mongodb-instrumentation/design.md)). Every
case runs against a real single-member replica set started with
`--setParameter enableTestCommands=1` (the composite action `.github/actions/mongo`,
called by the Go, Python, Node.js and .NET jobs of `.github/workflows/ci.yml`; MT3).

- **Gate.** The runners read `PARITY_MONGO_URI` (a `mongodb://` URI with one host on
  the default port 27017: the cases assert that `server.port` is absent, MG-D2) and
  pass it to the driver through the environment. Without it a case is not spawned:
  it skips (Go, Python, Node.js) or is reported "not run" (.NET); with
  `PARITY_REQUIRE_MONGO` set (CI) that is a failure, like `PARITY_REQUIRE_FAKEOTLP`.
  `PARITY_RELEASE` checks statuses only.
- **Serial.** The server has one `failCommand` failpoint, so `mongo_command` cases run
  one at a time in every runner (with the export cases, or in their own serial
  group). Each case first sets the failpoint `off`, and its client sets an
  `appName` unique to the case, which the driver adds to `failpoint.data` (the
  fixture never sets it).
- **Order of a case.** (1) With a client that the helper does not instrument, or
  before the package's instrumentation is installed (Python and Node.js patch
  classes, so the seeding client is closed before `instrument_mongo()` /
  `mongoInstrumentation()`): drop database `parity_mongo`, seed the scenario's
  data, configure the failpoint. (2) Set up the helper with the case's `env` and
  `code`, install the package (metric-target option from `metric_target`), create
  the instrumented client (`retryReads` from `retry_reads`, the case's `appName`).
  (3) Start `parity-parent` (unless `parent` is `none`), run the scenario inside it,
  end it. (4) Build the snapshot from what the helper's providers recorded, then
  turn the failpoint off and drop the database. Spans, records and metric points of
  step 1 and 4 must not appear in the snapshot.
- **Readers.** Spans: an in-memory span exporter on the installed provider (the
  `scope_filter` seams); records: an in-memory log exporter or processor on the
  installed logger provider; metric: an in-memory reader on the installed
  `MeterProvider`, collected once at step 4. Each package task (MT4 Go, MT5 Python,
  MT6 Node.js, MT9c .NET) adds its readers here when it replaces its placeholder.
  *Go (MT4, 2026-12-10):* spans through a processor registered on the helper's SDK
  `TracerProvider` (in start order, so the backdated `getMore` spans keep their
  place); records from the helper's stdout JSON channel (no logs exporter is
  configured, so a record takes that channel, its scope in the `logger` field);
  the metric from an SDK `MeterProvider` with a manual reader passed to the package
  with `otelmongo.WithMeterProvider` (an SDK provider's readers are fixed when it is
  built, so the installed one cannot take an in-memory reader). The cases run in the
  test process, one at a time, each between `otelhelper.Setup` and its `Shutdown`.
  *Python (MT5, 2026-12-10):* one driver process per case (`python/tests/parity_driver.py`
  `kind_mongo_command`); seeding with a pymongo client closed before `instrument_mongo()`;
  spans through a start-order span processor added to the helper's `TracerProvider`;
  records through the helper's own `HelperLogHandler` (the package-scope mapping of
  MG-D9) on an in-memory logger provider, attached to the package's record logger
  `staffops_otel_helper.failure.mongo`; the metric through an `InMemoryMetricReader`
  appended to the helper's SDK `MeterProvider` (the `scope_filter` seam), so the
  helper's exemplar filter applies. `find_one_cancelled` uses an `AsyncMongoClient`.
  *Node.js (MT6, 2026-12-10):* one driver process per case (`nodejs/test/parity/driver.cjs`
  `kindMongoCommand`); seeding with a client closed before `setup()` enables the package
  (the driver is already loaded: the package re-requires its cached files on the first
  enable, so the patches are on the same modules and prototypes); spans through a
  start-order span processor passed to `setup()` (`spanProcessors`); records from the
  helper's stdout JSON channel (no logs exporter is configured: the scope is the `logger`
  field, as the Go runner); the metric from the first metric collector of the installed
  SDK `MeterProvider` (the `scope_filter` seam; no exemplars, `skip:no-upstream-node-exemplars`).
  `find_one_cancelled` aborts an `AbortSignal` and waits (at most 5 s) for the find's span
  to end, since the command can outlive the caller. Scenario `operation_name_table`, label
  `watch`: the driver's `watch()` sends nothing, and the stream's first iteration sends the
  `aggregate` and at once a `getMore` (mongodb 7.x `AbstractCursor.fetchBatch`); the label
  covers the `watch()` call and the stream's first iteration up to the start of its first
  span, the `aggregate`. *Corrected 2026-12-11 (MT6 CI on aa7dd47):* scenario
  `change_stream_resume` passes the batch size 0 as the aggregate's `cursor: {batchSize: 0}`
  option: the driver drops a `batchSize` of 0 (`if (options.batchSize && …)`, mongodb 7.x
  `src/operations/aggregate.ts:133`), so the first batch held the change and no `getMore` was
  sent. `client_timeout_ms` is `timeoutMS` on mongodb 7.0–7.7 only: from 7.8 the driver ignores
  `timeoutMS` (its `mongodb.d.ts`: "`timeoutMS` has no effect"), so the runner sets the client's
  `socketTimeoutMS` instead (a client-side deadline, `MongoNetworkTimeoutError`, as the case allows).
  *.NET (MT9c, 2026-12-11):* one driver process per case (`dotnet/StaffOps.OtelHelper.ParityDriver`,
  `MongoCommand.cs`); seeding with a `MongoClient` disposed before the host is built (no listener on
  `MongoDB.Driver` yet); the host gets `AddOtelHelperMongo()` and the client
  `MongoClientSettings.WithOtelHelper()`. Spans through a start-order processor on the helper's tracer
  provider, kept when they end recorded and with `db.system.name`: the driver's operation spans and the
  promoted spans (MG-D7: command spans have `Recorded` cleared, the `transaction` pseudo span loses
  `db.system.name`); records through an `ILoggerProvider` on the host's logger factory, category
  `StaffOps.OtelHelper.Mongo`, the context from the record's `span_id` transport attribute (what the helper's
  correlation processor and stdout line read; the transport attributes are not listed); the metric through
  an in-memory reader on the installed `MeterProvider` (the `scope_filter` seam). `client_timeout_ms` is the
  client's `SocketTimeout`: the operation timeout (CSOT) is internal in MongoDB.Driver 3.x
  (`MongoClientSettings.Timeout`), so, as on Node.js, a socket read timeout (`MongoConnectionException` around a
  `TimeoutException`). `change_stream_resume` needs batch size 0, which `ChangeStreamOptions.BatchSize`
  rejects (`> 0`): the runner sets the options' private `_batchSize` field to 0, which the driver copies
  unchecked to the change-stream operation and its aggregate (the first and the resumed one), as the other
  runners send `cursor: {batchSize: 0}`.

Scenarios (database `parity_mongo`, collection `items`, a second collection
`items2`; documents are `{_id: <int>}` unless stated; "seed" is step 1):

| Scenario | Seed | Calls (step 3, in order) |
|---|---|---|
| `find` | `_id` 1–3 | `find({})` sorted by `_id`, batch size 2; read the 2 documents of the first batch; close the cursor (a `killCursors`, inside `parity-parent`) |
| `find_one` | `_id` 1 | `findOne({_id: 1})`; with `client_timeout_ms` the call's client-side operation timeout (Go `context.WithTimeout`, Python `pymongo.timeout()`, Node.js `timeoutMS`, .NET the operation `Timeout`): never a cancellation token. *Corrected 2026-12-11 (MT9c):* .NET's operation timeout is internal in MongoDB.Driver 3.x, the .NET runner sets the client's `SocketTimeout` (Node.js from mongodb 7.8 `socketTimeoutMS`, readers above) |
| `find_one_cancelled` | `_id` 1 | `findOne({_id: 1})` cancelled by the caller 200 ms after the call starts (Go context cancel, Python an `AsyncMongoClient` task cancelled, Node.js an `AbortSignal`, .NET a `CancellationToken`) |
| `cursor_batches` | `_id` 1–5 | `find({})` sorted by `_id`, batch size 2, iterated to the end: `find` + two `getMore` (the last batch is partial, so the server closes the cursor) |
| `insert_many_ordered_duplicate` | `_id` 1 | ordered `insertMany([2, 1, 3])` (duplicate key at index 1) |
| `insert_many_unordered_duplicate` | `_id` 1 | unordered `insertMany([1, 2, 2])` (duplicate keys at indexes 0 and 2) |
| `bulk_write_mixed_ordered_duplicate` | `_id` 1 | ordered `bulkWrite([InsertOne 2, UpdateOne {_id: 2} $set n=1, InsertOne 1])` |
| `bulk_write_unordered_duplicate_update` | `_id` 1 | unordered `bulkWrite([InsertOne 1, UpdateOne {_id: 1} $set n=1])` |
| `insert_many_two_batches` | — | `insertMany` of `_id` 0–100000 (100001 documents, above `maxWriteBatchSize`) |
| `bulk_names_and_size` | `{_id: 1, n: 0}`, `{_id: 2, n: 0}` | `bulkWrite` of `[InsertOne 10, InsertOne 11]`, `[UpdateOne 1, UpdateOne 2]`, `[ReplaceOne 1, ReplaceOne 2]` (replacement `{n: 1}`), `[UpdateOne 1, UpdateMany {}]`, `[UpdateOne 1, ReplaceOne 2]`, `[InsertOne 12]`; then `insertMany([13, 14])` (updates `$set n=2`) |
| `client_bulk_write` | — | client `bulkWrite([insertOne parity_mongo.items 1, insertOne parity_mongo.items2 1])`, ordered |
| `client_bulk_write_errors` | `items` `_id` 1; `items2` created with validator `{$jsonSchema: {required: ["x"]}}` | unordered client `bulkWrite([insertOne items2 {_id: 5}, insertOne items 1])` (121 at index 0, 11000 at index 1) |
| `change_stream_resume` | `_id` 1, inserted after the seeding client read the cluster time | `watch()` on `items` with `startAtOperationTime` = that cluster time and batch size 0 (empty first batch); iterate until the change event arrives (the failpoint fails the first `getMore`, the driver resumes); close the stream |
| `count_names` | `_id` 1–2 | `countDocuments({})`; `estimatedDocumentCount()` |
| `cleanup_commands` | `_id` 1–3 | `find({})` batch size 1, read 1 document, close the cursor; an explicit session, `findOne({_id: 1})` in it, end the session; close the client (`endSessions`) |
| `sensitive_command` | — | `runCommand({createUser: "parity_user", pwd: "parity-test-only", roles: []})` on `parity_mongo` |
| `operation_name_table` | `_id` 1–3 | one call per key of `operation_names` in case `mongo.operation_names` (the shared operation-name table of MG-D2), in that order: `find` and `findOne` (`{_id: 1}`), `insertOne`, `insertMany` (two documents), `updateOne`, `updateMany`, `replaceOne`, `deleteOne`, `deleteMany`, the three `findOneAnd*`, `countDocuments`, `estimatedDocumentCount`, `distinct("_id")`, `aggregate([])`, `createIndex({n: 1})`, `listIndexes`, `dropIndex("n_1")`, `listCollections`, `listDatabases`, create collection `c2` (Python `check_exists=False`), create view `v2` on `items`, rename `c2` to `c3`, drop `c3`, `bulkWrite` of two inserts, `bulkWrite` of an insert and an update, `runCommand({ping: 1})`, `watch()` (the label covers the `watch` call only; *corrected 2026-12-10, MT4 CI:* it was "`watch()` plus one `tryNext` (await 1 ms)" expecting `aggregate,getMore`, but whether a first `tryNext` sends a `getMore` is driver-specific: Go's first `TryNext` consumes the empty first batch with no command, `x/mongo/driver/batch_cursor.go:269-272` at v2.10.2, so per MG-D2 "no command, no span" it has no span), a transaction with one insert then `commitTransaction`, a transaction with one insert then `abortTransaction`: the `commitTransaction` / `abortTransaction` label covers only the commit or abort call, the session, the transaction start and the insert are set-up outside any label |

Snapshot fields:

| Field | Value |
|---|---|
| `span_names` | names of the recorded database spans, in start order: the helper's spans (Go, Python, Node.js) or the driver's operation spans and promoted spans (.NET, MG-D7); `parity-parent` is not listed |
| `spans` | an object keyed by the index of a span in `span_names` (`"0"`, `"1"`, …), each with `name`, `kind` (`CLIENT`, `INTERNAL`, …), `scope` (instrumentation scope name), `status` (`UNSET`, `ERROR`, `OK`), `status_description`, `server_address` (`configured` when `server.address` equals the host of `PARITY_MONGO_URI`, `other`, `absent`), `status_code_consistent` (`true` when `db.response.status_code` is absent, or is a decimal string equal to `error.type`), `attributes` (each value with its JSON type), `event_names` (in order), `events` (keyed by index: `name`, `attributes`), `links` (references, below), `parent` (reference), `duration_s` (seconds, a number) |
| `app_span_attribute_keys` | sorted attribute keys of `parity-parent` |
| `records` / `record_count` | the log records of the package scope's logger (MG-D9) keyed by index in emit order — `scope`, `severity` (`ERROR`, …), `body`, `attributes`, `context` (reference of the record's span id; `none` without a valid context) — and their number |
| `metric` | `db.client.operation.duration`: `scope`, `unit`, `count` (observations of every series), `series` keyed by index in the order of their attribute sets sorted by key and value: `attributes`, `count`, `server_address` (as for spans), `exemplar` (reference of the first exemplar's span id; `none` without one). Present, with `count` 0, when nothing was recorded |
| `operation_names` | scenario `operation_name_table` only: each call's label → the `db.operation.name` of the spans that call started, comma-joined in start order (`<none>` when it started none) |

References: `span:<i>` (the span at index `i` of `span_names`), `app` (`parity-parent`),
`root` (no parent; `parent` only), `other` (a valid id that is neither), `none`
(`context` and `exemplar` only: no valid id). The attribute `db.mongodb.cursor_id`
is replaced, wherever it appears, by `cursor:<k>`: `k` numbers the distinct non-zero
values in order of first appearance over the spans in start order (`cursor:0` for
0, `<non-int:T>` for a value that is not an integer), so cases compare cursor ids
across spans without their run-time values.

The four validators reject, as fixture errors: a missing or unknown `scenario`; a
`failpoint` that is not exactly `{mode, data}`, a `mode` other than `"alwaysOn"` or
`{"times": <positive integer literal>}`, a `data` without a non-empty
`failCommands` list of strings, with `appName`, or with a key outside
`failCommands`, `closeConnection`, `errorCode`, `blockConnection`, `blockTimeMS`,
`errorLabels`, `writeConcernError`, `errorExtraInfo`, `failInternalCommands`
(`errorCode` and `blockTimeMS` integer literals ≥ 0, the three flags booleans); a non-positive or non-integer
`client_timeout_ms`; a non-boolean `retry_reads` / `metric_target`; a `parent`
outside `app` / `none`; a `span_names` that is not a list of strings; an
unsorted `app_span_attribute_keys`; a `record_count` that is not a non-negative
integer literal; `operation_names` that is not a non-empty object of strings, or
outside scenario `operation_name_table`; `spans`, `records`, `events` or
`metric.series` that are not non-empty objects keyed by decimal indexes (no leading
zero); an unknown field of a span, event, record, metric or series; a `status`,
`kind` or `server_address` outside its set; a reference outside its set; an empty
`attributes` object or one that is a matcher; and a plain object on a leaf field
(a matcher object is allowed: `{"gte": 0.2}`). Integer literals are checked as
written in every runner (Node.js through the `parseFixture` reviver, as for
`response_status`).

*Until MT4, MT5, MT6 and MT9c (2026-12-10):* no language has the package yet. Each
driver answers `mongo_command` with a setup `error` naming its task, so every case
is a behavior mismatch and its strict `xfail:MT4` (Go), `xfail:MT5` (Python),
`xfail:MT6` (Node.js) or `xfail:MT9c` (.NET) holds; it can never be an adapter error
or `adapter_pending` (which would fail the run). Without `PARITY_MONGO_URI` the
cases skip before the driver runs. **Go:** the core runner (`go/parity_test.go`)
validates every `mongo_command` case and skips it: the runner is part of
`go/ext/otelmongo` (MT4), so the core module never requires the driver (MG-D8).
MT4 adds that runner, which reads `../../../parity/cases.json`, applies the shared
`go` status, and takes the loader, the validator, the matcher and the status
helpers from an internal non-test package (`go/internal/paritytest`, Q4), into which
MT4 moves them out of `go/parity_match_test.go`; until then the core skip keeps the
`go` statuses from being run anywhere, and `TestParityNoTaskSkipsAtRelease` still
fails a Go release while one is an `xfail`.
*Amended 2026-12-10 (MT4):* the Go runner is
`go/ext/otelmongo/parity_test.go` (`TestMongoParity`), on the helpers of
`go/internal/paritytest`; the Go statuses of the kind are `pass` (the .NET-only twin
keeps `skip:mongo-helper-span-scope`).

Accepted differences of the `mongo_command` cases (the MG-D8 per-language table;
each case's note names the ruling), on the recorded lists:

| Status | Language | Case | Why |
|---|---|---|---|
| `skip:dotnet-mongo-native-span-scope` | .NET | `mongo.find_span_scope_helper` | the operation span is the driver's, scope `MongoDB.Driver` (owner Q17, 2026-12-04); asserted by `mongo.find_span_scope_dotnet` |
| `skip:mongo-helper-span-scope` | Go, Python, Node.js | `mongo.find_span_scope_dotnet` | they create their own spans, scope `StaffOps.OtelHelper.Mongo` |
| `skip:dotnet-mongo-no-getmore-link` | .NET | `mongo.getmore_link`, `mongo.change_stream_resume_links` | the promoted `getMore` span is the driver's; its links are fixed at creation (MG-D2, MG-D7) |
| `skip:dotnet-mongo-no-insert-batch-size` | .NET | `mongo.bulk_batch_size_inserts` | the native `insert` never carries `db.operation.batch.size` (owner Q20, 2026-12-07) |
| `skip:dotnet-mongo-no-sensitive-code` | .NET | `mongo.sensitive_command_code` | no server code for a sensitive command (MG-D7) |
| `skip:no-upstream-node-exemplars` | Node.js | `mongo.operation_duration_exemplar` | `@opentelemetry/sdk-metrics` has no exemplar support (MG6, MG-D6); `mongo.operation_duration_metric` asserts the rest of the point |
| `skip:kafkajs-acks0-no-partition` | Node.js | `kafka.acks0_no_offset` | kafkajs returns no record metadata under `acks: 0`, so the send span has no partition unless the application picks it (owner ruling 2026-12-14, MX14; design MQ-D11) |

*Dropped 2026-12-11 (MT9c):* `skip:dotnet-mongo-no-failed-bulk-size` (.NET, `mongo.client_bulk_error_batch_size`).
The owner ruling of 2026-12-11 (MT9a review M5) sets the requests sent on a failed or cancelled bulk too, so
the case runs and passes on .NET; insert-only bulks keep `skip:dotnet-mongo-no-insert-batch-size`.

Two MG-D8 table rows are not statuses: Node.js `network.peer.*` and the attempt
event (`mongo.find_network_peer`, `mongo.retry_attempt_event`) pass (*MT6, 2026-12-10:*
the package patches `Connection.prototype.command`, which each attempt awaits inside the
operation's async context; *owner ruling 2026-12-10:* command monitoring is never turned on;
`network.peer.*` falls back to the operation's last server);
Python's `client_bulk` (pymongo ≥ 4.9) and Node.js's (drivers with the API) are
handled by MT5 / MT6 on the legs whose driver lacks the API. *Python (MT5,
2026-12-10):* no leg lacks it, the `[mongo]` floor is pymongo 4.17; the Python statuses
of the kind are `pass` (the .NET-only twin keeps `skip:mongo-helper-span-scope`). *Node.js (MT6,
2026-12-10):* the driver floor is mongodb 7.0, which has client `bulkWrite`; the Node.js statuses
of the kind are `pass`, except the two accepted differences (`skip:mongo-helper-span-scope`,
`skip:no-upstream-node-exemplars`).
*.NET (MT9c, 2026-12-11):* the .NET statuses of the kind are `pass`, except the accepted differences
`skip:dotnet-mongo-native-span-scope`, `skip:dotnet-mongo-no-getmore-link` (two cases),
`skip:dotnet-mongo-no-insert-batch-size` and `skip:dotnet-mongo-no-sensitive-code`.

#### Messaging cases (`kafka_message`, `amqp_message`)

Added 2026-12-12 (task MX4; design MQ-D21 of
[`specs/messaging-instrumentation`](../specs/messaging-instrumentation/design.md)). Every
case runs against a real broker: the Kafka and RabbitMQ service containers of the Go,
Python, Node.js and .NET jobs of `.github/workflows/ci.yml`.

- **Gate.** `kafka_message` reads `PARITY_KAFKA_BOOTSTRAP` (`host:port`, one broker),
  `amqp_message` reads `PARITY_RABBITMQ_URI` (`amqp://user:password@host:port/vhost`); the
  runner passes the variable to the driver through the environment. Without it a case is not
  spawned: it skips (Go, Python, Node.js) or is reported "not run" (.NET); with
  `PARITY_REQUIRE_KAFKA` / `PARITY_REQUIRE_RABBITMQ` set (CI) that is a failure, as
  `PARITY_REQUIRE_MONGO`. The same variables in the four runners (Go
  `paritytest.BrokerGates`, Python `_BROKER_GATES`, Node.js `BROKER_GATES`, .NET
  `ParityHarness.BrokerGates`). `PARITY_RELEASE` checks statuses only.
- **Serial.** The cases share fixed topics and queues, so they run one at a time in every
  runner, after the concurrent kinds.
- **Go.** The core runner (`go/parity_test.go`) validates every messaging case and skips it,
  so the core module never requires a broker client. The parity tests of `go/ext/otelkafka`
  (MX5) and `go/ext/otelrabbitmq` (MX6) read `../../../parity/cases.json` and call
  `paritytest.RunBrokerCases` (`go/internal/paritytest/broker.go`: the gate, the shared `go`
  status, strict xfail, serial order) with their scenario runner.
- **Python, Kafka** (*added 2026-12-12, MX7*). `kind_kafka_message` of `tests/parity_driver.py` creates the
  topics with an uninstrumented `AdminClient`, sends with `kafka_producer()` and serves the delivery report
  with `flush()`, and reads the sent message with a `kafka_consumer()` that has `group.id` set but is
  **assigned** the sent partition at the sent offset (no group join, no commit; Go joins `parity-group`).
  The `dump`'s `console` is the driver's own `sys.stdout` / `sys.stderr` text.
- **Node.js, Kafka** (*added 2026-12-12, MX9*). `kindKafkaMessage` of `nodejs/test/parity/driver.cjs` creates
  `kafkaInstrumentation()` before it requires kafkajs (so `setup()` patches the cached entry and the patched `Kafka`
  constructor records the brokers), creates the topics with an admin client (never instrumented), sends with a
  producer of the patched class (`acks: -1`, no compression), and reads the sent message with a group consumer of
  `parity-group` (no commits, from the start of the topic) through `eachBatch`, which has no automatic span,
  handing only the message at the sent partition and offset to `withProcessSpan()` with the consumer (as Go hands
  it to `Process`). The raw send of `duplicate_traceparent` runs in a context that suppresses tracing. The
  fire-and-forget send is not awaited by the scenario; the runner waits for its promise before the snapshot. The
  `dump`'s `console` is the child's own stdout and stderr text; every kafkajs client logs nothing
  (`logLevel.NOTHING`). Metrics have no exemplars (`exemplar: none`, MQ-D14).
- **.NET, Kafka** (*added 2026-12-12, MX11*). `KafkaMessageAsync` (`dotnet/StaffOps.OtelHelper.ParityDriver/KafkaMessage.cs`)
  creates the topics with an uninstrumented `AdminClient`, sets the helper up with `AddOtelHelperKafka()`, sends with a
  producer of `OtelHelperProducerBuilder` (`acks=all`, `compression.type=none`; `ProduceAsync`, or `Produce(…, handler)`
  for the fire-and-forget scenario, waiting for the handler), and reads the sent message with a consumer of
  `OtelHelperConsumerBuilder` that has `group.id` = `parity-group` but is **assigned** the sent partition at the sent
  offset (as Python), handing it to `ProcessAsync`. The raw send of `duplicate_traceparent` uses a plain
  `ProducerBuilder`. Records come from an `ILoggerProvider` on the host (category `StaffOps.OtelHelper.Failure`, selected
  by `messaging.system.name`); the `dump`'s `console` is the driver's standard error during the case, captured by a tee
  (the driver writes its standard output there too).
- **Python, RabbitMQ** (*added 2026-12-12, MX8*). `kind_amqp_message` of `tests/parity_driver.py` creates
  the broker objects (and seeds `parity.dlq` for `queue_depth`) on a pika connection closed before
  `instrument_rabbitmq()`, whose patches are per class. The client is pika's `BlockingConnection` (the confirm
  nack is mapped on a blocking channel, MQ-D24), or aio-pika with `PARITY_AMQP_CLIENT=aio-pika`, which CI runs
  as a second pass of the `amqp` cases. The process step reads with the raw consumer
  (`BlockingChannel.consume()` / `queue.iterator()`) and hands the delivery to `process()`. The driver sets
  the `pika`, `aio_pika` and `aiormq` loggers to ERROR: their INFO lines quote the connection parameters,
  the virtual host included, and would reach the `console` of `amqp.no_secrets` through the helper's stdout
  log handler (the application's library logging, not the helper's telemetry). The `dump`'s `console` is the
  driver's own `sys.stdout` / `sys.stderr` text.
- **Node.js, RabbitMQ** (*added 2026-12-12, MX10*). `kindAmqpMessage` of `nodejs/test/parity/driver.cjs` calls
  `setup()` with `rabbitmqInstrumentation()` first and requires amqplib after it (its files are patched on load, so
  `connect()` records the configured address); step 1 then runs on its own amqplib connection in a context that
  suppresses tracing (`suppressTracing()`'s key), which the package honours on sends, so none of its calls reaches
  the snapshot (the other runners do step 1 before installing the package). The process step reads with the raw
  `get` of a channel and hands the delivery to `withProcessSpan()`; the cancelled handler throws an `AbortError`.
  The `dump`'s `console` is the child's own stdout and stderr text. Metrics have no exemplars (`exemplar: none`,
  MQ-D14).
- **.NET, RabbitMQ** (*added 2026-12-12, MX12*). `AmqpMessageAsync` (`dotnet/StaffOps.OtelHelper.ParityDriver/AmqpMessage.cs`)
  creates the broker objects on a connection of a `ConnectionFactory` the helper did not configure, before the helper
  exists, sets the helper up with `AddOtelHelperRabbitMQ()`, then publishes with the package's `PublishAsync` on a channel
  of `CreateOtelHelperChannelAsync` from a `UseOtelHelper()` factory (`broker_failure`: a channel with publisher
  confirmation tracking, so the nack is a `PublishException`). The process step reads with the raw `BasicGetAsync` and
  hands the delivery to `ProcessAsync` (`RabbitMQDelivery.FromGet`); the cancelled handler throws an
  `OperationCanceledException` on the caller's cancelled token. The gauge is `RabbitMQQueueDepth.Register` with the
  factory's virtual host. Records come from an `ILoggerProvider` on the host (category `StaffOps.OtelHelper.Failure`,
  selected by `messaging.system.name`); the `dump`'s `console` is the driver's standard error during the case, captured
  by a tee.
- **Broker objects** (created by step 1 when missing, idempotently; a 'missing' error is
  ignored). Kafka: topics `parity.messages` and `parity.small`
  (`max.message.bytes=1024`), one partition each; consumer group `parity-group`; client id
  `parity-client`. RabbitMQ: direct exchange `parity.exchange`; queue `parity.queue` bound
  with routing key `parity.key`; queue `parity.reject` (`x-max-length=0`,
  `x-overflow=reject-publish`); queue `parity.dlq`; direct exchange `parity.unbound`, never
  bound (*added 2026-12-16, MX22*). Step 1 purges the queues the case uses.
  *Added 2026-12-12 (MX6):* the exchanges and the three queues are declared **durable**, not
  exclusive and not auto-delete, by every runner (the same flags, so a declare on a shared
  broker never answers `precondition-failed`). RabbitMQ 4 deprecates transient non-exclusive
  queues (deprecated feature `transient_nonexcl_queues`). The `queue: anonymous` /
  `temporary` queues are exclusive and auto-delete, which the deprecation does not cover.
  Every message carries the header `x-parity-app: 1`; every RabbitMQ message the properties
  `message_id=parity-message-id` and `correlation_id=parity-correlation-id`.
- **Order of a case.** (1) With a client the helper does not instrument: create or purge the
  broker objects. (2) Set up the helper with the case's `env` and `code`, install the package
  (key option from `key_option`, destination template from `template`). (3) Run the scenario.
  The sends run inside the application span `parity-parent` (tracer `parity.app`; not with
  `parent: none`) with the baggage `parity=1`. The process step receives the message with a
  raw consumer and hands it to the package's process wrapper (or the automatic process path
  where the language has one, MQ-D3), inside the span `parity-consumer` with
  `process_parent: consumer`, else with no current span; the link-only option from
  `link_only`; the handler records the baggage value `parity` it sees. A delivery the handler
  did not settle is acknowledged (or nacked without requeue after a failure) by the runner
  after the wrapper returned, outside every span. (4) Build the snapshot from what the
  helper's providers recorded (the readers of `mongo_command`: an in-memory span processor in
  start order, the failure records, an in-memory metric reader collected once), then close
  the clients. Spans and points of steps 1 and 4 must not appear in the snapshot.
- **Fixed ids.** The outbox's stored context is
  `00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01` with the baggage `parity=stored`
  (ref `stored`). Extra link *i* is the sampled span `e00000000000000<i+1>` of trace
  `0af7651916cd43dd8448eb211c8031a0` (ref `extra:<i>`); after them the runner passes one
  invalid span context, which must be dropped. The decoy traceparent of
  `duplicate_traceparent` / `preset_traceparent` is
  `00-11111111111111111111111111111111-2222222222222222-01`.
- **Sentinels** (`sentinels: true`): the header `x-parity-secret: parity-secret-header` and a
  payload with `parity-secret-payload`; for RabbitMQ the CI broker's password and vhost
  carry the `parity-secret` prefix as well, so they are in `PARITY_RABBITMQ_URI`.

Scenarios:

| Scenario | Kind | Calls (step 3) |
|---|---|---|
| `send_then_process` | both | send one message to `parity.messages` (Kafka) or to `parity.exchange` with routing key `parity.key` (RabbitMQ; with `exchange: default` the default exchange and routing key `parity.queue`; with `queue: anonymous` / `temporary` a server-named / exclusive auto-delete queue bound with `parity.key` replaces `parity.queue`, and with `exchange: default` too the routing key is that queue's name, the RPC-reply pattern; *added 2026-12-14, MX14*), optionally with key `message_key` (Kafka), or with a null value (`tombstone`, Kafka; *added 2026-12-14, MX14*); then process it. `preset_traceparent`: the application's headers already hold the decoy `traceparent`. `duplicate_traceparent` (Kafka): the record is sent by the raw client, not the helper, with `traceparent` twice, the decoy first and `parity-parent` last |
| `send_fire_and_forget` | Kafka | the client's fire-and-forget send (Go `Produce` with a promise, Python `produce` then `flush()`, Node.js `send()` not awaited, then wait for the span to end, .NET `Produce(…, handler)`), to `parity.small` with 2 KiB of random bytes and no compression when `oversize`, else to `parity.messages`; with `no_ack` the producer uses `acks=0` (Go `kgo.RequiredAcks(kgo.NoAck())` with idempotent writes off, Python `acks: 0` and `enable.idempotence: false`, Node.js `send({ acks: 0 })`; *added 2026-12-14, MX14*); no process step |
| `outbox_relay` | both | read the stored map of `stored_context` (`valid`: the fixed stored context and baggage; `missing_traceparent`: the baggage only; `malformed_traceparent`: `traceparent: 00-parity-not-a-traceparent-01`), enter the outbox scope with it inside `parity-parent`, send one message, then process it |
| `handler_failure` | both | as `send_then_process`, but the handler fails: it raises the language's error whose D15 override type is `error_type` with the message `parity handler failure` (`handler_error: exception`, the default), or is cancelled by the caller (`cancelled`: Go `context.Canceled`, Python `asyncio.CancelledError`, Node.js an `AbortError`, .NET `OperationCanceledException` on the caller's cancelled token); with `settlement` (RabbitMQ) it first nacks or rejects the delivery (`requeue`, default `false`) |
| `broker_failure` | both | Kafka: send 2 KiB of random bytes, no compression, to `parity.small`, and await the result (code 10 `MESSAGE_TOO_LARGE`). RabbitMQ: on a channel with publisher confirms (Python a blocking channel, MQ-D24), publish to the default exchange with routing key `parity.reject` (a confirm nack). No process step |
| `nack` | RabbitMQ | as `send_then_process`, but the handler nacks or rejects (`settlement`, default `nack`; `requeue`, default `false`) and returns normally |
| `closed_channel` | RabbitMQ | *Added 2026-12-14 (MX14).* Open a second channel with the package's channel API, close it, then publish to `parity.exchange` with routing key `parity.key` on it through the package (the failure is expected: Go amqp091 `ErrClosed`, .NET `AlreadyClosedException`, Python pika `ChannelWrongStateError` / aio-pika a closed-channel error, Node.js amqplib `IllegalOperationError`); no process step |
| `returned_message` | RabbitMQ | *Added 2026-12-16 (MX22).* On a channel with publisher confirms (Go `PublishWithDeferredConfirm` and wait for the confirm; Python a blocking channel in confirm mode, pika `UnroutableError` expected, or aio-pika on a channel opened with `on_return_raises=True`, aiormq `PublishError` expected; Node.js a confirm channel, wait for the callback; .NET a channel with publisher confirmation tracking, `PublishReturnException` expected), publish **mandatory** to `parity.unbound` with routing key `parity.key`; the broker returns the message (312) and then acks it. No process step |
| `queue_depth` | RabbitMQ | publish three messages to `parity.dlq`, register the package's queue-depth gauge (MQ14) on `parity.dlq` (and on the missing queue `parity.missing` with `missing_queue`), collect the metrics once; no span is expected |

Options and where they apply (a key outside its scenarios or kind is a fixture error):
`parent` (`app` \| `none`, default `app`), `process_parent` (`none` \| `consumer`, default
`none`), `link_only`, `extra_links` (integer ≥ 0: valid links on the send-links scope and on
the process wrapper, MQ9), `template` (the application's destination template),
`preset_traceparent`, `sentinels` (both kinds); `error_type`, `handler_error`
(`handler_failure` only); `stored_context` (`outbox_relay` only); Kafka only:
`duplicate_traceparent` (`send_then_process` only), `message_key`, `key_option`, `oversize`
(`send_fire_and_forget` only), `no_ack` (`send_fire_and_forget` only), `tombstone`
(`send_then_process` only; both booleans *added 2026-12-14, MX14*); RabbitMQ only: `queue` (`named` \| `anonymous` \|
`temporary`), `exchange` (`named` \| `default`), `settlement` (`nack` \| `reject`; `nack`
and `handler_failure` only), `requeue` (needs `settlement`), `missing_queue` (`queue_depth`
only). The string options are non-empty.

Snapshot fields:

| Field | Value |
|---|---|
| `span_names` | names of the recorded spans of the package's scope (`StaffOps.OtelHelper.Kafka` / `StaffOps.OtelHelper.RabbitMQ`), in start order; `parity-parent` and `parity-consumer` are not listed |
| `spans` | an object keyed by the index of a span in `span_names`, each with `name`, `kind`, `scope`, `schema_url` (the scope's schema URL), `status` (`UNSET`, `ERROR`, `OK`), `status_description`, `server_address` (`configured` when `server.address` and `server.port` are the host and port of the gate's address, `other`, `absent` without `server.address`), `attributes` (each value with its JSON type), `event_names`, `links` (references, in the order: creation context, ambient span, extra links), `parent` (reference) |
| `records` / `record_count` | the failure records of the package's spans (the D15 channel, MQ-D11; selected by `messaging.system.name`, since the logger scopes differ per language), keyed by index in emit order: `severity`, `body`, `attributes`, `context` (reference of the record's span id; `none` without a valid context), and their number |
| `metrics` | per instrument name (the four of MQ10, and `otelhelper.rabbitmq.queue.messages` for `amqp_message`): `scope`, `schema_url`, `unit`, `count` (histogram: observations; counter: the sum; gauge: data points), `series` keyed by index in the order of their attribute sets sorted by key and value: `attributes`, `count`, `value` (gauges: the last value), `server_address` (as for spans), `exemplar` (reference of the first exemplar's span id; `none` without one). An instrument that recorded nothing is absent |
| `message_headers` | the header names of the message as the process step received it, before extraction, sorted, a repeated header listed once per occurrence |
| `handler_baggage` | the baggage value `parity` the handler saw; absent without one |
| `dump` | one text: the JSON of every span (name, attributes, status description, events), record (body, attributes) and metric attribute set of the snapshot, plus `diagnostics` and `console`; asserted with `not_contains` (MQ18) |

References: `span:<i>` (the span at index `i` of `span_names`), `app` (`parity-parent`),
`consumer` (`parity-consumer`), `stored` (the stored context), `extra:<i>` (extra link
*i*; `links` only), `root` (no parent; `parent` only), `other` (a valid id that is none of
them), `none` (`context` and `exemplar` only).

The four validators reject, as fixture errors: a missing or unknown `scenario` (per kind); an
option of the other kind, of the wrong type, outside its set, or outside its scenarios;
`requeue` without `settlement`; a non-integer or negative `extra_links` or `record_count`
(integer literals as written); a `span_names` that is not a list of strings; `spans`,
`records` or `series` that are not non-empty objects keyed by decimal indexes; an unknown
field of a span, record, metric or series; an unknown instrument name; a `status`, `kind` or
`server_address` outside its set; a reference outside its set; an empty or matcher
`attributes` object; a plain object on a leaf field; a `message_headers` that is not a
sorted list of strings; a `dump` that is not a matcher object.

*Added 2026-12-14 (MX14).* New scenario `closed_channel` (RabbitMQ) and options `no_ack`, `tombstone` (Kafka): the
four validators accept them (Go `go/internal/paritytest`, .NET `ParityHarness`, Python `tests/test_parity.py`,
Node.js `test/parity/harness.cjs`). New cases:
`amqp.anonymous_queue_default_exchange`, `amqp.publish_on_closed_channel`, `amqp.default_exchange_queue_template`,
`kafka.acks0_no_offset`, `kafka.tombstone`, `kafka.destination_template`, `kafka.exemplars` (Node.js
`skip:no-upstream-node-exemplars`, the recorded difference of MQ-D14; `kafka.acks0_no_offset` is
`skip:kafkajs-acks0-no-partition` for Node.js by owner ruling of 2026-12-14: kafkajs returns no record metadata under `acks: 0`, so the partition is unknown, design MQ-D11 note). Owner ruling 2026-12-14: a publish to the
default exchange names its span and points after the routing key (the queue), except `amq.gen-`,
`amq.rabbitmq.reply-to` and an empty key, which keep `amq.default`; `amqp.destination_template_default` and
`amqp.confirm_nack_broker_nack` were corrected the same day. `kafka.metrics_unsampled` and `amqp.metrics_unsampled`
also assert that `messaging.operation.type` is only on `messaging.client.operation.duration`, and
`amqp.metrics_unsampled` that every series has the configured `server_address`. Histogram bucket bounds have no
snapshot field and are checked by the packages' unit tests.

Diagnostics lines asserted by the cases: the outbox line names its reason (`missing
traceparent` / `malformed traceparent`, MQ-D9 item 4) and never the map's values; the gauge's
line names the queue (MQ-D13). These are the shared texts the package tasks implement.

*Until MX7–MX12 (2026-12-12; Python since MX7 / MX8, Node.js since MX9 / MX10):* Go runs both kinds through the ext runners of MX5 / MX6
(`paritytest.RunBrokerCases`; the core runner validates and skips them). Each other driver
answers the kind with a setup `error` naming its task, so every case is a behavior mismatch
and its strict status holds:

| Kind | Go | Python | Node.js | .NET |
|---|---|---|---|---|
| `kafka_message` | `pass` (MX5, 2026-12-12: `go/ext/otelkafka/parity_test.go`) | `pass` (MX7, 2026-12-12: `kind_kafka_message` in `python/tests/parity_driver.py`) | `pass` (MX9, 2026-12-12: `kindKafkaMessage` in `nodejs/test/parity/driver.cjs`) | `pass` (MX11, 2026-12-12: `KafkaMessage.cs` in `dotnet/StaffOps.OtelHelper.ParityDriver`; CI is the first run) |
| `amqp_message` | `pass` (MX6, 2026-12-12: `go/ext/otelrabbitmq/parity_test.go`) | `pass` (MX8, 2026-12-12: `kind_amqp_message` in `python/tests/parity_driver.py`) | `pass` (MX10, 2026-12-12: `kindAmqpMessage` in `nodejs/test/parity/driver.cjs`) | `pass` (MX12, 2026-12-12: `AmqpMessage.cs` in `dotnet/StaffOps.OtelHelper.ParityDriver`; CI is the first run) |

A placeholder never answers `adapter_pending` or an adapter error, which would fail the run.
The release gates still fail a language's release while one of its statuses is an `xfail`. Each
package task replaces its placeholder with the scenario runner and readers above, flips its
statuses to `pass` (or to a recorded difference with an owner ruling: Node.js has no
exemplars, MQ-D14), and may correct an expectation of this section with a dated note.

Every skip is either a **recorded difference**, on the exact list of its runner
(Go `recordedSkips`, Python `_RECORDED_SKIPS`, Node.js `PERMANENT_SKIPS`, .NET
`PermanentSkips` plus its Prometheus family), or names the task that flips it;
each suite checks its own language in every run. A new list entry for a case that
asserts a v1.45 key needs a reference to the owner's ruling in the case's note
(SV10, ADR-018).

**Release gate:** at a release tag, **release candidates included**, a language
may have only `pass` and recorded-difference skips: any `xfail:*` and any other
skip fails, whatever the task prefix. `PARITY_RELEASE=1` enables
`TestParityNoTaskSkipsAtRelease` (Go, the `go` statuses),
`test_no_task_skips_at_release` (Python, `python` and its `python@sdk>=`
overrides) and `release gate: no nodejs case still xfail or skipped pending a task`
(Node.js, `nodejs`); each gate reads its own language, because each language has
its own release (Go and Python share the `v*` tag). *Changed 2026-12-07 (semconv
SM1):* before, Go and Python failed only on `skip:A…` and Node.js only on
`skip:B…`, so an `xfail` passed a release. *Changed 2026-12-11 (MongoDB MT10):*
`go/v*` and `go/ext/*/v*` module tags start a CI run too, and `go-test` sets the
variable there (the Go release gate, release skill). For .NET the same variable
enables `Release_gate_no_dotnet_case_still_xfail_or_skipped_pending_a_task`,
which fails while any `dotnet` status is `xfail:*`, `skip:phase-c` or
`skip:C<n>-…` (DN11; C4; CI sets it on `dotnet/v*` tags); a skip that names a
task of another spec fails the .NET suite in every run (below). *Wired 2026-11-04 (B14):*
CI sets `PARITY_RELEASE=1` on release tags — `go-test` and `python-test` on
`v*`, `go-test` on `go/v*` and `go/ext/*/v*` (MT10), `node-test` on `nodejs/v*` — and `testing/verify.sh --release` sets it
locally (the compose test services pass it through).

## Running

```bash
docker compose -f testing/docker-compose.yml run --rm go-tests
docker compose -f testing/docker-compose.yml run --rm python-tests
PY_VERSION=3.10 PY_DEPS=lower docker compose -f testing/docker-compose.yml run --rm python-tests
NODE_VERSION=26 docker compose -f testing/docker-compose.yml run --rm node-tests
docker compose -f testing/docker-compose.yml run --rm dotnet-tests

# one case
docker compose -f testing/docker-compose.yml run --rm go-tests go test -run 'TestParity/export.grpc_plaintext' -v .
docker compose -f testing/docker-compose.yml run --rm python-tests sh -c \
  "cp -r /src/python /work && cd /work && pip install -q -e '.[dev,all]' && pytest tests/test_parity.py -k export.grpc_plaintext"
docker compose -f testing/docker-compose.yml run --rm node-tests sh -ec \
  "mkdir -p /work && tar -C /src/nodejs --exclude=node_modules --exclude=dist -cf - . | tar -C /work -xf - && cd /work \
   && npm ci --ignore-scripts && npm run build && node --test --test-name-pattern='export.grpc_plaintext' 'test/parity/*.test.cjs'"
```

Without `FAKEOTLP_HOST`, cases that need the receiver skip locally. With
`PARITY_REQUIRE_FAKEOTLP` set (compose, CI) they fail instead, including the
IPv6 and `{receiver_tls}` cases when those addresses are missing.

Without `PARITY_MONGO_URI`, the `mongo_command` cases skip (.NET: "not run"); with
`PARITY_REQUIRE_MONGO` set (CI) they fail instead. The compose services do not
start MongoDB yet (added 2026-12-10, MT3: the CI step is the only replica set).

Without `PARITY_KAFKA_BOOTSTRAP` / `PARITY_RABBITMQ_URI`, the `kafka_message` /
`amqp_message` cases skip (.NET: "not run"); with `PARITY_REQUIRE_KAFKA` /
`PARITY_REQUIRE_RABBITMQ` set (CI) they fail instead. The compose services do not start
the brokers yet (added 2026-12-12, MX4: the CI service containers are the only brokers).

Each case runs in its own process (Go re-executes the test binary, Python runs
`tests/parity_driver.py`, Node runs `nodejs/test/parity/driver.cjs`, .NET runs
`StaffOps.OtelHelper.ParityDriver`): OTel and SDK state is set-once per process — e.g. the OTel globals, and
Python's SDK log module, which parses `OTEL_RESOURCE_ATTRIBUTES` when first imported. Coverage
from those processes is merged into each suite's gate (Go: `PARITY_GOCOVERDIR`
+ `go tool covdata`; Python: `PARITY_COVERAGE_DATA`, combined by pytest-cov;
Node: children inherit `NODE_V8_COVERAGE` and exit with `process.exit()`, and
the runner runs inside the core package's `npm test`, so c8 merges them; .NET:
the driver runs coverlet's instrumented assemblies from the test output folder
and always exits normally).

## Node.js runner

`nodejs/test/parity/` (design D-JS12): `runner.test.cjs` is the `node:test`
suite, `harness.cjs` the schema, placeholders, child execution and matcher (a
port of `python/tests/test_parity.py`, same rules as Go), `driver.cjs` the
per-case child. `npm run test:parity` (from `nodejs/`) runs it alone; quote
the glob (`node --test "test/parity/*.test.cjs"`): `node --test test/parity/`
fails on Node 22/24.

- **Execution.** Each case is one `node:test` test (timeout 150 s). Non-export
  cases run in a `describe` with concurrency `min(8, 2 × CPUs)`, export cases
  in a second one with concurrency 1, `mongo_command` cases in a third one with
  concurrency 1 (added 2026-12-10, MT3), the `kafka_message` and `amqp_message` cases in a
  fourth one with concurrency 1 (added 2026-12-12, MX4). A case is validated before its child is
  spawned. Children are spawned asynchronously; the parent kills a child after
  120 s, and the driver gives export cases 75 s (others 15 s) to shut down
  before it exits. `--test-name-pattern` selects cases; only selected cases
  spawn a child. A harness exception is reported as a crash of that case.
- **Shared receiver.** The runner runs inside the core package's `npm test`,
  next to the package's other test files, which `node --test` runs in
  parallel processes. Rule: no other test file may export to the receiver
  addresses (127.0.0.2, 127.0.0.3, `[::1]:24318`, or the names below). A test
  that needs the receiver goes into the parity runner, or into its own
  `node --test` invocation under the same c8 run.
- **Environment.** As Go/Python: `OTEL_*`, `SERVICE_NAME` and `ENVIRONMENT`
  removed, `OTEL_HELPER_METRICS_PORT=0`, then the case env. `PARITY_CASES`
  overrides the fixture path (compose: `/src/parity/cases.json`).
- **Receiver by DNS name.** Node 26 refuses an IP literal as TLS ServerName
  (grpc-js sets it from the target host; Node 22/24 print DEP0123), so the Node
  legs set `FAKEOTLP_HOST=fakeotlp` and `FAKEOTLP_HOST_TLS=fakeotlp-tls`,
  mapped to 127.0.0.2 / 127.0.0.3 (`extra_hosts` on `fakeotlp-node` in compose,
  `/etc/hosts` in CI) and present in the receiver certificate's SANs. Go and
  Python keep the IP literals. A runner test checks the TLS handshake by name
  on every leg. The IP-literal gRPC TLS path is a recorded Node difference
  (D-JS14).
- **Statuses.** `nodejs` only (no per-version override). A `skip:B<n>-…` must
  name a task row of `specs/nodejs-otel-helper/tasks.md`. `adapter_pending`
  (the helper API a kind needs does not exist yet) fails like an adapter error
  unless the case is skipped.
- **`helper_log`, `diagnostics`, `console`.** The driver replaces the
  helper's diagnostics sink with `setDiagnosticSink()` from
  `@staffops/otel-helper/testing`. The sink receives
  `(line, {origin, level})` (design D-JS5) and the driver still writes every
  line to stderr.
  - `helper_log`: records with origin `helper` (the helper's own
    diagnostics, any level). SDK `diag` messages the helper's DiagLogger
    forwards (origin `diag`) are excluded: redaction is asserted on this field.
  - `diagnostics`: records at `warn` or `error` level of any origin, plus Node
    process warnings (`process.on('warning')`, e.g. DEP0123 from a
    dependency) — the Node counterpart of Python's "every WARNING+ record and
    `warnings.warn`". `warning_count` counts its lines.
  - `console`: the child's stdout + stderr.
- **Adapter seams.** The resource comes from `getResource()` of `/testing`
  (the installed TracerProvider's resource; the 3.0 provider has no public
  getter; added in B3). No probe span is ever started for it. `metric_exporters`,
  interval and `log_level` come from the frozen `Resolved` that `setup()`
  returns. Span capture (`http_server`, `grpc_server`) passes an in-memory
  `SimpleSpanProcessor` through the `setup()` option `spanProcessors`
  (test/advanced, not a fixture `code` key; SDK 3.0 accepts processors only at
  construction). The `/metrics` scrape calls `metricsHandler()` with in-memory
  request/response objects (the response surface is listed in design D-JS8),
  so no instrumented server sees it. `http_server` serves an `express` app;
  its requests are raw HTTP/1.1 over `node:net` (an instrumented client would
  inject its own `traceparent`). `http`, `express` and `@grpc/grpc-js` are
  required after `setup()`. Export logs go through the `@opentelemetry/api`
  logs API.
- **`fork`.** The driver runs `cluster.fork()` twice; each worker is a fresh
  process that sets up and reports over IPC. Unlike Python's `os.fork()`, no
  state is inherited, so `instance_ids_distinct` is close to trivially true
  under `cluster`; the cases still check that each worker generates (or keeps
  from the env) its id and warns per worker.

## .NET runner

`dotnet/StaffOps.OtelHelper.Tests/ParityTests.cs` (design D-NET12; task C4,
2026-11-09): the xUnit runner, with `ParityHarness.cs` holding the schema,
placeholders, child execution and matcher (the `harness.cjs` rules), and the
console project `dotnet/StaffOps.OtelHelper.ParityDriver` as the per-case
child (`dotnet StaffOps.OtelHelper.ParityDriver.dll <case.json>`).

```bash
docker compose -f testing/docker-compose.yml run --rm dotnet-tests
# a few cases (the theory still lists them by id)
docker compose -f testing/docker-compose.yml run --rm -e PARITY_ONLY=export.grpc_plaintext,svc.code_beats_env dotnet-tests
```

- **Execution.** `ParityTests.Case` is one theory row per non-skipped case.
  The first row runs every selected case once for the class: non-export cases
  in parallel (at most `min(8, 2 × CPUs)` children), then, one at a time,
  cases that bind a fixed listener port, the `mongo_command` cases (added
  2026-12-10, MT3) and the export cases. The parent kills
  a child after 120 s; the driver gives export cases 75 s (others 15 s) to shut
  down and answers within 110 s in any case. `PARITY_ONLY` (comma-separated
  ids) narrows both the theory rows and the run; `PARITY_RESULTS=<path>` writes
  every outcome, snapshot included, as JSON (used to record statuses).
- **`propagation` is the OpenTelemetry propagator only.** The kind injects with
  `Propagators.DefaultTextMapPropagator`. .NET also writes context through the
  runtime's `DistributedContextPropagator` (`HttpClient` egress, ASP.NET Core
  ingress); that path is covered by unit tests, not by the fixture
  (`SamplerPropagatorDebugTests`, `dotnet/TESTS.md`, task C10, 2026-11-10).
- **Coverage.** The test project references the driver, so the driver runs
  from the test output folder with the assemblies coverlet instrumented; it
  always exits 0 (`Environment.Exit`, after writing the snapshot), and
  coverlet merges the child hits into the gate. The driver itself is excluded
  (`/p:Exclude="[xunit*]*%2c[StaffOps.OtelHelper.ParityDriver]*"`).
- **Stdout is the snapshot.** The driver keeps the real stdout for one JSON
  object and points `Console.Out` at stderr; `console` is the child's stderr.
  A stdout that is not one JSON value fails the case as a driver crash.
- **Statuses.** `dotnet` only. A `skip:C<n>-…` must name a task row of
  `specs/dotnet-otel-helper/tasks.md` that is not ✅; any other skip must be a
  D-NET15 difference (`skip:no-prefork-model`, `skip:no-detector-variable`,
  `skip:no-upstream-rpc-metrics`, `skip:no-upstream-dotnet-prom-*`,
  `skip:no-upstream-dotnet-attribute-limit`,
  `skip:no-upstream-dotnet-grpc-tls-files`,
  `skip:no-upstream-dotnet-http-body-size`, exact; the `prom-*` family by
  pattern, e.g. `skip:no-upstream-dotnet-prom-mounted-handler`), or one of the
  `scope_filter` accepted differences (`skip:dotnet-case-insensitive`,
  `skip:python-only-variable`; added 2026-12-10, scope-filter SFT3), or one of the
  `mongo_command` accepted differences (`skip:dotnet-mongo-native-span-scope`,
  `skip:dotnet-mongo-no-getmore-link`, `skip:dotnet-mongo-no-insert-batch-size`,
  `skip:dotnet-mongo-no-sensitive-code`; added 2026-12-10, MongoDB MT3;
  `skip:dotnet-mongo-no-failed-bulk-size` dropped 2026-12-11, MT9c). `PARITY_RELEASE=1` fails while an
  `xfail:*`, `skip:phase-c` or `skip:C<n>-…` remains (DN11; CI sets it on
  `dotnet/v*` tags). Without
  `FAKEOTLP_HOST` and `PARITY_REQUIRE_FAKEOTLP`, receiver cases are reported
  as passed with a "not run" line (xUnit 2 has no runtime skip).
- **Environment.** As the other runners, plus the keys the .NET host maps into
  `IConfiguration` (which OTel .NET reads): every key matching
  `^(DOTNET_|ASPNETCORE_)?(OTEL_|SERVICE_NAME$|ENVIRONMENT$)` (any case) and
  `Logging__*` is removed before the case env is applied.
- **`helper_log`, `diagnostics`, `console`.** Since task C5 (2026-11-10) the
  driver registers the helper's diagnostics sink (design D-NET5) before
  `AddOtelHelper` — an internal type, reached through `InternalsVisibleTo`;
  applications cannot replace it — writing every record to stderr (so
  `console` sees it) and keeping it for the snapshot. `diagnostics` holds
  the WARN and ERROR records of both origins — the helper's own and the
  OpenTelemetry SDK `EventSource` events the helper forwards (origin `sdk`,
  redacted; `ForwardSdkDiagnostics`) — and `helper_log` every record of
  origin `helper`, INFO included. The C4 field `sdk_events` and the driver's own
  `EventListener` are gone: forwarded SDK events are real output now and reach
  `diagnostics`, `console` and `log` like any record. The helper does not
  forward the Prometheus listener's cancel once the host is stopping, the
  SDK's view-drop notices, nor the SDK's parse warnings for
  `OTEL_EXPORTER_OTLP_ENDPOINT`, `_PROTOCOL` and `_COMPRESSION` (it resolves
  and warns about those itself). A case whose warning only the SDK writes
  (`sampler.*`, `OTEL_SDK_DISABLED`, `OTEL_EXPORTER_PROMETHEUS_PORT` until
  C9, C10, C12) also asserts `helper_log`, so an SDK line cannot pass it
  (C5 fix round, 2026-11-10). .NET escapes more characters in a record than Node: C0, C1, DEL,
  U+2028/U+2029 and also the bidirectional format characters (U+061C,
  U+200E, U+200F, U+202A–U+202E, U+2066–U+2069). The code-error regexes
  accept the .NET option names qualified (`TelemetryOptions\.SampleRatio`,
  `TelemetryOptions\.OtelCollectorEndpoint`, …).
- **Adapter seams.** Setup is `AddOtelHelper(…)` on
  `Host.CreateApplicationBuilder()` (Kestrel `WebApplication` for
  `http_server` and `grpc_server`).
  - Logging: `builder.Logging.ClearProviders()` runs before `AddOtelHelper`,
    so only what the helper installs logs (no host console provider; C13).
  - Scope `parity`: traces through `AdditionalActivitySources`, metrics through
    `AdditionalMeters` (added by task C5; C4 used
    `ConfigureOpenTelemetryMeterProvider(b => b.AddMeter("parity"))`).
  - An in-memory span processor captures spans; `resource` is
    `TracerProvider.GetResource()`.
  - `metric_exporters`, the interval and the port come from the helper's
    internal resolved state (`ResolvedTelemetry`, through `InternalsVisibleTo`;
    since C5 `IOptions<TelemetryOptions>` holds code values only, and the SDK
    has no public getter for a reader's interval); `log_level` is the lowest
    level a `parity` logger enables (since C13, 2026-11-11: the helper's level is
    a rule on its own providers, N9, not `LoggerFilterOptions.MinLevel`); `metric_exporters` is `[]` when metrics are
    disabled or `OTEL_SDK_DISABLED` is true, which the helper reads from
    `IConfiguration` as the SDK does (the providers expose no public flag).
  - `prometheus_metrics_host` is omitted: the helper has no such setting yet
    (it binds the IPv4-only `+` prefix, whatever the environment says; task
    C12). `http_opt_in_metrics` is the resolved `HttpOptInMetrics` (since C11).
  - The helper has no mounted `/metrics` handler (D-NET11), so `scrape` comes from the
    helper's own listener: the driver sets `OTEL_HELPER_METRICS_PORT` to a free
    port only when the case sets no port (env or code) and scrapes the resolved
    port (a resolved `0` is an adapter error); `scrape_status` is `0` when
    nothing listens.
  - `grpc_server` sets
    `OTEL_DOTNET_EXPERIMENTAL_ASPNETCORE_ENABLE_GRPC_INSTRUMENTATION=true`
    (O7 (b)) and serves raw-byte methods (no protoc). Requests to the test
    servers go over plain sockets: the helper instruments `HttpClient`. The
    gRPC client is the instrumented `Grpc.Net.Client` in the same process, so
    a health call's dropped client span sends an unsampled parent: the
    `grpc.health_*_no_span` cases pass through the client filter and the
    ParentBased default together; the server filter alone is covered by
    `HttpGrpcInstrumentationTests` (an uninstrumented client).
    *Superseded 2026-11-10 (C11 fix round 1):* `grpc.health.v1.Health/*` calls now
    come from an **uninstrumented** client (`SuppressInstrumentationScope` and a
    `SocketsHttpHandler` with no `ActivityHeadersPropagator`: no client span, no
    `traceparent`), as a kubelet or `grpc_health_probe` call does, so the
    `grpc.health_*_no_span` cases need the server filter (checked: with the 0.2.x
    server filter both fail). Other methods keep the instrumented client, whose
    CLIENT span the snapshot reports. The HTTP counterpart already exists: the
    `http_server` requests go over a plain socket without `traceparent` unless the
    case sets one.
    *Note 2026-11-10 (C11 fix round 2, measured):* with the server-side gRPC health
    drop neutralized in a scratch copy, Python fails both `grpc.health_*_no_span`
    cases (strong: its filtered client injects nothing), Node.js passed them on the
    unsampled parent alone (weak). The Node.js driver now makes `grpc.health.v1.Health/*`
    calls under `suppressTracing` (`@opentelemetry/core`): no client span, no
    `traceparent`; re-measured, both cases then fail without the server drop. Go needs
    no change (its filtered otelgrpc client injects nothing).
    *Note 2026-11-10 (C11 fix round 1, coordinator decision):* the .NET driver
    enables `OTEL_DOTNET_EXPERIMENTAL_ASPNETCORE_ENABLE_GRPC_INSTRUMENTATION`, so
    `grpc.server_span_name_semconv` and `grpc.server_not_found_status_unset` describe
    a correctly configured app (O7 (b): the app sets the key; the examples do). A
    default app without the key emits HTTP-shaped server spans (`POST /pkg.Svc/Method`,
    status from HTTP 200) — documented in `dotnet/README.md` and covered by the unit
    tests `Without_The_Key_Grpc_Server_Spans_Are_Http_Shaped` and
    `Mapped_Grpc_Endpoints_Without_The_Key_Warn_Once`.
- **`code` keys.** Mapped to `TelemetryOptions` members (`CodeMapper`); since
  task C5 every fixture key has one (`traces_endpoint` → `TracesEndpoint`,
  `insecure`, `compression`, `sample_ratio`, `health_paths`,
  `export_interval_ms` as `long`, `environment` as the string), so no case is
  `skip:C5-no-api` any more; a key without a member is an adapter error.
  `http_opt_in_metrics` maps to `HttpOptInMetrics` (since C11).
  .NET errors name the option in its C# spelling (`TelemetryOptions.SampleRatio`),
  which some fixture regexes (`sample_ratio|sampleRatio`, `otel_endpoint|otelEndpoint`,
  the substring `insecure`) do not match yet: those cases stay `xfail:C<n>`.
- **`fork`.** Never spawned (`skip:no-prefork-model`).
- **Signals and exporters (task C9, 2026-11-10).** `metric_exporters` is
  `ResolvedMetricExporters()` and `metric_export_interval_ms` the resolved
  interval the helper hands the OTLP and console readers. `console` in an
  `export` case is the SDK console exporter's output: the driver points
  `Console.Out` at stderr, so it reaches `console` with the helper's
  diagnostics. `config.disabled_signals_standard_var_wins` is `xfail:C16`, not
  `xfail:C9`: the precedence passes (traces are received), the warning it
  asserts is the `OTEL_HELPER_DISABLED_SIGNALS` deprecation, which task C16
  owns. *Fix round 1 (2026-11-10):* the case is split — it now asserts only the
  precedence (.NET `pass`), and
  `deprecation.disabled_signals_standard_var_set_still_warns` asserts the
  deprecation (.NET `xfail:C16`).

### Rules the fixture cannot express (A30, 2026-11-08)

Redis span names and `db.operation.name`; AWS span names, kinds, RPC modes and
attribute values (`messaging.system`, its v1.45 name `messaging.system.name`,
`db.system.name`, `server.*`); URL query
redaction of client spans and the exact text on server spans (the bound of A69 is in
`http.server_url_query_bounded`, the path bound of A71 in `http.server_url_path_bounded`); a handler that
panics or throws (A68), and so the duration point of a panicked Go request (A71); the length of failure
record texts (A71: there is no failure-record kind). The fixture has no Redis, AWS or HTTP-client kind, so these stay
unit- and opt-in-package tests per language (a future `aws_call` / `redis_call`
kind backed by fakes would close it).

### Text matchers apply to strings only

In the four runners `prefix`, `regex` and `not_contains` on a present
non-string value are a mismatch (a number, list or object is never
stringified — Go's `fmt.Sprint`, Python's `str()` and JSON would disagree).
Go and Python follow the rule since 2026-12-07 (semconv SM1); before, they
stringified. A boolean never equals a number either.

## Adapter boundaries

Adapters read what setup installed: the resource on a span of the installed
TracerProvider (Go) / `TracerProvider.resource` (Python), the helper's
`/metrics` handler, the global providers (public SDK API), and the wire.
Exceptions, and why:

- **Go `metric_exporters`, interval, `log_level`** come from `installedOptions()`,
  the options the last successful `Setup` resolved and acted on (an unexported
  seam; the interval is the one `Setup` gave the periodic readers). Python uses
  the options `setup_telemetry()` returns.
- **Go `logging` uses `NewLogger`**, the helper's public logger constructor:
  Go apps build their logger with it; the helper installs none.

**Diagnostics channel contract (for A3/A9):** helper configuration
diagnostics MUST go through `log`/`slog` from the helper package (Go) or the
`staffops_otel_helper*` loggers (Python) — not `otel.Handle`, `fmt.Fprint*(os.Std…)` or
`warnings.warn` — or `helper_log` won't see them. Go enforces it with
`go/diag_channel_test.go` (AST check of non-test files; `otel.Handle` only
for the runtime errors on its allow-list). Go helper diagnostics go to the
package's stderr `diagLogger`, which the Go runner hooks.

## R10 language-specific extra attributes

R10 requires the shared HTTP metric attributes (`http.request.method`,
`http.response.status_code`, `http.route` when known, `url.scheme` on the
server) to match, and allows language-specific extras listed here (added
2026-11-02, Node B6 fix round; observability and dev reviews). The fixture
matches metric names and counts, never the full label set, so these do not
fail a case.

| Language | Metric | Extra or missing attributes |
|---|---|---|
| Go (`otelhttp` v0.73) | `http.server.request.duration`, `http.client.request.duration` | Extra `network.protocol.name`; no `server.address` / `server.port` on the server metric and no `url.scheme` on the client metric since v0.73 |
| Node.js (`instrumentation-undici` 0.34) | `http.client.request.duration` (fetch / undici) | Extra `url.scheme` (the `node:http` client metric has none) |
| Node.js | `http.client.request.duration` | `instrumentation-http` and `instrumentation-undici` both register the instrument, under different scopes and with different descriptions; the `/metrics` exposition has one family, so a single `# HELP` text is shown for both (dev review L3) |

## Not expressible yet (by design, tracked elsewhere)

- **HTTP `OTEL_EXPORTER_OTLP[_<SIGNAL>]_TIMEOUT`** (R2): OTLP/HTTP carries no
  timeout on the wire; A3 covers it with unit tests. gRPC timeouts are
  asserted through `grpc-timeout` (`export.timeout_env_grpc`,
  `export.per_signal_timeout_grpc`).
- **Database semconv keys** (R10, `db.system.name` + `db.system`): no fixture
  kind drives a SQL driver. Covered per language: Python
  `tests/test_a10_db_semconv.py` (contrib stability mode always; real
  SQLAlchemy + sqlite spans when SQLAlchemy is installed), Go `ext/otelsql`
  tests. Adding a `sql` kind would need a driver step in both runners.
- **SQL query summaries and span names** (contract task A57, design D16
  amendment of 2026-12-01): pure functions, so no `cases.json` kind. Their
  shared vectors are [`sql-query-summary.json`](sql-query-summary.json) in this
  directory (`summaries`: query or `repeat` pairs, `system`, expected
  `db.query.summary` or `null`; `names`: attributes → span name), read by Go
  `ext/otelsql/summary_test.go`, Python `tests/test_a57_sql_span_names.py`,
  Node.js `packages/otel-helper-sql/test/summary.test.cjs` and .NET
  `DbQuerySummaryTests` (through `PARITY_CASES`' directory when set). The
  four implementations are also compared on a seeded random corpus by
  [`tools/sql_summary_fuzz/`](../tools/sql_summary_fuzz/README.md). Same rule
  as here: never delete a vector to make a suite green.

- **Exemplars on the wire** (`OTEL_METRICS_EXEMPLAR_FILTER`, ADR-013, task C9,
  2026-11-10): no fixture kind reads exemplars themselves. The .NET helper
  parses the variable and always sets the filter (default `trace_based`; the
  .NET SDK default is `AlwaysOff`), covered by the unit test
  `ExemplarFilter_DefaultsToTraceBased_AndHonorsEnv`. *Fix round 1
  (2026-11-10):* the resolved filter itself is a `resolve` field
  (`exemplar_filter`, cases `metrics.exemplar_filter_*`); Python ignores the
  variable until task A33.

## Adding or flipping a case

1. Add the case (ids are `<area>.<behavior>`), with `requirement` pointing at
   the spec statement.
2. Run both suites; set each language's status to what the code **does today**
   (`pass`, or `xfail:<task that will fix it>` per `specs/config-contract-v0.3/tasks.md`).
3. A task that changes behavior flips its cases to `pass` in the same PR.

## Notes from building the fixture

- `grpc.health_*_counted_in_metrics` are `skip:no-upstream-rpc-metrics` in
  Python: the contrib gRPC instrumentation emits no RPC metrics (R7, amended).
- Go `grpc.health_{check,watch}_no_span` pass since A7-go. In 0.2.0 the
  unary-server filter read `InterceptorInfo.Method`, which otelgrpc v0.56 left
  empty, so health checks were traced. Since A2 the helper uses otelgrpc (v0.73 now)
  stats handlers **without** `WithFilter` (it would drop metrics too — design
  D5), and the A7 health sampler drops the spans while the RPC stays counted.
