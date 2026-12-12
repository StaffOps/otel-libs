# OTel Helper — Go

OpenTelemetry helper for Go services. One `Setup` call configures traces,
metrics and logs: OTLP export to a Collector, W3C propagation, a ParentBased
sampler with health-check exclusion, Go runtime metrics, and a `log/slog`
handler correlated with traces.

- **[HOW-TO.md](HOW-TO.md)** — developer guide: HTTP, gRPC, workers, custom
  signals, configuration rules, lifecycle, troubleshooting
- **[TESTS.md](TESTS.md)** — running the unit, parity, ext and e2e tests
- **[example/](example/README.md)** — sample apps, including a custom-signals
  example verified against a real Collector
- **[Migration 0.2 → 0.3](#migration-from-020)** and the full
  [CHANGELOG](../CHANGELOG.md)

This page describes the **0.3.0** contract (unreleased, branch
`feat/v0.3-config-contract`), specified in
[`specs/config-contract-v0.3/`](https://github.com/StaffOps/otel-libs/blob/main/specs/config-contract-v0.3/design.md).

## Quick start

```go
func main() {
    // SIGTERM is what `docker stop` and Kubernetes send.
    ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
    defer stop()

    shutdown, err := otelhelper.Setup(ctx)
    if err != nil {
        log.Fatalf("otel setup: %v", err)
    }
    defer func() {
        // ctx is cancelled by the time this runs: flush under a fresh deadline.
        flushCtx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
        defer cancel()
        _ = shutdown(flushCtx)
    }()

    // ... run the service until ctx is done ...
}
```

Configure it with standard OTel variables (usually injected by the platform):

```bash
OTEL_SERVICE_NAME=orders-api
OTEL_RESOURCE_ATTRIBUTES=deployment.environment.name=PRD
OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector:4317
```

## Installation

```bash
go get github.com/staffops/otel-libs/go
```

Requires Go **1.26** or newer (`go.mod`: `go 1.26`); CI runs 1.26.x and 1.27.x.
Older toolchains fail with `go: go.mod requires go >= 1.26.0`.

Your build inherits at least these versions (Go picks the highest one required):
`go.opentelemetry.io/otel` v1.48.0, contrib `otelhttp` / `otelgrpc` / `runtime`
v0.73.0, `google.golang.org/grpc` v1.85.0, `github.com/prometheus/client_golang`
v1.25.0; with `ext/otelaws` also `github.com/aws/aws-sdk-go-v2` v1.49.0. If your
code imports `go.opentelemetry.io/otel/log/global`, run `go mod tidy` (it is now
a deprecated module of its own) or use `otel.SetLoggerProvider` /
`otel.GetLoggerProvider`.

> **Security: inbound query values in spans.** Since otelhttp v0.73.0 server
> spans record `url.query`, with only five parameter names redacted
> (`X-Amz-Signature`, `X-Amz-Credential`, `X-Amz-Security-Token`, `sig`,
> `X-Goog-Signature`). Any other value (`access_token`, `token`, `code`) is
> exported by:
>
> - a handler you build with `otelhttp.NewHandler` yourself;
> - `NewHTTPHandler` of **every helper version before this one** (0.2.x and the
>   0.3.0 release candidates up to rc.3) when anything in your build raises
>   otelhttp to v0.73.0 or newer. `go list -m
>   github.com/staffops/otel-libs/go
>   go.opentelemetry.io/contrib/instrumentation/net/http/otelhttp` shows both
>   versions: upgrade the helper together with otelhttp.
>
> Use [`NewHTTPHandler`](#newhttphandlerhandler-httphandler-operation-string-httphandler),
> or remove `url.query` in the Collector.

---

## Environment variables

Precedence, for every setting: **code (`With*` option) > standard `OTEL_*`
variable > deprecated / `OTEL_HELPER_*` variable > default**. A value that
cannot be parsed from the environment logs a warning (stderr) and falls back to
the next level; the same invalid value passed in code makes `Setup` return an
error naming the option. The resolution rules (endpoint, TLS, timeout,
compression, headers) are in [HOW-TO §9](HOW-TO.md#9-configuration-reference).

### Identity

| Variable | Default | Description |
|----------|---------|-------------|
| `OTEL_SERVICE_NAME` | _(unset)_ | `service.name`. Order: code > `OTEL_SERVICE_NAME` > `service.name` in `OTEL_RESOURCE_ATTRIBUTES` > `SERVICE_NAME` > SDK `unknown_service:<exe>` + warning. Whitespace-only = unset |
| `OTEL_RESOURCE_ATTRIBUTES` | _(unset)_ | Resource attributes, incl. `deployment.environment.name` and `service.instance.id`. A key set in code (`WithResourceAttributes`) wins; a helper default never overwrites a key set here. Parsed by the helper: values percent-decoded then trimmed; an item without `=`, with an empty key or a bad `%` escape is warned by position (never by value); a blank identity value (`service.name=`) counts as unset; `telemetry.sdk.*` are ignored (the SDK sets them). Limitation: the Go SDK providers re-read the variable, so a blank `deployment.environment.name=` comes back as `""` and a key with surrounding Unicode whitespace appears twice (the helper keeps the SDK from echoing malformed items) |
| `SERVICE_NAME` | _(unset)_ | **Deprecated** alias of `OTEL_SERVICE_NAME` (lowest priority); warns once per process when set |
| `ENVIRONMENT` | _(unset)_ | **Deprecated** alias of `deployment.environment.name` (`OTEL_RESOURCE_ATTRIBUTES` wins); warns once when set. Unset everywhere → attribute absent + one warning. Values other than `LOCAL`/`DEV`/`HML`/`PRD` are emitted verbatim |

The SDK resource also carries `service.instance.id`: a per-process UUID unless
code or `OTEL_RESOURCE_ATTRIBUTES` sets one
([design D4](https://github.com/StaffOps/otel-libs/blob/main/specs/config-contract-v0.3/design.md#d4--serviceinstanceid)).
Everything else (`k8s.*`, `service.version`, cloud attributes) is added by the
Collector (`k8sattributes`, `resourcedetection`).

### OTLP export

`<SIGNAL>` is `TRACES`, `METRICS` or `LOGS`. Every per-signal variable falls
back to the generic one, then to the default.

| Variable | Default | Description |
|----------|---------|-------------|
| `OTEL_EXPORTER_OTLP_ENDPOINT` | _(unset)_ | Generic Collector endpoint, `http(s)://host:port[/prefix]` (or deprecated-for-HTTP schemeless `host:port`). `/v1/<signal>` is appended for http/protobuf. **Unset = that signal is not exported** (see [No OTLP endpoint](#when-no-otlp-endpoint-is-configured)). gRPC: a path (other than `/`) is ignored and warned once, naming the variable only — `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=http://c:4317/v1/traces` sends to `c:4317` (A29). |
| `OTEL_EXPORTER_OTLP_<SIGNAL>_ENDPOINT` | _(unset)_ | Per-signal endpoint, used verbatim; configures OTLP for that signal alone |
| `OTEL_EXPORTER_OTLP[_<SIGNAL>]_PROTOCOL` | `grpc` | `grpc` or `http/protobuf`. Unset: port `4318` on that signal's endpoint infers `http/protobuf`. `http/json` is warned and ignored |
| `OTEL_EXPORTER_OTLP[_<SIGNAL>]_INSECURE` | _(unset)_ | `true` = plaintext for **schemeless** endpoints only; with `http://`/`https://` the scheme decides and a contradicting value is warned and ignored |
| `OTEL_EXPORTER_OTLP[_<SIGNAL>]_CERTIFICATE` | _(unset)_ | CA bundle for TLS (read by the SDK) |
| `OTEL_EXPORTER_OTLP[_<SIGNAL>]_CLIENT_CERTIFICATE` / `_CLIENT_KEY` | _(unset)_ | mTLS client certificate and key (read by the SDK); ignored with a warning on a plaintext endpoint |
| `OTEL_EXPORTER_OTLP[_<SIGNAL>]_HEADERS` | _(unset)_ | `key=value,key2=value2`; values percent-decoded. Use it for auth (`Authorization=Basic%20<base64>`). Values of 4 characters or more, and each space-separated part of 4 or more (the token of `Bearer <token>`), are masked as `<redacted>` in SDK error text; the helper's OTel error handler also drops OTLP/HTTP response bodies (A29, [HOW-TO](HOW-TO.md#sdk-errors-response-bodies-and-header-values)). The Go SDK's own internal logger can still print a malformed item when the exporter is built (README [known gaps](https://github.com/StaffOps/otel-libs/blob/main/README.md#known-emitted-telemetry-gaps)). |
| `OTEL_EXPORTER_OTLP[_<SIGNAL>]_TIMEOUT` | SDK `10000` | Export timeout in **milliseconds**, clamped to [1 ms, 24 h] |
| `OTEL_EXPORTER_OTLP[_<SIGNAL>]_COMPRESSION` | `gzip` | `gzip` or `none` (case-insensitive) |

> **Redirects are refused** (0.3, task A31). The OTLP/HTTP exporters never follow a `3xx`: that export fails (it is not retried) and the helper writes one ERROR per signal and status code on its stderr logger (`msg="otelhelper: the OTLP endpoint for traces answered HTTP 307 (a redirect); redirects are not followed, …" signal=traces status=307`), never the `Location` value; the `3xx` response reaches the exporter with an empty body (redirectors often repeat the `Location` there), so its export error carries no body either. 0.2.x followed redirects: a 307/308 replayed the POST, its body and the custom OTLP headers to the `Location` host (net/http drops its credential headers — `Authorization`, `Www-Authenticate`, `Cookie`, `Cookie2` — only on a redirect to a different domain that is not a subdomain; other headers, API keys included, were always forwarded); a 301/302/303 turned it into a GET without a body. On OTLP/gRPC an HTTP/2 `3xx` is a failed export too (grpc-go never follows it) and writes the same line, once per signal and status (task A51). Configure the final endpoint URL.

### Signals, exporters and propagation

| Variable | Default | Description |
|----------|---------|-------------|
| `OTEL_TRACES_EXPORTER` / `OTEL_LOGS_EXPORTER` | `otlp` | Comma list of `otlp`, `console` (compact JSON on stdout), `none`. `logging` = deprecated `console` (warned; in code it is an unknown exporter); `none` in a list wins (warned). Set to a valid entry, it wins over `OTEL_HELPER_DISABLED_SIGNALS` for its signal |
| `OTEL_METRICS_EXPORTER` | _(inferred)_ | `otlp`, `prometheus`, `console`, `none` or a list (`otlp,prometheus`). Unset: `otlp` when a metrics endpoint is configured, else `prometheus`. `otlp` without an endpoint is warned and dropped |
| `OTEL_METRIC_EXPORT_INTERVAL` | `30000` | Periodic export interval in ms (helper default; the SDK's is 60000): ASCII digits with an optional `+` (any number of digits; leading zeros ignored), > 0, else warned and 30 000; above 2 147 483 647 clamped with a warning |
| `OTEL_METRICS_EXEMPLAR_FILTER` | `trace_based` | Parsed by the helper at every `Setup`, metrics on or off (A48): `always_on`, `always_off`, `trace_based`, ASCII-trimmed and case-insensitive; any other value (a value padded with a non-ASCII space such as NBSP included) warns once per `Setup`, naming the variable and the value cut to 64 characters, and uses `trace_based`. The helper always passes the filter to the SDK, whose own parse would trim Unicode whitespace and never warn |
| `OTEL_TRACES_SAMPLER` / `OTEL_TRACES_SAMPLER_ARG` | `parentbased_always_on` | The six spec samplers (case-insensitive); unknown or unsupported names warn and use the default. `_ARG` is a plain decimal in [0, 1] |
| `OTEL_PROPAGATORS` | `tracecontext,baggage` | `tracecontext`, `baggage`, `none`. `b3`, `b3multi`, `jaeger`, `xray`, `ottrace` are warned and skipped |
| `OTEL_SDK_DISABLED` | `false` | `true` installs no-op providers (no exporters, no `/metrics` listener) and logs one INFO line; propagation still works |
| `OTEL_CONFIG_FILE` / `OTEL_EXPERIMENTAL_CONFIG_FILE` | _(unset)_ | Declarative configuration is **not supported**: ignored with one warning per process naming the variable (never the path) |
| `OTEL_SEMCONV_STABILITY_OPT_IN` | _(unset)_ | `database` / `database/dup` (`ext/otelsql`, `ext/otelredis`, `ext/otelaws`, `ext/otelmongo`); `messaging` / `messaging/dup` and `rpc` / `rpc/dup` (`ext/otelaws`: SQS/SNS system key and AWS RPC keys, older keys kept by default). No token changes gRPC spans or metrics since otelgrpc v0.73: `rpc/old` gives one warning per process, `rpc/dup` one INFO line |
| `OTEL_GO_X_HTTP_METRICS_OPTIN` | _(unset)_ | otelhttp's own experimental list of opt-in metric names, read when a handler or a transport is built. The names you list are kept whatever `OTEL_HELPER_HTTP_OPT_IN_METRICS` says; `WithHTTPOptInMetrics` wins over both. When the opt-in metrics are on, the helper adds its names to this variable in the process environment, between the entries `otelhelper-added` and `otelhelper-end` (otelhttp ignores both). A child process inherits them: a helper there does not take them for the user's; a child that uses otelhttp without the helper records those metrics unless you remove the variable from its environment |
| `OTEL_METRIC_EXPORT_MAX_BATCH_SIZE` | _(unset)_ | Read by the SDK's periodic reader (otel v1.48): the most data points per metric export |

### Helper variables

| Variable | Default | Description |
|----------|---------|-------------|
| `OTEL_HELPER_DEBUG_LEVEL` | `false` | `true`: DEBUG log level **and** `debug=true` on entry spans ([Debug mode](HOW-TO.md#6-debug-mode)) |
| `OTEL_EXPORTER_PROMETHEUS_PORT` | _(unset)_ | Standalone `/metrics` listener port; beats `OTEL_HELPER_METRICS_PORT`, code (Go: `WithPrometheusMetricsPort` / `WithoutMetricsListener`) still wins. Same grammar; `0` = no listener; invalid → warned, next level (A29) |
| `OTEL_EXPORTER_PROMETHEUS_HOST` | every interface | Listener bind address: an IPv4/IPv6 literal (brackets allowed, no zone id) or `localhost` (= `127.0.0.1`); `::` = every interface. Unset binds every interface — **not** the spec default `localhost`, so other pods can scrape. Other values (host names, `*`) are warned and every interface is used; no code option (A29) |
| `OTEL_HELPER_METRICS_PORT` | `9464` | Port of the standalone Prometheus `/metrics` listener (dual-stack, `GET`/`HEAD /metrics` only: other paths 404, other methods 405); ASCII digits with an optional `+`, in [0, 65535], anything else warns and uses 9464; `0` = no listener (mount `MetricsHandler()` yourself). Used when `OTEL_EXPORTER_PROMETHEUS_PORT` is unset or invalid. |
| `OTEL_HELPER_DISABLED_METRICS` | _(unset)_ | Comma list of patterns (`http.server.*`), each a case-sensitive glob on the instrument name (`*` any run of characters, `.` and `/` included; `?` one character; everything else literal, no `[...]` classes); items trimmed, blank items ignored; matching instruments are dropped from every exporter |
| `OTEL_HELPER_HTTP_OPT_IN_METRICS` | `false` | `true` records otelhttp's opt-in metrics: the body sizes (`http.server.request.body.size`, `http.server.response.body.size`, `http.client.request.body.size`) and `http.client.active_requests` (semconv opt-in metrics; A30). Order, per metric: `WithHTTPOptInMetrics(bool)` > the names listed in `OTEL_GO_X_HTTP_METRICS_OPTIN` > this variable > off. otelhttp has no `http.server.active_requests`. The drop applies to the contrib instrumentation scopes: an application's own instrument of those names is kept |
| `OTEL_HELPER_SAMPLE_RATIO` | _(unset)_ | **Deprecated** (warns once): ratio in [0, 1] → `ParentBased(TraceIDRatioBased(x))`, only while `OTEL_TRACES_SAMPLER` is unset. Use `OTEL_TRACES_SAMPLER=parentbased_traceidratio` + `_ARG` |
| `OTEL_HELPER_DISABLED_SIGNALS` | _(unset)_ | **Deprecated** (warns once): `traces`, `metrics`, `logs`. Use `OTEL_<SIGNAL>_EXPORTER=none`. Ignored for a signal whose `OTEL_<SIGNAL>_EXPORTER` holds a valid entry, and for metrics when `WithMetricExporters` is used; unknown entries warn once |
| `OTEL_HELPER_EXTRA_INSTRUMENTATION` | _(unset)_ | **Removed** in Go 0.3.0: no effect, warns once when set. Import an [`ext/*` module](#opt-in-extensions-ext) instead |

Deprecated variables keep working until 1.0 and warn even when the standard
variable wins, so they can be removed from manifests early.

> **`OTEL_HELPER_DEBUG_LEVEL=true` in production raises volume and cost.**
> Use it for targeted troubleshooting only.

---

## Options

Options passed to `Setup` win over every environment variable.

| Option | Effect |
|--------|--------|
| `WithServiceName(name)` | `service.name`; empty fails `Setup` |
| `WithEnvironment(env)` | `deployment.environment.name` (`LOCAL`, `DEV`, `HML`, `PRD` or any value, emitted verbatim); empty fails `Setup` |
| `WithResourceAttributes(map[string]string)` | Extra resource attributes; each key wins over `OTEL_RESOURCE_ATTRIBUTES` |
| `WithEndpoint(endpoint)` | Generic endpoint: URL (`http://c:4318/otlp`) or `host:port`; `/v1/<signal>` appended for http/protobuf |
| `WithTracesEndpoint` / `WithMetricsEndpoint` / `WithLogsEndpoint` | Per-signal endpoint URL, path used verbatim |
| `WithOtlpProtocol(p)` | `ProtocolGRPC` (`grpc`) or `ProtocolHTTP` (`http/protobuf`) for every signal; anything else fails `Setup` |
| `WithInsecure(bool)` | Plaintext/TLS for **schemeless** endpoints; contradicting a code URL's scheme fails `Setup` |
| `WithCompression(c)` | `CompressionGzip` (default) or `CompressionNone`, every signal |
| `WithExportTimeout(ms)` | Export timeout for every signal (> 0) |
| `WithMetricExporters(names...)` | `otlp`, `prometheus`, `console`, `none` (trimmed, case-insensitive, duplicates dropped); `otlp` without an endpoint, an unknown value (`logging` included) or `none` with others fails `Setup` |
| `WithExportInterval(ms)` | Metric export interval in [1, 2 147 483 647] ms |
| `WithPrometheusMetricsPort(port)` | Standalone `/metrics` port in [0, 65535] |
| `WithoutMetricsListener()` | No standalone listener; mount `MetricsHandler()` on your mux |
| `WithDisabledMetrics(patterns)` | Drop instruments matching the patterns (same glob as `OTEL_HELPER_DISABLED_METRICS`; items trimmed, blanks ignored); `nil` = use env, `[]string{}` = none (beats env) |
| `WithHTTPOptInMetrics(on)` | Record (`true`) or drop (`false`) the semconv opt-in HTTP metrics (body sizes, `http.client.active_requests`); wins over `OTEL_HELPER_HTTP_OPT_IN_METRICS` and `OTEL_GO_X_HTTP_METRICS_OPTIN` (A30). Call `Setup` before `NewHTTPHandler` / `NewHTTPTransport`: otelhttp decides at construction, and one built earlier records only what the variable already listed (warned once) |
| `WithDisabledSignals(signals)` | `traces`, `metrics`, `logs` (other names fail `Setup`); `nil` = use env, `[]string{}` = none |
| `WithSampleRatio(ratio)` | Root-span ratio in [0, 1] → `ParentBased(TraceIDRatioBased)`, any value (1.0 included) beats `OTEL_TRACES_SAMPLER`; NaN / out of range fails `Setup` |
| `WithHealthPaths(paths...)` | Replace the [health path list](#health-checks-spans-dropped-metrics-kept); `WithHealthPaths()` = none. Paths must be ASCII, start with `/`, no `?` `#` `,` |
| `WithDisabledTracers(patterns)` | Tracers whose name matches a pattern record nothing and keep the parent context ([disabled tracers](#disabled-tracers-withdisabledtracers)); `nil`, `[]string{}` or only blank items = off. No environment variable |
| `WithDebug()` | Debug mode (see `OTEL_HELPER_DEBUG_LEVEL`) |

**Removed in 0.3.0:** `WithExtraInstrumentation`, `Options.HasInstrumentation`
and the `Options.ExtraInstrumentation` field (they never changed what Go
instruments), and the `UnaryServerInterceptor` / `StreamServerInterceptor` /
`UnaryClientInterceptor` / `StreamClientInterceptor` functions (otelgrpc
dropped interceptors; use the stats handlers).

---

## API reference

### `Setup(ctx, ...Option) (Shutdown, error)`

Configures traces, metrics and logs. Every signal is built before anything is
installed: on error, what was built is released, the global providers are left
untouched and `Setup` can be retried (the returned `Shutdown` is a no-op).
While a pipeline is installed, later calls return its `Shutdown`. A `Setup`
called while a `Shutdown` is in flight waits for it, then builds a fresh
pipeline (or returns `ctx.Err()` if its own context ends first).

`Shutdown(ctx)` flushes logs, metrics and traces **concurrently** under `ctx`
(errors joined), is idempotent (later or concurrent calls return the first
result) and resets the helper, so a following `Setup` builds a new pipeline.
Tracers, meters and instrumented handlers obtained *before* that new `Setup`
stay bound to the shut-down providers — obtain them after it. The helper flushes
and stops its own span exporters first, then the `TracerProvider`: a span
processor you registered yourself that blocks gives a deadline error, but does
not cost the queued spans. The helper
installs **no signal handlers**: see [Lifecycle](HOW-TO.md#8-lifecycle-and-graceful-shutdown).

### `GetTracer(name ...string) trace.Tracer` / `GetMeter(name ...string) metric.Meter`

Tracer / Meter from the global provider; the name (instrumentation scope)
defaults to `otel-helper`.

### `StartRootSpan(ctx, tracer, name, ...SpanStartOption) (context.Context, trace.Span)`

Starts a span with no parent (a new trace) even if `ctx` carries one — one
trace per worker iteration or consumed message. The span context in `ctx` is
cleared before the span starts (A49), so with traces disabled the root
carries no context and the inbound `traceparent` is not injected downstream
(the no-op tracer would otherwise return the parent); baggage in `ctx` is kept.

### `WithSpan(ctx, tracer, name, fn, ...SpanStartOption) error` / `RecordFailure(ctx, err)`

Application spans with one failure rule in every language (R11,
[ADR-016](https://github.com/StaffOps/otel-libs/blob/main/specs/decisions/ADR-016-application-span-failure-status.md)):

```go
err := otelhelper.WithSpan(ctx, tracer, "order.process", func(ctx context.Context) error {
    return process(ctx, order) // a returned error marks the span
})

// A failure the code handles instead of returning:
otelhelper.RecordFailure(ctx, &OrderRejectedError{ID: id})
```

| `fn` outcome | Span | Log record |
|---|---|---|
| returns `nil` | status **Unset** (the helper never sets Ok) | none |
| returns an error | status **ERROR**, empty description, `error.type`; no `exception` event | one ERROR record in the span's context |
| returns a cancellation: every leaf of the error tree is `context.Canceled` or a gRPC status with `codes.Canceled` (`fmt.Errorf("q: %w", ctx.Err())` included) | **Unset** | none |
| returns `context.DeadlineExceeded` (a timeout) | ERROR | one |
| panics | ERROR, then re-panics with the same value (an `error` value follows the error rows, a cancellation included) | one |
| panics with or returns `http.ErrAbortHandler` | Unset (a panic is re-panicked) | none |
| `runtime.Goexit` | Unset | none |

The error is returned unchanged. `trace.WithNewRoot()` in the options makes a
root span (`StartRootSpan` stays a plain span starter), and the span context in
`ctx` is then cleared first, as `StartRootSpan` does (A49); a nil `tracer` is
`GetTracer()` (scope `otel-helper`, global provider). `RecordFailure` marks
`trace.SpanFromContext(ctx)` the same way, always records, and does not apply
the cancellation rule; a nil error does nothing.

- **`error.type`** (also the record's `exception.type`): the first
  non-empty `ErrorType() string` method along the `Unwrap` chain wins (the
  upstream convention; an empty one does not hide a deeper one), else `semconv.ErrorType` (semconv v1.45.0): a single-`%w`
  wrapper and an `errors.Join` of one error are stripped, a pointer type prints the package name
  (`*fs.PathError`), a value type the full import path. `errors.New`
  (`*errors.errorString`), several `%w` (`*fmt.wrapErrors`) and `errors.Join`
  of several errors (`*errors.joinError`) are shared buckets: give application errors an
  `ErrorType()` method. A panicking `ErrorType()` (typed-nil receiver) falls
  back to `%T`; a panic value that is not an `error` gets `%T`.
- **The record** goes through the helper's slog handler (OTel bridge with a
  logs exporter, stdout JSON otherwise, with `"logger":"otel-helper"` on
  stdout — the bridge scope name): severity ERROR, body = the error text
  (`<nil>` for a typed nil), `exception.type`, `exception.message`,
  `exception.stacktrace` (`debug.Stack()` where the helper marks the span,
  without the helper's own leading frames: the first frame is the caller of
  `WithSpan` or `RecordFailure`; for a panic, the stack is taken at the
  recover and starts at the runtime `panic(...)` frame, then the panic site,
  in every layer of nested `WithSpan`; `debug.Stack` keeps at most 100 frames,
  and above 12 KiB the helper cuts the middle, with
  `...N frames elided by otel-helper...`). It is emitted in
  the span's context also when the span is not sampled. With logs disabled
  the span is still marked. A stdout write error is reported once on stderr.
- **One record per span.** A failure that crosses several `WithSpan` calls
  marks every span and each one emits its own record in its own span context:
  3 nested `WithSpan` give 3 records. Use `WithSpan` only at the layers that
  should report. Details: [HOW-TO §3b](HOW-TO.md#3b-application-span-failures-withspan-and-recordfailure).

### `NewHTTPHandler(handler http.Handler, operation string) http.Handler`

otelhttp server instrumentation: a server span per request and
`http.server.request.duration` (seconds, stable semconv). Span names are
`<METHOD> <route>` from the `http.ServeMux` pattern (`GET /orders/{id}`, with
`http.route`), or `<METHOD>` without a pattern. The `operation` argument is
ignored since 0.3.0 (kept for source compatibility). Health checks are
measured; their spans are dropped by the sampler.

The server span comes from the `TracerProvider` of the span already in the
request context when it has a real one (the SDK's or your own wrapper, sampled
or not), else from the global provider. An outer middleware that only
extracted the incoming headers is fine: the server span is recorded under the
extracted parent (A67; otelhttp alone drops it).

**`url.query` shows which parameters came, never their values.**
`GET /orders?access_token=…&page=2` gives
`access_token=REDACTED&page=REDACTED`. A part between two `&` is `REDACTED` as a
whole when its name may hide a value: no `=` (`?eyJhbGci…`), nothing or only `=`
after the first `=` (a padded base64 token; `flag=` loses its name too), a name
longer than 64 characters or with a character outside `A-Za-z0-9._~%[]-` (so
`a;token=x` is hidden), or a name with a malformed escape or an encoded
separator (`token%3Dabc=1`). The query is rewritten before the span starts, so a
custom sampler or span processor never sees it either. The attribute has at most
2048 bytes: one last `REDACTED` stands for the parameters that do not fit, so a
very long query cannot make the batch too large for the Collector (the same limit
in Python, Node.js and .NET). Limits:

- a secret used as a well-formed parameter **name** that has a value is exported;
- a secret in the **path** is in `url.path`, as before. The path has at most 2048
  bytes (A71): a longer one keeps its first whole segments and ends with
  `/REDACTED`; the span name and `http.route` come from the route and do not change.

**A handler that panics** (A68) leaves the type on the span and the text in one log
record, as the failures of `WithSpan` do. The same value goes on: a recovery
middleware outside `NewHTTPHandler`, and net/http, see the panic as without the
helper.

| The handler | Server span | Log record |
|---|---|---|
| panics | ERROR, `error.type`, an `exception` event with `exception.type` only | one ERROR record in the span's trace, sampled or not |
| panics with `http.ErrAbortHandler` or a cancellation (`context.Canceled`, gRPC `Canceled`) | Unset, the type-only event | none |
| calls `runtime.Goexit` | Unset | none |

Since A71 a handler that panics with a failure also gets its
`http.server.request.duration` point, with `error.type` (as on the span) and the
route, and `http.response.status_code` only when it sent a header; an abort, a
cancellation and `runtime.Goexit` get none, as with otelhttp alone. The span of
every handler that does not return is named `{method} {route}` when a pattern
matched, like a request that returns.

**Failure texts are bounded** (A71): the body and `exception.message` of every
failure record the helper writes (`WithSpan`, `RecordFailure`, a panicking handler,
the `ext/` modules) have at most 4096 bytes, then `... (cut by otel-helper)`; the cut
is never inside a UTF-8 sequence or a percent escape. `exception.stacktrace` keeps
its 12 KiB bound, cut in the middle.

- `error.type` is the status code when the handler had already sent a 5xx, else the
  type of the value (`*errors.errorString`, or your `ErrorType()`); a value
  `RecordFailure` put on the span stays. An abort after a 5xx is ERROR too.
  net/http answers nothing to a panic: it closes the connection, so there is no 500.
- The record has the text as message and `exception.message`, `exception.type`,
  `exception.stacktrace` from the panic on, `error.type`, `http.request.method`,
  `http.route` and, when a header was sent, `http.response.status_code`. The text is
  yours: an error that quotes the request URL has the query in the **log**.
- Such a request has no point in `http.server.request.duration` and its span is named
  by the method only (otelhttp skips both). net/http writes its own line for the
  panic on `Server.ErrorLog`, without a trace id.

`http.server.request.duration` has `http.request.method`,
`http.response.status_code`, `http.route`, `url.scheme` and
`network.protocol.name` / `.version`; since otelhttp v0.73 no `server.address` or
`server.port` (the client controls `Host`).

A response with a 5xx status, or a code 600–999, gets `error.type` = the
status code (`"500"`) on the server span and on
`http.server.request.duration` (design D16, A40: otelhttp v0.73 sets it on
client spans only):

- **Span:** only when the span is recording, is an SDK span and has no
  `error.type` yet (a `RecordFailure` value is kept). 4xx and 1xx–3xx get none.
- **Metric, always, sampled or not** (an inbound `traceparent …-00`, a health
  path whose span the sampler drops): the `error.type` `RecordFailure` (or a
  `WithSpan` returning an error) gave **the server span itself** — remembered
  per request, so an unsampled span gives the same value as a sampled one —
  or one set on the recording server span directly; else an `error.type` the
  application added to the otelhttp `Labeler` (`otelhttp.LabelerFromContext`;
  the helper adds nothing then, so the point has exactly the application's
  value); else the status code. A failing child span (`WithSpan` inside the
  handler) does not count: the server span keeps the status code, sampled or
  not. A Labeler-only value makes the span say `500` and the metric say the
  application's value; use `RecordFailure` on the request context to keep
  both the same. `RecordFailure` is the supported way to set the value (the
  last call wins); a direct `SetAttributes` of `error.type` on the server
  span reaches the metric only when no `RecordFailure` value exists. The
  server span is recognized by its own (local) span context, so with no
  TracerProvider installed or with traces disabled the metric gets the status
  code, whatever the handler records (an inbound `traceparent` is the
  caller's context, not the server span).
- With `OTEL_HELPER_HTTP_OPT_IN_METRICS=true` the body-size histograms
  (`http.server.request.body.size`, `http.server.response.body.size`) carry
  the same `error.type`: otelhttp records them with the same attributes.
- **Status as otelhttp reads it:** the first `WriteHeader` (1xx other than
  101 ignored), an implicit 200 on the first `Write` or `Flush`, 200 when the
  handler writes nothing. A body sent with `io.Copy` (`ReadFrom`) sends the 200
  with its first byte, so a later `WriteHeader(500)` is ignored, as net/http
  ignores it; an empty or failing source leaves the status open. So `error.type`
  and `http.response.status_code` never disagree.
- The handler's writer keeps the server writer's optional interfaces
  (`http.Flusher`, `http.Hijacker`, `io.ReaderFrom`, `http.Pusher`;
  `httpsnoop`, a direct dependency since 0.3.0) and gains none.
- A handler that panics: the table above.

### `NewHTTPTransport(base http.RoundTripper) http.RoundTripper`

otelhttp client instrumentation (`nil` wraps `http.DefaultTransport`): client
spans named `<METHOD>` (`POST`; `HTTP` for a method outside the nine standard
ones; A58), `http.client.request.duration`, and `traceparent` injection.
Requests to a health path get no client span and no client metric.

The client span comes from the `TracerProvider` of the span in the request
context when it has a real one (the SDK's or your own wrapper, sampled or
not), else from the global provider. A context that holds only an extracted
`traceparent` (a consumer that starts no span of its own) gets a client span
under that remote parent (A67; otelhttp alone drops it).

`http.client.request.duration` always has `server.port` (80 and 443 included)
and no `url.scheme` since otelhttp v0.73; set
`OTEL_GO_X_HTTP_METRIC_ATTRIBUTES_OPTIN=url.scheme` to get it back. When you
override `req.Host`, `server.address` and `server.port` follow it, on the span
too. `url.full` keeps the query with the `RedactedQueryParams()` values
`REDACTED`, at most 2048 bytes of it: one last `REDACTED` stands for the parameters
that do not fit, and a fragment above 2048 bytes is `#REDACTED` (A69). The path
has at most 2048 bytes too, whole segments and a closing `/REDACTED` (A71). The request
itself is not changed.

### gRPC (stats handlers)

| Function | Description |
|----------|-------------|
| `GRPCServerOption()` | `grpc.ServerOption` installing the server stats handler (unary + streaming) |
| `GRPCDialOption()` | `grpc.DialOption` installing the client stats handler |
| `GRPCServerHandler()` / `GRPCClientHandler()` | The `stats.Handler`s themselves |

```go
srv := grpc.NewServer(otelhelper.GRPCServerOption())
conn, err := grpc.NewClient(addr, grpc.WithTransportCredentials(insecure.NewCredentials()),
    otelhelper.GRPCDialOption())
```

Metrics: `rpc.server.call.duration` / `rpc.client.call.duration` (seconds,
`rpc.system.name`, `rpc.method="pkg.Svc/Method"`, `rpc.status_code="NOT_FOUND"`;
the 41 bucket boundaries gRPC recommends, `0 … 100`). Spans carry the same
`rpc.status_code`, also `OK`. Server-side
`grpc.health.v1.Health/*` calls are counted, their spans dropped; client-side
health calls get neither span nor metric.

Failed RPCs get `error.type` = the canonical status code name on the span
(design D16, A46; otelgrpc v0.73 sets it on the metrics only), when the span
is recording, is an SDK span and has none:

| Span | Gets `error.type` for | Value |
|------|-----------------------|-------|
| CLIENT | every non-OK status | `CANCELLED` … `UNAUTHENTICATED` (`FAILED_PRECONDITION`, not Go's `FailedPrecondition`); `_OTHER` for a code above 16 |
| SERVER | the six codes otelgrpc marks ERROR: `UNKNOWN`, `DEADLINE_EXCEEDED`, `UNIMPLEMENTED`, `INTERNAL`, `UNAVAILABLE`, `DATA_LOSS` | the same names; any other code leaves the span Unset with no `error.type` |

grpc-go reports an error without a code (a handler returning
`errors.New(...)`) as `UNKNOWN`, so Go gives `_OTHER` only for a code above
16. For a code above 16 the span gets `_OTHER` while otelgrpc's
`rpc.client.call.duration` gets `CODE(<n>)` (its own name table). Unary,
server, client and bidi streaming calls take the same path. A filtered client
health call has no span, and no other span is written to on its behalf — not
the caller's, and not the enclosing server span when the call is made inside
a gRPC handler with the handler's context.

Failed RPC spans carry **no status description** (task A37, ADR-014
decision 4): otelgrpc writes the gRPC status message there — the peer's
text on CLIENT spans, the handler's `status.Error` text (or a plain error's
`Error()`) on SERVER spans for the six codes above — and that text can quote
request values. The handlers hand otelgrpc a copy of the end-of-RPC stats
whose error keeps its code with an empty message, so the status code,
`error.type`, `rpc.status_code` and the metrics stay; the caller
still receives the full status; your own `SetStatus` description on the RPC
span stays when the RPC ends OK or with a code otelgrpc leaves Unset (on a
failure otelgrpc's own status replaces it). `NewHTTPTransport` client spans
drop the description too: otelhttp wrote a failed round trip's
`*url.Error` text there, which quotes the whole URL, presigned query
included — defense in depth, as a custom `RoundTripper`'s error or a body
read/write error can quote it too. No log record is written (Go errors carry no exception
object): log the detail yourself, or use `RecordFailure` in the handler.

### Logging: `NewSlogHandler()`, `NewLogger(env, debug)`, `DefaultLogLevel(env, debug)`

`NewSlogHandler()` returns one `slog.Handler` that decides **per record**:

| State | Destination |
|-------|-------------|
| `Setup` installed a logs exporter (OTLP and/or `OTEL_LOGS_EXPORTER=console`) | OTel bridge (`otelslog`) → that pipeline's `LoggerProvider` |
| Before `Setup`, no logs endpoint, `OTEL_LOGS_EXPORTER=none`, after `Shutdown` | stdout, one JSON line per record |

A handler or logger created before `Setup` switches when `Setup` runs, and
back to stdout after `Shutdown`. Stdout shape (same as Python):

```json
{"time":"2026-10-28T18:41:25.734Z","level":"ERROR","msg":"order failed","order.id":"ord-3","exception":"card declined by issuer"}
```

`time` is RFC 3339 UTC with milliseconds; `level` is `DEBUG`/`INFO`/`WARN`/`ERROR`;
the first error-valued attribute of the record becomes `exception` (its
`Error()` text). A record emitted in a valid span context (a `*Context` call)
carries `trace_id` and `span_id` right after `msg` (after `logger` when the
record has one; `With` attributes stay before them), and a top-level
attribute of either name is then dropped:

```json
{"time":"2026-11-17T10:02:11.201Z","level":"WARN","msg":"retrying","trace_id":"4bf92f3577b34da6a3ce929d0e0e4736","span_id":"00f067aa0ba902b7","attempt":2}
```

Under a `WithGroup` the ids stay at the top level, before the group object.

**Trace correlation** needs the `*Context` calls: `logger.InfoContext(ctx, …)`
attaches the active span's `trace_id`/`span_id` to the exported record;
`logger.Info(…)` does not.

`NewSlogHandler` applies the level the last `Setup` resolved (INFO before it)
on both paths, stdout and the OTel bridge, as Python does;
`NewLogger(env, debug)` wraps the same handler with the level of `env`:

| `DefaultLogLevel(env, debug)` | Level |
|-------------|-------|
| `LOCAL` | Debug |
| `DEV`, `HML` | Info |
| `PRD` | Warn |
| unset / any other value | Info |
| `debug=true` | Debug |

### `MetricsHandler() http.Handler`

Prometheus exposition of the helper's dedicated registry (not the
`client_golang` global one). Status:

| State | Status |
|-------|--------|
| Before `Setup`, after a failed `Setup`, after `Shutdown` | `503` |
| Prometheus deliberately off (`OTEL_SDK_DISABLED=true`, or `OTEL_METRICS_EXPORTER` without `prometheus`) | `200`, empty body |
| Prometheus reader active | `200`, metrics |

### Disabled tracers: `WithDisabledTracers(patterns)`

For a library that traces through the global provider with no switch of its
own, such as a Kiota client (specs/scope-filter, task SFT4):

```go
shutdown, err := otelhelper.Setup(ctx, otelhelper.WithDisabledTracers([]string{
	"github.com/microsoft/kiota-http-go",
	"github.com/microsoft/kiota-abstractions-go",
}))
```

- **Matching.** A pattern matches the tracer name (the instrumentation scope
  name): `*` any run of characters (`.` and `/` included), `?` exactly one
  character, every other character literal, anchored at both ends,
  case-sensitive. The tracer's version, schema URL and attributes do not count.
  Items are trimmed, blank items ignored, duplicates collapsed.
- **What a disabled tracer does.** It records and exports nothing. Its `Start`
  returns a new non-recording span carrying the parent's span context (the
  span in `ctx`, local or remote; an empty one without a parent or with
  `trace.WithNewRoot()`). A span started under it from another tracer gets the
  original parent, `traceparent` injected under it carries the parent's span
  id, and log records and metric exemplars carry the parent's ids: nothing in
  the tree points at a span that was not exported. Calls on the span (`End`,
  attributes, status, `RecordError`) change nothing, the parent included.
- **The helper's HTTP spans.** `NewHTTPTransport` records its client span
  under a disabled Kiota span with the caller's span as parent, and the server
  span is its child. Listing otelhttp's scope
  (`go.opentelemetry.io/contrib/instrumentation/net/http/otelhttp`) disables the
  client and server spans of `NewHTTPTransport` and `NewHTTPHandler`, also under
  an SDK parent.
- **Failure records.** The ext instrumentations write no ADR-014 record for a
  disabled span. `WithSpan` and `RecordFailure` given one still write their one
  record, with the parent's trace and span ids, and mark neither the parent
  span nor the HTTP server metric's `error.type`. A handler panic under a
  disabled server span (otelhttp's scope listed) still writes its one record,
  the only trace of the panic (owner ruling, 2026-12-10); its ids are the
  inbound parent's, all zero without one.
- **Server metric with otelhttp's scope listed.** `http.server.request.duration`
  is still recorded. Its `error.type` falls back to the status code (`500`), as
  with traces off: a `RecordFailure` value set on a disabled server span is not
  kept. A handler panic with no status sent still gives the panic's type.
- **Protected names.** Tracers whose name starts with `StaffOps.OtelHelper.`
  (the ext modules' scopes) are never disabled. A pattern that can match one
  (`*`, `StaffOps.*`) is warned at `Setup` (`helper scope stays enabled`), and
  a pattern made only of `*` gets a second warning (`disables every tracer`). A
  pattern on an ext module's former upstream scope name
  (`github.com/XSAM/otelsql`, `github.com/redis/go-redis/extra/redisotel`, the
  contrib otelaws name) has no effect on that module's spans, which carry the
  helper's name; it still disables an application's own use of that library.
  Upstream scopes the core installs (otelhttp, otelgrpc) and the default
  `otel-helper` scope are not protected.
- **Diagnostics.** With at least one usable pattern and traces on, `Setup`
  writes one INFO line, `otelhelper: disabled tracers: "<pattern>", ...`, plus
  the warnings above, on every `Setup`. With traces or the SDK disabled the
  option is accepted and silent.
- **Scope.** Traces only: meters and loggers of a matching name are unaffected.

Limitations (design SF-D6.a):

- While a pattern is set, the global provider is a wrapper, so
  `otel.GetTracerProvider().(*sdktrace.TracerProvider)` fails. Use
  `otelhelper.SDKTracerProvider()`. It reads the current global and returns its
  SDK provider, unwrapped: the global itself when it is a
  `*sdktrace.TracerProvider`, else what its
  `Unwrap() *sdktrace.TracerProvider` returns. It does not consult the helper's
  state: after the helper's `Shutdown` it returns the shut-down provider with
  `true`, and if the application replaced the global with its own SDK provider,
  or with a type that has that `Unwrap`, it returns that provider with `true`.
  It returns `false` before `Setup` and with traces or the SDK disabled. The
  wrapper forwards `ForceFlush` and `Shutdown`. Without a usable pattern the
  SDK provider itself is installed.
- `NewHTTPTransport` and `NewHTTPHandler` apply the list of the last
  successful `Setup`, not the current global: if the application replaces the
  global provider without another `Setup`, these two still disable otelhttp's
  scope when it was listed. The next `Setup` replaces or clears the list.
- A library that takes its tracer from an SDK parent span's
  `TracerProvider()` gets the unwrapped SDK provider and bypasses the filter
  (the helper's own HTTP transport and handler check the filter first; Kiota
  uses the global provider).
- A tracer is bound when it is obtained, so a cached tracer keeps the binding
  of the `Setup` it was obtained under: one obtained before the first `Setup`
  is bound to that first `Setup`'s provider (the API delegates once), and one
  obtained from the global after any `Setup` keeps that `Setup`'s provider and
  list. After that `Shutdown` it exports nothing, and a later `Setup` with
  another list does not reach it. Obtain tracers after `Setup` (Kiota asks the
  global at every span start, so it follows the current one).

### Other exports

`SDKTracerProvider()` (above), `DefaultHealthPaths()`, the `DeploymentEnvironment` constants (`LOCAL`, `DEV`,
`HML`, `PRD`), `ProtocolGRPC` / `ProtocolHTTP`, `CompressionGzip` /
`CompressionNone`, and the `Env*` constants naming every variable above.

---

## What is configured automatically

| Area | Behavior |
|------|----------|
| Resource | `service.name`, `deployment.environment.name` (when resolved), `service.instance.id`, `telemetry.sdk.*`; schema URL `https://opentelemetry.io/schemas/1.45.0` |
| Propagation | W3C TraceContext + Baggage (`OTEL_PROPAGATORS`) |
| Sampler | `parentbased_always_on` by default ([ADR-002](https://github.com/StaffOps/otel-libs/blob/main/specs/decisions/ADR-002-parentbased-sampler.md)) wrapped by the health-check drop; tail sampling happens at the Collector |
| Traces | Batch span processor → OTLP |
| Metrics | Go runtime metrics (`go.memory.used`, `go.memory.limit` (only when `GOMEMLIMIT` is set), `go.memory.allocated`, `go.memory.allocations`, `go.memory.gc.goal`, `go.goroutine.count`, `go.processor.limit`, `go.config.gogc`); exemplars (SDK `trace_based`); export every 30 s |
| Logs | Batch log processor → OTLP, via the slog handler above |
| Diagnostics | Helper warnings go to a stderr `slog` text logger (never `slog.Default()`), and never print header values, client-key paths or URL userinfo/query |

`OTEL_GO_X_DEPRECATED_RUNTIME_METRICS=true` has no effect since contrib v0.73
(one warning per process): the 0.2.0 `process.runtime.go.*` / `runtime.uptime`
metrics no longer exist. `process.runtime.go.goroutines` is `go.goroutine.count`;
`mem.heap_*` are `go.memory.used` and `go.memory.allocated` (a different split);
`gc.count` is `go.memory.gc.cycles`, recorded when you list it in
`OTEL_GO_X_RUNTIME_METRICS_OPTIN`; the others have no successor.

### When no OTLP endpoint is configured

"OTLP configured" is decided **per signal**: a code endpoint, the generic env
endpoint, or that signal's env endpoint.

| Signal without an endpoint | Behavior |
|--------|----------|
| Traces | Not exported; spans are still created and context propagates |
| Metrics | Prometheus `/metrics` on `:9464` (`OTEL_HELPER_METRICS_PORT`) |
| Logs | stdout JSON (the shape above) |

So `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` alone exports traces, serves metrics on
`/metrics` and writes logs to stdout. The `/metrics` fallback is the one
exception to "everything via the Collector"
([ADR-007](https://github.com/StaffOps/otel-libs/blob/main/specs/decisions/ADR-007-keep-prometheus-in-core.md)).

### Health checks: spans dropped, metrics kept

The sampler drops the **server** span of a health check that has no local
parent (none, or a remote `traceparent`); spans the handler starts follow it
under the default ParentBased sampler. Health requests stay in
`http.server.request.duration` / `rpc.server.call.duration`, so failing probes
remain visible — exclude them in SLI queries
([design D5](https://github.com/StaffOps/otel-libs/blob/main/specs/config-contract-v0.3/design.md#d5--health-check-exclusion)).

- HTTP: `/health /healthz /ready /readyz /live /livez /ping /metrics` — exact,
  case-insensitive, trailing slash and query ignored (`/users/ping`,
  `/healthcare`, `/health/live` stay traced). Matched on `url.path`
  (`http.target` fallback). `WithHealthPaths(...)` replaces the list for
  server and client.
- gRPC: the whole `grpc.health.v1.Health/` service (Check, Watch, List), always.
- Clients (`NewHTTPTransport`, `GRPCDialOption`): health calls get no span
  **and no metric** (upstream filter behavior).

---

## Opt-in extensions (`ext/`)

Separate Go modules, so core stays free of AWS/MongoDB/Redis/SQL dependencies:

```bash
go get github.com/staffops/otel-libs/go/ext/otelaws
go get github.com/staffops/otel-libs/go/ext/otelmongo
go get github.com/staffops/otel-libs/go/ext/otelredis
go get github.com/staffops/otel-libs/go/ext/otelsql
```

```go
// AWS SDK v2: middleware on the aws.Config (semconv v1.45)
otelaws.Instrument(&cfg)

// go-redis v9: tracing + pool metrics; call once per client
if err := otelredis.Instrument(rdb); err != nil { ... } // tracing is already installed on a metrics error

// database/sql: tracing + db.sql.* pool metrics
db, closeDB, err := otelsql.Open("pgx", dsn)
if err != nil { ... }
defer closeDB() // instead of db.Close(): unregisters the pool-metrics callback, then closes

// MongoDB driver v2: wrapper types built by Connect (after otelhelper.Setup)
client, err := otelmongo.Connect(ctx, "mongodb://db.example.com:27017/?replicaSet=rs0")
if err != nil { ... }
orders := client.Database("shop").Collection("orders") // *otelmongo.Collection
```

| Module | What it instruments |
|--------|---------------------|
| `ext/otelaws` | AWS SDK v2 calls (S3, SQS, DynamoDB, …): spans `<Service>.<Operation>`, CLIENT except SQS/SNS send and publish (PRODUCER) and SQS receive (CONSUMER), with the legacy `rpc.system=aws-api`, `rpc.service`, `rpc.method=<Operation>` (`OTEL_SEMCONV_STABILITY_OPT_IN=rpc`: `rpc.system.name`, `rpc.method=<Service>/<Operation>`; `rpc/dup`: both), `server.address`/`server.port` of the request, `messaging.system.name` `aws.sqs` / `aws.sns` plus the older `messaging.system` `aws_sqs` / `aws.sns` (dropped when `OTEL_SEMCONV_STABILITY_OPT_IN` contains `messaging` without `messaging/dup`), `aws.sns.topic.arn` on SNS publish (it holds the AWS account id), `messaging.operation.name` = the AWS operation (`Publish`, `SendMessage`), DynamoDB `db.operation.name` and `db.system.name=aws.dynamodb` plus the legacy `db.system=dynamodb` (same opt-in rule as `ext/otelsql`) |
| `ext/otelmongo` | MongoDB Go driver v2 (≥ v2.5.0; pinned v2.10.2): one CLIENT span and one `db.client.operation.duration` point per API call, retries included, named `{operation} {collection}`, with `db.system.name=mongodb` (plus the legacy `db.system`, same opt-in rule as `ext/otelsql`), `db.namespace`, `db.collection.name`, `db.operation.name` (the command the call sends), `server.address` / `server.port` from the connection string, `network.peer.*` of the last attempt; a span per `getMore`, transactions, failures and the attempt event, see below. No query text |
| `ext/otelredis` | go-redis commands: spans named by the uppercased command (`SET`, `CLUSTER INFO`; a pipeline `SET GET`; the dial span `connect`) with `db.system.name=redis`, `db.operation.name` as go-redis provides it (`set`), no command values (`db.statement`) and no connection string; `db.client.connections.*` pool metrics (Prometheus `db_client_connections_usage`, `_max`, `_idle_max`, `_idle_min`, `_waits_total`, `_timeouts_total`, `_hits_total`, `_misses_total`, …) |
| `ext/otelsql` | `database/sql`: one CLIENT span and one `db.client.operation.duration` point per statement, the exemplar on that span, and `db.sql.*` pool metrics, see below. `db.system.name` from the driver: `pgx`, `pgx/v5`, `postgres` → `postgresql`; `sqlite`, `sqlite3` → `sqlite`; `mysql`; `sqlserver`, `mssql` → `microsoft.sql_server`; else `other_sql`. The legacy `db.system` key is emitted too until 1.0, unless `OTEL_SEMCONV_STABILITY_OPT_IN` contains `database` without `database/dup`. `db.namespace` (and legacy `db.name` with the legacy keys) = the database name, see below. Failed operations carry `db.response.status_code` / `error.type`, see below. A pool-metrics registration failure is returned by `Open` (the DB is closed) |

**Instrumentation scope** (specs/semconv-v1.45 SV11, task SM14). Every span
and metric instrument of an ext module is under one scope, the same name in
Go, Python and Node.js: `StaffOps.OtelHelper.Sql`, `StaffOps.OtelHelper.Redis`,
`StaffOps.OtelHelper.AWS` or `StaffOps.OtelHelper.Mongo` (exported as `ScopeName`; for
`ext/otelmongo` the failure records too, owner ruling Q14), with the module's
version (`Version`, e.g. `0.3.0-rc.3`) as the scope version. Before, they kept
the upstream names: `github.com/XSAM/otelsql` (spans, `db.sql.*`),
`github.com/redis/go-redis/extra/redisotel` (spans and pool metrics, version
`semver:9.23.0`) and otelaws's `go.opentelemetry.io/contrib/instrumentation/github.com/aws/aws-sdk-go-v2/otelaws`.
A query or a Collector rule on those names (`otel_scope_name`, TraceQL
`instrumentation:name`) must move to the new ones. The schema URL stays the
upstream one (XSAM, redisotel and otelaws declare none); only the helper's own
`db.client.operation.duration` declares `https://opentelemetry.io/schemas/1.45.0`,
so no metric name has two schema URLs under one scope. A client you instrument
yourself with XSAM, redisotel or otelaws, outside these functions, keeps the
upstream name.

#### `ext/otelredis`: failed calls (ADR-014, A52)

A failed command or pipeline has status ERROR without a description,
`error.type` and `db.response.status_code` (a known reply code), and an
`exception` event with `exception.type` only. The text and the stack go to one
ERROR log record in the span's context, sampled or not, on the same channel and
with the same keys as `ext/otelsql` (below), `db.system.name=redis` included.

- One record per command or pipeline, go-redis's retries included. None for
  `redis.Nil` and for a cancelled context; a deadline is a failure.
- A pipeline fails with the first error of its commands that is not `redis.Nil`.
  go-redis returns the first error of any kind, so before 0.3.0 a missing key
  left the span Unset when a later command failed.
- The text is the server's without what it quotes (`ERR unknown command 'X',
  with args beginning with: ?`, `ERR Error in ACL SETUSER modifier '?': Syntax
  error`), and without credentials (a credentials provider can fail inside the
  call), at most 4 KiB. A Lua script's own error text stays as it is.
- No record for what go-redis does on its own: the `connect` spans of its dials
  (up to five for each attempt; the command reports the failure) and the
  handshake of a connection (`HELLO`, `CLIENT`), which an older server refuses.
- **One span per call (specs/semconv-v1.45 SV12, task SM15, owner ruling Q15
  of 2026-12-09, review round 2):** a command has one span, also when go-redis
  retries it (`MaxRetries`; redisotel's hook wraps the retry loop). The
  handshake of a new connection (`HELLO`, `CLIENT`) runs inside the command that
  needed it and belongs to that command: dropped when it succeeds, exported with
  its own start times and errors when it fails (still one record, the
  command's), at most 16 per command (only ended spans leave). Another
  goroutine's command never decides it. The dials (`connect`) are exported as
  before: go-redis dials in its own goroutine with `context.Background()`
  (`internal/pool/pool.go` `queuedNewConn`) and may hand the connection to
  another waiting command, so a dial belongs to no command. The pool's
  background fill (`MinIdleConns`), a Pub/Sub connection and a cluster client's
  topology questions are exported as before too. Measured: the first command of
  a new connection has `connect` and its own span (was `connect CLIENT CLIENT
  SET` against Redis 7.4, with an ERROR `CLIENT`); a failed first command shows
  `connect HELLO CLIENT CLIENT GET`.
- redisotel makes no span for `AUTH`, so a failed one has no record.
- **Cluster clients and `Ring`:** redisotel has a span per node attempt. The
  record is the call's: one when it fails, with the error your code gets, and
  none when go-redis follows a `MOVED`, `ASK` or `TRYAGAIN` and the call
  succeeds. The span of the redirected attempt stays ERROR with its event.
  go-redis gives `ClusterClient.Watch` no hook: there a redirect writes no
  record, also when the redirects run out, and another retried error writes one
  per attempt.
- **A script that is not loaded yet** (`Script.Run`) writes one record although
  the call returns the value: [HOW-TO](HOW-TO.md#12-opt-in-extensions-ext).
- `ext/otelredis` requires the core module, as `ext/otelsql`.

#### `ext/otelsql`: `db.namespace` and error attributes (design D16, A38, A44)

`Open(driverName, dsn string, opts ...otelsql.Option)` (variadic since 0.3.0,
source compatible). `db.namespace` is resolved once per `Open`, in this order:

1. `otelsql.WithDBNamespace(name)` (an empty name is ignored);
2. the database name parsed from the DSN (standard library only):
   - PostgreSQL URL `postgres://` / `postgresql://`, parsed with `net/url`
     as pgx parses it (a parse error, such as an unencoded `/` in the
     password, is unknown): the path, with `?dbname=` (or pgx's `?database=`)
     winning — also when present but empty, which gives no name, as in pgx;
     libpq's percent-encoded socket host (`postgres://%2Fvar%2Frun%2Fpostgresql/db`)
     is read too; userinfo, query and fragment never reach the namespace;
   - PostgreSQL keyword form `dbname=…` or pgx's `database=…` (`dbname` wins;
     quoted `dbname='orders'`, backslash escapes, the last occurrence wins;
     an unquoted value may hold `=`, such as a base64 password). A malformed
     string — an unterminated quote, a key without `=` — is unknown. An empty
     `dbname=` reads the next keyword as its value, which the name check
     below rejects (no `PGDATABASE` fallback, one line);
   - go-sql-driver/mysql `[user[:pass]@][net[(addr)]]/dbname[?params]`, cut at
     the last `/` (a password may contain `/`), path-unescaped; a candidate
     holding `@`, `(` or `)` (a DSN with no `/dbname` whose password has a
     `/`) is unknown, and so is a DSN with neither `@` nor `(` (`u:a/b`)
     unless it starts with `/` (`/orders`: no user, default address);
   - SQL Server: the URL's `?database=` (parsed with `net/url`, as
     go-mssqldb does), or `database=` /
     `initial catalog=` in the ADO and `odbc:` forms, tokenized on `;` with
     `{braces}` (`}}` = `}`) and `"`/`'` quotes (doubled = literal); an
     unbalanced or trailing-text value makes the whole string unknown. The
     database only, also with a named instance (a documented deviation from
     semconv `sql-server.md`);
3. for the drivers mapped to `postgresql` (`pgx`, `pgx/v5`, `postgres`,
   `postgresql`), the `PGDATABASE` environment variable — not when the DSN
   names a `service=` (the service file decides the database);
4. else none, and one line on stderr per driver name per process, naming the
   driver only (never the DSN): `otelhelper: db.namespace unknown for driver
   <name>; pass otelsql.WithDBNamespace`.

A name from steps 2–3 that holds `@ : , = ( ) { }` or whitespace is treated
as unknown (step 4; a rejected DSN name does not fall back to `PGDATABASE`): a parse gone wrong never puts a credential or a host in
an attribute. The `WithDBNamespace` value is used as given.

Valid pgx URLs that get no `db.namespace` (no attribute and one diagnostics
line, never a leak; pass `WithDBNamespace` instead): a multi-host list of
IPv6 addresses with ports (`postgres://[::1]:5432,[::2]:5433/db`, which
`net/url` rejects), a password with an unencoded `?` or `#`, and a database
name with whitespace (`my%20db`), which the name check rejects on purpose.

SQLite (`sqlite`, `sqlite3`) gets no `db.namespace` from the DSN (a file path
is not a namespace and may leak) and no line; `WithDBNamespace` still sets
one. A DSN registered with pgx `stdlib.RegisterConnConfig` is a key, not a
DSN: pass `WithDBNamespace(cfg.Database)`. With no database in the DSN and no
`PGDATABASE`, pgx and libpq connect to the database named after the user;
the helper does not guess it (no attribute, one line). MySQL: the namespace
is the database given at connect time; a later `USE other` is not reflected
(semconv `mysql.md` asks for this to be documented). A schema given at connect time
(`search_path`, `options`) is not part of the namespace (semconv
`postgresql.md` allows the database alone). The name goes on every span, on
`db.client.operation.duration` and on the `db.sql.*` pool metrics.

Legacy keys on the duration metric (gap note, 2026-12-10): the legacy keys are guaranteed on spans only. On `db.client.operation.duration` the languages differ (measured on k8s01, SM11 runs sm11a and sm11b, 2026-12-10): Go and Python also write `db.system` and `db.name` (Prometheus `db_system`, `db_name`), Node.js only `db.system`, .NET neither. Select the metric by `db_system_name` (and `db_namespace`).

#### `ext/otelsql`: `server.address` and `server.port` (semconv-v1.45 B84, 2026-12-10)

Spans and `db.client.operation.duration` points carry the configured
endpoint, resolved once per `Open`, in this order:

1. `otelsql.WithServerAddress(host, port)` (an empty host is ignored; a port
   outside 1–65535 is not recorded). Use it for a pgx
   `stdlib.RegisterConnConfig` key: `WithServerAddress(cfg.Host, int(cfg.Port))`;
2. the DSN (standard library only, as for `db.namespace`):
   - PostgreSQL URL: the host and port of the authority (userinfo split off
     by `net/url`; libpq's percent-encoded socket host read too), with
     `?host=` / `?port=` winning, as in pgx;
   - PostgreSQL keyword form: `host=` and `port=` (`hostaddr=` is not read:
     pgx v5.13 ignores it);
   - go-sql-driver/mysql: `tcp(host[:port])` (IPv6 in brackets) and
     `unix(/path/to/socket)`;
3. for the PostgreSQL drivers, `PGHOST` / `PGPORT` for what the DSN leaves
   out — not when it names a `service=` or `PGSERVICE` is set (the service
   file decides);
4. else neither attribute, and no diagnostics line.

A TCP endpoint without a port gets the driver's default (`5432`, `3306`), as
the Python, Node.js and .NET helpers record it (owner ruling 2026-12-10:
SQL `server.port` is always written; semantic conventions v1.45 say a default
port SHOULD NOT be set, `docs/db/database-spans.md` "Database server address").
A PostgreSQL socket directory (`host=/var/run/postgresql`) becomes the socket's
path, `/var/run/postgresql/.s.PGSQL.5432` (the directory cleaned as pgx joins
it: `/tmp//` → `/tmp/.s.PGSQL.5432`), and a MySQL `unix(…)` address its path,
both without `server.port` (as Node.js, B64). No attribute for a host list
(`host=a,b`, `postgres://a:5432,b:5432/db`), a port that is not a number, a
DSN the parse cannot read, another MySQL network (a registered dialer), a
driver's implicit default address (`/orders`, no `PGHOST`), SQL Server,
SQLite and other drivers. A host from steps 2–3 holding `@ , = ? # ; ( ) { } '`
or whitespace is dropped, and so is every endpoint of a PostgreSQL URL whose
password holds an unencoded `/`, `?` or `#` (`postgres://admin:12345/rest@db/x`:
`net/url` would read `admin:12345` as host and port; detected by an `@` after
the authority); a MySQL DSN is split at its last `@`, as the driver splits it.
So userinfo, query parameters and the rest of the DSN never reach an
attribute. The `db.sql.*` pool metrics do not carry the two
keys (their series are unchanged).

A failed operation (status ERROR, no description, as before):

| Driver error | Span | `db.client.operation.duration` |
|--------------|------|------------|
| PostgreSQL SQLSTATE (`SQLState()` method: pgx `*pgconn.PgError`, lib/pq `*pq.Error`), accepted as `^[0-9A-Z]{5}$` with at least one digit (`EPIPE` is rejected, and so is an application-defined code of letters only, `RAISE ... USING ERRCODE = 'ABCDE'`: `_OTHER`) | `db.response.status_code` = `error.type` = `23505` | the same |
| MySQL server error (`Number` field of a struct named `MySQLError`, go-sql-driver `*mysql.MySQLError`, read by reflection), 1–65535 outside the client range 2000–2999 | `1062` on both | the same |
| none of these (connection refused, a client error such as MySQL 2003, SQLite, other databases) | `error.type=_OTHER`, no `db.response.status_code` | the same; no point for a failed connection |
| `driver.ErrSkip` from `ExecContext` / `QueryContext`: not a failure, see below | none with driver `mysql`; else Unset, no attribute, no exception event | none |

The code is searched along the error's `Unwrap` chain (`%w`, `errors.Join`);
message text never reaches an attribute. Only errors are recorded (PostgreSQL
warnings and notices are not). A `sql.rows` span can fail in `Next` and again
in `Close`: the first failure decides its attributes.

**Exception detail goes to a correlated log** ([ADR-014](https://github.com/StaffOps/otel-libs/blob/main/specs/decisions/ADR-014-exception-detail-in-correlated-logs.md), task A36).
A failed operation's `exception` event keeps only `exception.type` (the
helper's `error.type` rule of `WithSpan`: the first `ErrorType()` method in
the chain, else `semconv.ErrorType`, e.g. `*pgconn.PgError`); no
`exception.message`, no `exception.stacktrace`. The error's text and a stack
go to one ERROR log record per recorded error, emitted in the span's context
(same `trace_id` / `span_id`, also when the span is not sampled), through the
helper's log channel: OTLP while a logs exporter is installed, else the
stdout JSON fallback (`logger` `otel-helper`, then `trace_id` and `span_id`);
the level rules of `NewSlogHandler` apply (ERROR passes every environment
level). Body and `exception.message` = `err.Error()`; `exception.type` = the
event's type; `exception.stacktrace` = `debug.Stack()` taken where XSAM
records the error, without the helper's frames, so it starts at
`github.com/XSAM/otelsql.recordSpanError` and runs down through
`database/sql` to your call (Go errors carry no stack of their own; cut in the
middle above 12 KiB). The record also carries `db.system.name` and, when
the error has one, `db.response.status_code` and `error.type` (the same
values as the span, computed for an unsampled span too), so database records
can be selected apart from application failure records. A `sql.rows` span
whose `Next` and `Close` both fail with different errors gives two records;
the same failure reported twice on one span (pgx and modernc.org/sqlite return
it from `Next` and from `Close`) gives one. A cancellation (`context.Canceled`, a gRPC `Canceled`
status) keeps its type-only event and writes no record, as `WithSpan`. A
failed query inside your own `WithSpan` gives two records: the database
span's and the `WithSpan` span's, each in its own span context. The record
can quote statement values or row data (`Duplicate entry 'x'`,
`invalid input syntax for type integer: "x"`): treat the log pipeline as
sensitive (ADR-014 Negative). The severity is ERROR and the naming
`exception.*`, a deliberate deviation from the database exception
conventions (root README gaps).

`ext/otelsql` requires the core module for this channel (`replace => ../..`
on the branch; a release tags the core first): importing it brings the
core's dependency graph (OTLP exporters, gRPC, the Prometheus exporter) into
your module graph; the binary links only what is used. Without
`otelhelper.Setup` (or after `Shutdown`) the records still go to the stdout
JSON fallback at INFO, so a program that uses `ext/otelsql` without `Setup`
sees one stdout line per failed operation.

**One span and one point per statement**
([specs/semconv-v1.45](https://github.com/StaffOps/otel-libs/blob/main/specs/semconv-v1.45/design.md)
SV-D7, contract task A43). The helper records `db.client.operation.duration`
itself, under the scope `StaffOps.OtelHelper.Sql` (schema URL 1.45.0), when the
statement's span ends and in that span's context: the exemplar of a sampled
statement is its own span; an unsampled one has a point and no exemplar. The
value is the span's duration, the buckets are 0.001 … 10 s. XSAM's own points
are not exported.

- `sql.conn.prepare`, `sql.rows` and `sql.connector.connect` have a span only
  when they fail, because `database/sql` returns such an error without another
  call to the driver. A failed prepare is named like its statement and counts as
  a failed statement; the other two have no point.
- `sql.conn.reset_session` has no span: `database/sql` acts on its error by
  taking another connection and never returns it.
- `sql.conn.begin_tx`, `sql.tx.commit` and `sql.tx.rollback` have spans and no
  points. `Ping` has neither; a connection it cannot open has the failed span.
- A panic of the driver in connect, prepare or a statement is a failure there
  (status ERROR, `error.type=_OTHER`, one record with the panic text) and goes on
  with the same value. Before, the span was Unset with the panic text on it, and
  a statement's point was a success.
- A value that `Scan` cannot convert is **not** a database failure (owner ruling,
  2026-12-08): no span, no record, and your code gets the error. On Go 1.27
  pgx and go-sql-driver/mysql convert the columns themselves
  (`driver.RowsColumnScanner`) and XSAM reports those errors; the helper ignores
  them, because both drivers read the whole row before. The errors of **another**
  driver that converts itself, or of a driver that wraps one of these two, are
  reported on `sql.rows`, with the error's text (which can quote the value) in
  the record: one of them may be a lost connection, and the error does not tell.
- Not seen: an error from `Rows.NextResultSet` (XSAM does not record it), a panic
  while rows are read, and a call `database/sql` ends without the driver (context
  already done, no free connection).

**The span in the driver's context.** A span that may not exist cannot be given
to the driver, so connect and prepare (every driver) and `ExecContext` /
`QueryContext` with driver `mysql` run in the caller's context. Spans started
from that context (a pgx `ConnectTracer`, a custom dialer) and a driver that logs
with it use the caller's span: when a connect fails, the dialer's spans are
siblings of the ERROR `sql.connector.connect` span, not children. A span
processor that acts on the goroutine while a span runs (profile labels) sees
nothing for these spans. Prepared statements, and `ExecContext` / `QueryContext`
with other drivers, run in their own span.

`driver.ErrSkip`: go-sql-driver/mysql returns it for a statement with arguments
when `interpolateParams` is off, or when it cannot interpolate the statement;
`database/sql` then prepares and runs it. With driver `mysql` the skipped call
has no span and no point, so the statement has one of each: the helper starts
the span of `ExecContext` / `QueryContext` when the driver has answered, with
the time the call began. With any other driver that skips, the skipped call has no point but
its span stays, Unset. Only `driver.ErrSkip` itself is a skip: a wrapped one, or
one from a prepared statement, reaches the application and is a failure.

When `database/sql` repeats a call after `driver.ErrBadConn`, each attempt has
its own span, point and record.

([design D14](https://github.com/StaffOps/otel-libs/blob/main/specs/config-contract-v0.3/design.md#d14--go-ext-modules-api-a10-validation),
[D16](https://github.com/StaffOps/otel-libs/blob/main/specs/config-contract-v0.3/design.md#d16--protocol-span-error-attributes-r12-tasks-a38-a40-a44-a46-a43-upstream))

#### `ext/otelmongo`: MongoDB (specs/mongodb-instrumentation, MT4)

The v2 driver has no operation hook, so the module mirrors its API: `Client`,
`Database`, `Collection`, `IndexView`, `SearchIndexView`, `Cursor`, `ChangeStream`
and `Session` have the driver types' methods (`TestWrapperMethodSetsMatchTheDriver`
fails when a driver bump adds or removes one), and `Unwrap()` returns the driver
value, uninstrumented. Change your `*mongo.*` types to these. Build the client with
`otelmongo.Connect(ctx, uri, opts...)`:

| Option | Effect |
|--------|--------|
| `WithClientOptions(...*options.ClientOptions)` | Driver client options, applied after `uri`; a `SetMonitor` among them still gets every command event (the helper's monitor runs first) |
| `WithTracerProvider`, `WithMeterProvider` | Default: the global providers when `Connect` runs, so call it after `otelhelper.Setup` |
| `WithoutMetricTarget()` | Drops `db.namespace` and `db.collection.name` from the metric (spans keep them): a database or collection per tenant |

`uri` is the configured address of every span and point: one endpoint gives
`server.address` (and `server.port` off 27017); several give the hosts sorted and
comma-joined (at most five, with ports when one is not 27017); `mongodb+srv://host`
for SRV; never the credentials or the query. An empty or unreadable `uri` is an
error before the driver is called (contract R8). A second `ApplyURI` passed through
`WithClientOptions` changes where the driver connects, not the address the
telemetry reports: pass the connection string to `Connect` only.

**Spans** (semconv v1.45.0). One CLIENT span per API call, from before server
selection to the return, so retries and pool checkout are inside it.
`db.operation.name` is the command sent: `insert` (`InsertOne`, `InsertMany`),
`update` (`Update*`, `ReplaceOne`), `delete`, `find` (`Find`, `FindOne`),
`findAndModify` (`FindOneAnd*`), `aggregate` (`Aggregate`, `CountDocuments`,
`Watch`), `count` (`EstimatedDocumentCount`), `create` (`CreateCollection`,
`CreateView`), `drop`, `dropDatabase`, the index and search-index commands, a
`RunCommand`'s first key (the cardinality of the commands you run). A collection
`BulkWrite` is `insert` / `update` / `delete` when every model has the same type
(`[UpdateOne, UpdateMany]` is mixed), else `bulkWrite`; with two models or more it
carries `db.operation.batch.size` (`InsertMany` does not). `Client.BulkWrite` is
`bulkWrite admin`. An empty bulk is refused by the driver: no span.

**Cursors.** Each `getMore` that `Next`, `TryNext` or `All` sends is a span
`getMore {collection}`, a sibling of the cursor-creating span (same parent), with
`db.mongodb.cursor_id` (also on the creating span while the cursor stays open) and a
span link to it. A call served from the buffered batch has no span; `All` is one
span. An idle change stream or tailable cursor has about one `getMore` span per
await period (`maxAwaitTimeMS`): group `db_operation_name="getMore"` in dashboards.
A `getMore` repeated on the same cursor after a failure is a retry (an attempt
event); a call that needed a batch and failed before sending a command (checkout,
deadline) still has one ERROR `getMore` span, a cancelled one none.
A change-stream resume ends the failed `getMore` span with its error (and one
record) and starts an `aggregate` span; later `getMore` spans link to it.
`killCursors` and `endSessions` have no span.

**Transactions.** `Session.CommitTransaction` / `AbortTransaction`: one span
`commitTransaction admin` / `abortTransaction admin` when a command is sent, retries
included; an abort is never ERROR (the driver swallows abort errors).
`Session.WithTransaction` is an INTERNAL span `transaction` without `db.*`
attributes (no database edge), the parent of the callback's operations and of the
commits the driver sends. Pass the session with `otelmongo.NewSessionContext(ctx,
sess)`; in `UseSession` and `WithTransaction` callbacks `otelmongo.SessionFromContext`
returns it.

**Failures** (ADR-014, ADR-016). ERROR without a description; a server code in
`db.response.status_code` and `error.type` (for a bulk the write error with the
lowest request index, then the write-concern error); without one (a network error,
`mongo.ErrorCodes` reporting `[0]`, a deadline the client hits first) `error.type` is
the Go type, e.g. `go.mongodb.org/mongo-driver/v2/mongo.CommandError`.
`mongo.ErrNoDocuments` and `context.Canceled` are not failures; a timeout is. The
exception event keeps `exception.type`; the text goes to one ERROR record in the
span's context, under the scope `StaffOps.OtelHelper.Mongo` (on stdout: `"logger":
"StaffOps.OtelHelper.Mongo"`), sampled or not, with `db.system.name` and the codes. A
sensitive command (`createUser`, `saslStart`, …) records no text. A failed attempt
the driver retried is a span event `otelhelper.db.attempt_failed` (`error.type`, the
code, the attempt's `network.peer.*`; no message): a recovered call stays Unset. A
driver call that panics ends its span ERROR (the record names the panic's type only)
and records the point; the panic goes on to the caller.

**Metric.** `db.client.operation.duration` once per call, equal to the span's
duration, recorded in the span's context (its exemplar opens the operation span, not
the caller's), with `db.system.name`, `db.namespace`, `db.collection.name`,
`db.operation.name`, `server.address` / `server.port` and, on a failure,
`error.type` / `db.response.status_code`. Never `network.peer.*`, cursor ids or the
legacy `db.system`. An exemplar (and a record's Loki → Tempo link) resolves only when
the gateway's tail sampler keeps the trace.

**Not instrumented** (recorded gaps). GridFS (`Database.GridFSBucket` returns the
driver's bucket) and client-side encryption (`mongo.ClientEncryption` takes a driver
client from `Unwrap()`). Libraries, ODMs and helpers that take or build
`*mongo.Client` / `*mongo.Collection` themselves bypass the wrappers: their calls
emit nothing. The module requires the core module, as `ext/otelsql`.

---

## Migration from 0.2.0

The full list, with every telemetry-output change for dashboards and alerts, is
in the [CHANGELOG](../CHANGELOG.md) (Unreleased → Go and the "telemetry output
changes" table). The changes most likely to need action:

| 0.2.0 | 0.3.0 — what to do |
|-------|--------------------|
| `SERVICE_NAME`, `ENVIRONMENT` | Still work, warn. Set `OTEL_SERVICE_NAME` and `OTEL_RESOURCE_ATTRIBUTES=deployment.environment.name=<env>` |
| Default `service.name` `my-service`, environment `LOCAL` | Unset name → `unknown_service:<exe>` + warning; unset environment → attribute **absent** (log level INFO, not DEBUG). The Collector needs a tail-sampling branch for spans without it |
| `OTEL_EXPORTER_OTLP_INSECURE=true` with `https://` gave plaintext | The scheme wins: use `http://` for plaintext |
| `https://host` (no port) under http/protobuf went to 4317 | Goes to 443; set the port explicitly |
| `/v1/<signal>` added by hand to work around a dropped path prefix | Remove it: prefixes are kept (`…/otlp` → `/otlp/v1/<signal>`) |
| Credentials in the endpoint URL (`https://user:pw@host`) | Stripped with a warning: use `OTEL_EXPORTER_OTLP_HEADERS=Authorization=Basic%20<base64>` |
| Header keys like `x+y` | Skipped with a warning (keys must match `[A-Za-z0-9._-]+`); keys compared case-insensitively |
| `OTEL_EXPORTER_OTLP_TIMEOUT` ignored (10 s fixed) | Honored, in milliseconds |
| `WithExtraInstrumentation`, `HasInstrumentation`, `OTEL_HELPER_EXTRA_INSTRUMENTATION` | Removed / no effect: import `ext/otelsql`, `ext/otelredis`, `ext/otelaws` (MongoDB: `ext/otelmongo`, new in 0.3.0) |
| `otelsql.Open` returned `(db, err)` | Returns `(db, closeDB, err)`: `defer closeDB()` |
| `*Interceptor()` gRPC functions | `grpc.NewServer(otelhelper.GRPCServerOption())`, `grpc.NewClient(target, otelhelper.GRPCDialOption())` |
| `http.server.duration` (ms), `rpc.server.duration` (ms), `process.runtime.go.*` | `http.server.request.duration` (s), `rpc.server.call.duration` (s), `go.*` runtime metrics — update queries; no setting brings the old names back (`rpc/dup`, `rpc/old` and `OTEL_GO_X_DEPRECATED_RUNTIME_METRICS` have no effect) |
| Server span names from the `operation` argument | `<METHOD> <route>`: filter on `http.route` |
| Health requests had no metric | Counted in `http.server.request.duration`: exclude probe routes in SLIs |
| `MetricsHandler()` 503 when Prometheus was off | `200` with an empty body |
| `NewSlogHandler()` without an endpoint dropped records | Writes stdout JSON |
| Go 1.22 | Go 1.26 |

---

## Architecture

```
[ Go app: otelhelper.Setup ]
      │ OTLP (gRPC :4317 or http/protobuf :4318), gzip, TLS by scheme
      ▼
[ OTel Collector: k8sattributes, tail sampling ]
      ▼
 traces → Tempo · metrics → VictoriaMetrics/Prometheus · logs → Loki
```

- The SDK samples with `parentbased_always_on` (health spans dropped); what to
  keep is decided by tail sampling at the Collector gateway.
- The SDK sets only `service.name`, `deployment.environment.name` and
  `service.instance.id`; the Collector enriches the rest.
- Everything goes through the Collector, never directly to a backend — except
  the Prometheus `/metrics` fallback.

## Tests

See [TESTS.md](TESTS.md). Quick run (unit + parity, from the repo root):

```bash
docker compose -f testing/docker-compose.yml run --rm go-tests
```

## Project structure

```
go/
├── otelhelper.go      # Setup / Shutdown lifecycle, GetTracer, GetMeter, resource
├── options.go         # Options + With* functional options
├── config.go          # Env resolution, validation, deprecations, propagators
├── endpoint.go        # OTLP endpoint / TLS / timeout / compression / headers resolution
├── tracing.go         # TracerProvider, sampler, StartRootSpan
├── failure.go         # WithSpan, RecordFailure (application span failure rule, R11)
├── health.go          # Health-check sampler and path matching
├── processors.go      # debug=true marker on entry spans
├── metrics.go         # MeterProvider, runtime metrics, Prometheus reader, MetricsHandler
├── logging.go         # LoggerProvider, per-record slog handler, NewLogger, DefaultLogLevel
├── console.go         # console (stdout) exporters
├── middleware.go      # NewHTTPHandler, NewHTTPTransport, gRPC stats handlers
├── httpclient.go      # the RoundTripper NewHTTPTransport returns
├── httpoptin.go       # HTTP opt-in metrics: order of the switches
├── parentprovider.go  # which TracerProvider starts an HTTP span (A67)
├── urlredact.go       # query redaction of url.full and url.query, and their bound
├── httppanic.go       # an HTTP handler that panics (A68)
├── diag.go            # stderr diagnostics logger, redaction, warn-once
├── instrumentation.go # pointer to the ext/ modules
├── doc.go             # package documentation
├── *_test.go          # unit + parity tests (TESTS.md)
├── ext/               # otelaws, otelmongo, otelredis, otelsql (separate modules)
├── internal/          # exclog (instrumentation records), scopefilter, paritytest (fixture helpers, tests only)
└── example/           # go-api, go-backend, go-process, go-custom-signals
```
