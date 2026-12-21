# Changelog

All notable changes to this project are documented here. Format based on
[Keep a Changelog](https://keepachangelog.com/); versioning follows
[Semantic Versioning](https://semver.org/).

This is a monorepo; each language package is versioned independently but is
currently aligned at the same version.

## [Unreleased]

Target: **`0.3.0` for Go and Python** (one coordinated release, preceded by
`0.3.0-rc.1`; design D10). **Release candidate: `0.3.0-rc.2`** (2026-10-28) — tags
`v0.3.0-rc.2` (Python `0.3.0rc2`), `go/v0.3.0-rc.2` and
`go/ext/{otelaws,otelredis,otelsql}/v0.3.0-rc.2`. `rc.1` was tagged the same
day but its CI failed (SQLAlchemy test floor on Python 3.13, e2e VCS stamping),
so no Python release was published for it; its Go tags exist and are superseded
by `rc.2`. .NET releases are now tagged
`dotnet/vX.Y.Z` (design D10 A11 ruling). **The Python package rename
(ADR-011: `otel-helper` → `staffops-otel-helper`, `import staffops_otel_helper`)
lands after rc.2**: `0.3.0rc2` was published as `otel-helper`; the next
candidate, `0.3.0rc3`, is the first under the new name. It implements the cross-language config contract in
[`specs/config-contract-v0.3/`](https://github.com/StaffOps/otel-libs/tree/main/specs/config-contract-v0.3) (ADR-001 to
ADR-008). **.NET is unchanged and stays on 0.2.x**: it adopts the same contract
in Phase C (ADR-004); until then its differences are `xfail` cases in
`parity/cases.json`.

*Note 2026-11-12 (.NET task C18):* superseded for .NET on this branch — .NET
implements the same 0.3 contract (Phase C, tasks C4–C17; every `dotnet`
parity status is `pass` or a recorded D-NET15 skip). Its first release
candidate, `0.3.0-rc.1` (tag `dotnet/v0.3.0-rc.1`, packages
`StaffOps.OtelHelper*`), follows the final validation, task C19; the released
.NET `0.2.1` keeps the 0.2 behavior.

*Note 2026-11-15 (.NET task C19):* the tag `dotnet/v0.3.0-rc.1` (on
`bedce89`) was never published — its CI run failed before the publish jobs
(a test, not the library; see the .NET section) — so **`0.3.0-rc.2`** (tag
`dotnet/v0.3.0-rc.2`) is the first published 0.3 .NET release candidate. The
rc.1 tag is not moved.

**Node.js release candidate: `0.3.0-rc.1`** (2026-11-04) — tag
`nodejs/v0.3.0-rc.1`, the first npm release of the six packages
`@staffops/otel-helper`, `-sql`, `-redis`, `-aws`, `-pino` and `-winston`,
all at `0.3.0-rc.1` (the opt-in packages pin the core at that exact
version). Published by CI to npmjs with dist-tag `next` and provenance
through trusted publishing (OIDC, no token), then to GitHub Packages with
the same bytes. It implements the same 0.3 contract (Phase B,
[`specs/nodejs-otel-helper/`](https://github.com/StaffOps/otel-libs/tree/main/specs/nodejs-otel-helper)).
Install an exact version (`npm install @staffops/otel-helper@0.3.0-rc.1`):
until the first stable release, npm `latest` points at the deprecated
`0.0.0-bootstrap.0` placeholder that trusted publishing needed.

Read the migration guide for your language first; the sections after it are
the detailed record of every change.

### Documentation site and dashboards (task A50, phase 1)

- **Added** an Observability section to the documentation site, separate
  from the library reference:
  - an overview of the pipeline and the Grafana data-source wiring;
  - one page per signal (traces, metrics, logs, profiles);
  - correlation (exemplars, trace ↔ log, trace → metrics, service graph);
  - diagnosis pages (RED, errors, latency and saturation, database errors).

  The correlation page documents the **unsampled dead link**: a Loki failure
  record from an unsampled span (database records, task A36; Python and
  Node.js HTTP and gRPC server records, task A37) carries a valid `trace_id`
  that Tempo does not have. Select those records by `db_system_name` /
  `error_type` instead.
- **Added** library pages:
  - an overview with the cross-language similarities and differences;
  - auto-instrumentation, with the installed instrumentations, upstream
    versions and the auto-emitted metrics per language (observed on the
    demo; rows still to be measured are marked);
  - custom spans, metrics and logs, with one snippet per language that
    follows the failure rule (ADR-014, ADR-016) through the helper failure
    APIs. The `custom-signals` example apps predate that rule and are
    rewritten in phase 2.
- **Added** `docs/handoff.md` (state, open work, how to resume), a
  Contributing page, a Collector prerequisites page, and the Node.js package
  READMEs to the site navigation (`.gitignore` now keeps
  `docs/site/nodejs/packages/`; the docs workflow also watches `README.md`,
  `docs/handoff.md` and `nodejs/packages/*/README.md`). The per-language test guides move to
  Contributing in the navigation; their files do not move.
- **Added** `dashboards/demo/`: the six Grafana dashboards of the
  four-language demo (start page, overview, exceptions and logs, span
  hygiene, database errors, exemplars), in English.
- **Removed** the sample dashboards `dashboards/01-api-business-metrics.json`,
  `02-workers-background.json` and `03-traces-reliability.json`. They queried
  .NET-example business metrics only, and span-metric names
  (`spanmetrics_apm_*`) that the Collector no longer produces.
- **Changed** the root README: the "Known emitted-telemetry gaps" table, the
  Collector prerequisites list and the dashboards paragraph moved to the
  site (library overview, Collector prerequisites, Dashboards). The headings
  stay, each with a link, so existing anchors still resolve.

### Migration guide 0.2 → 0.3 — Go

**First: the module path changed** ([ADR-010](https://github.com/StaffOps/otel-libs/blob/main/specs/decisions/ADR-010-go-module-path-matches-repo.md)).
`github.com/staffops/staffops-otel-libs/go` → `github.com/staffops/otel-libs/go`
(and `…/go/ext/{otelaws,otelredis,otelsql}`), matching the repository name.
Rewrite imports, e.g.
`grep -rl staffops-otel-libs --include='*.go' --include=go.mod . | xargs sed -i 's#staffops/staffops-otel-libs#staffops/otel-libs#g'`,
then `go get github.com/staffops/otel-libs/go@v0.3.0-rc.2 && go mod tidy`.
Pinned `go/v0.2.x` releases keep the old path.

**Pinned `go/v0.1.0`–`go/v0.2.1` fail checksum verification on a cold module
cache (found 2026-11-24 by a consumer's CI).** The repository history was
rewritten on 2026-10-28 (`git filter-repo`); the tags kept their names and
dates but point at rewritten commits, so the module zip hash no longer matches
the one `sum.golang.org` recorded at the first fetch (`SECURITY ERROR ...
checksum mismatch` or `verifying module` in `go mod download`). The original
contents cannot be restored. Until you move to 0.3.0 (new module path, never
rewritten): set `GONOSUMDB=github.com/staffops/*` (or `GOPRIVATE`) in CI and
dev, and refresh the two `go.sum` lines of
`github.com/staffops/staffops-otel-libs/go` with the hashes `go mod download`
computes now.

Build and API (compile errors):

1. **Toolchain ≥ Go 1.26** — older toolchains fail with
   `go: go.mod requires go >= 1.26.0` (ADR-005).
2. **gRPC interceptors are gone** (`undefined: otelhelper.UnaryServerInterceptor`,
   and the stream/client variants): use
   `grpc.NewServer(otelhelper.GRPCServerOption())` and
   `grpc.NewClient(target, otelhelper.GRPCDialOption())`.
3. **`WithExtraInstrumentation`, `Options.ExtraInstrumentation` and
   `Options.HasInstrumentation` are removed** — they never changed anything;
   import `ext/otelsql`, `ext/otelredis`, `ext/otelaws`.
4. **`ext/otelsql.Open` returns `(db, closeDB, err)`** — `defer closeDB()`
   instead of `db.Close()`.

Configuration (behavior changes, no compile error):

5. **Identity:** set `OTEL_SERVICE_NAME` and
   `OTEL_RESOURCE_ATTRIBUTES=deployment.environment.name=<env>`. There is no
   `my-service` / `LOCAL` default any more: an unset name gives the SDK's
   `unknown_service:<exe>`, an unset environment leaves the attribute absent and
   the log level at INFO (ADR-003). Standard variables now beat `SERVICE_NAME`
   / `ENVIRONMENT`, which are deprecated (warned once).
6. **TLS follows the scheme.** `https://…` + `OTEL_EXPORTER_OTLP_INSECURE=true`
   is no longer plaintext — use `http://`. `INSECURE` only applies to
   schemeless `host:port` endpoints.
7. **Endpoints follow the OTLP spec.** `https://host` without a port under
   `http/protobuf` goes to **443** (was 4317); path prefixes are kept
   (`…/otlp` → `/otlp/v1/<signal>`), so drop any `/v1/<signal>` you added as a
   workaround; a gRPC URL without a port still gets `:4317` but warns — add the
   port. Per-signal `OTEL_EXPORTER_OTLP_<SIGNAL>_*` variables are honored and a
   per-signal endpoint alone now exports that signal.
8. **Credentials:** URL userinfo/query are stripped (warned, redacted). Put
   basic auth in a header:
   `OTEL_EXPORTER_OTLP_HEADERS=Authorization=Basic%20<base64>`. Header keys must
   match `[A-Za-z0-9._-]+` (others, e.g. `x+y`, are skipped with a warning) and
   are lowercased; values are percent-decoded.
9. **Timeouts** are milliseconds (`OTEL_EXPORTER_OTLP[_<SIGNAL>]_TIMEOUT`) and
   now actually apply; **gzip** is the default compression for every signal.
10. **Deprecated, warned once, removed in 1.0:** `SERVICE_NAME`, `ENVIRONMENT`,
    `OTEL_HELPER_SAMPLE_RATIO` (→ `OTEL_TRACES_SAMPLER=parentbased_traceidratio`
    + `OTEL_TRACES_SAMPLER_ARG`), `OTEL_HELPER_DISABLED_SIGNALS`
    (→ `OTEL_{TRACES,METRICS,LOGS}_EXPORTER=none`), schemeless `http/protobuf`
    endpoints. `OTEL_HELPER_EXTRA_INSTRUMENTATION` has no effect and warns.
11. **Bad env values never fail `Setup`** (warn + default); the same invalid
    value passed in code now fails `Setup` with an error naming the option.
12. **`NewSlogHandler` now drops records below the environment level on the
    OTLP path too** (LOCAL=Debug, DEV/HML/unset=Info, PRD=Warn — before, only
    its stdout fallback was filtered, so PRD exported DEBUG/INFO). There is no
    option to turn this off: to export a lower level, build the logger with
    `NewLogger(env, debug)` and the level you want (e.g.
    `NewLogger(otelhelper.DEV, false)` in PRD, or `debug=true` for DEBUG), or
    set `OTEL_HELPER_DEBUG_LEVEL=true` / `WithDebug()` (also marks entry spans).
    Code values equal to the default now always win over the environment:
    `WithSampleRatio(1.0)` beats `OTEL_TRACES_SAMPLER`, `WithPrometheusMetricsPort(9464)`
    beats `OTEL_HELPER_METRICS_PORT`, a non-nil empty `WithDisabledMetrics` /
    `WithDisabledSignals` list beats the env list (`nil` still means "use env").

Runtime and operations:

13. **Shutdown:** handle `SIGTERM` (`signal.NotifyContext`) and call `Shutdown`
    with a fresh deadline — the helper installs no signal handler. After a
    `Shutdown` + new `Setup`, obtain tracers, meters and instrumented handlers
    again.
14. **`MetricsHandler()`** answers 503 before `Setup` and after `Shutdown`, and
    200 with an empty body when Prometheus is deliberately off.
15. **Dashboards and alerts:** Go HTTP, gRPC and runtime metrics are renamed and
    HTTP server spans are named `<METHOD> <route>` — see the telemetry table
    under "Breaking — telemetry output changes" below.
    Health requests are now **counted** in `http.server.request.duration` and
    `rpc.server.call.duration` (still not traced): exclude probe routes and
    `grpc.health.v1.Health/*` from SLI queries. *(Corrected 2026-12-07: the
    temporary bridges `OTEL_GO_X_DEPRECATED_RUNTIME_METRICS=true` and
    `OTEL_SEMCONV_STABILITY_OPT_IN=rpc/dup` no longer exist with contrib
    v0.73.0; move dashboards before upgrading.)*
16. **`ext/otelredis` spans no longer carry command values** (`db.statement`)
    and gain pool metrics; `ext/otelsql` emits `db.system.name` (legacy
    `db.system` kept until 1.0).
17. **Debug marker:** with debug mode on, `debug=true` is now set on spans with a
    **remote** parent too, so a debug service marks every inbound request — see
    the Collector prerequisites below.
18. **Resource identity (design D1 rows of 2026-10-29, A16):** a blank
    `service.name`, `deployment.environment.name` or `service.instance.id`
    (in `OTEL_RESOURCE_ATTRIBUTES` or `WithResourceAttributes`) means "not
    provided": the next source applies (except a blank env
    `deployment.environment.name=`, which the Go SDK re-adds as `""` — known
    gap). `WithServiceName` / `WithEnvironment` now win over the same key in
    `WithResourceAttributes` on the wire too. `OTEL_RESOURCE_ATTRIBUTES`
    values are trimmed with the contract set after percent-decoding
    (`%20x%09` → `x`); `telemetry.sdk.*` set there or in code are ignored (a
    code value warns once). An empty key in `WithResourceAttributes` now
    **fails `Setup`**. The identity warnings are written once per process.
19. **BREAKING — endpoint hosts, ports and paths (design D1 rows of
    2026-10-29, A17).** Write the host as a canonical dotted quad or a DNS
    name: `127.1`, `0x7f.0.0.1`, `2130706433`, `01.2.3.4` and `1.2.3.256` are
    now **invalid** (env: warned as `<unparseable URL>`, the next endpoint
    applies; code: ``Setup` fails`). Port `0` is invalid. An invalid `%` escape in an
    http/protobuf path (`/%zz`) is invalid. Hosts are lowercased and non-ASCII
    hosts punycoded (UTS #46 non-transitional: `straße.de` →
    `xn--strae-oqa.de`). **Kubernetes:** a namespace made only of digits makes a
    short name end in a number — `collector.2024` is invalid; use the FQDN
    (`collector.2024.svc.cluster.local`) or `collector.2024.svc`. With an `@`
    in the path or query, diagnostics show only `<scheme>://`.
20. **BREAKING — export deadline, TLS files, header bytes (design D1 rows of
    2026-10-29, A18).** `OTEL_BSP_EXPORT_TIMEOUT`, `OTEL_BLRP_EXPORT_TIMEOUT`
    and `OTEL_METRIC_EXPORT_TIMEOUT` are no longer honored (they warn): set
    `OTEL_EXPORTER_OTLP_TIMEOUT` / `OTEL_EXPORTER_OTLP_<SIGNAL>_TIMEOUT`, which
    is now always the deadline of the exporter, the batch processors and the
    periodic reader (10 s by default; it used to be the SDKs' 30 s when no
    timeout was set). `WithExportTimeout` above 86 400 000 ms **fails
    `Setup`**. The helper builds the TLS configuration from the
    `OTEL_EXPORTER_OTLP[_<SIGNAL>]_CERTIFICATE` / `_CLIENT_KEY` /
    `_CLIENT_CERTIFICATE` files itself: each file per-signal, then generic; an
    incomplete or rejected client pair warns and uses server authentication
    (the log exporter used to drop the CA too). A decoded header value that is
    not printable ASCII is skipped with a warning (it used to fail every gRPC
    export). A value-length limit of `0` warns and the next level applies
    (per-signal, then generic, then no limit; it used to truncate every value
    to `""`). `OTEL_BSP_MAX_EXPORT_BATCH_SIZE` above `OTEL_BSP_MAX_QUEUE_SIZE`
    (and the `OTEL_BLRP_*` pair) warns naming both and uses the queue size
    (the span processor used to clamp silently to min(512, queue)).

21. **BREAKING — exporter lists, disabled signals, interval (design D1 rows
    of 2026-10-29, A19).** `OTEL_HELPER_DISABLED_SIGNALS` no longer disables
    a signal whose `OTEL_<SIGNAL>_EXPORTER` is set: if you set both, remove
    the deprecated variable and use `OTEL_<SIGNAL>_EXPORTER=none`.
    A standard variable counts only when it holds a valid entry (`none`
    included; only unknown entries = unset), and `WithMetricExporters` also
    wins for metrics. `WithMetricExporters("logging")` now **fails `Setup`**:
    use `"console"` (`logging` stays a warned alias in the `OTEL_*_EXPORTER`
    variables only). `WithDisabledSignals` entries are trimmed, lowercased
    and de-duplicated (`" Traces "` used to validate and disable nothing).
    `WithExportInterval` outside [1, 2 147 483 647] ms fails `Setup`, and an
    `OTEL_METRIC_EXPORT_INTERVAL` above 2 147 483 647 is clamped with a
    warning (beyond int64 it used to fall back to 30 000). `OTEL_CONFIG_FILE`
    and `OTEL_EXPERIMENTAL_CONFIG_FILE` are not supported: they are now
    warned once and ignored. Env values echoed in warnings are cut to 64
    characters; `OTEL_SDK_DISABLED=true` logs one INFO line.
22. **BREAKING — ASCII-only case folding (design D1 row "ASCII case
    folding" of 2026-10-30, A20).** Env enum values (sampler and exporter
    names, propagators, OTLP protocol, compression, booleans, known
    environments) are compared ASCII case-insensitively. A non-ASCII
    look-alike such as `PARENTBASED_TRACEİDRATIO` (U+0130), which
    `strings.ToLower` used to accept silently, now warns and falls back to
    the default: spell these values in ASCII.
23. **BREAKING — Prometheus fallback rulings (design D1 rows of 2026-11-02,
    A21).** `OTEL_HELPER_DISABLED_METRICS` / `WithDisabledMetrics` patterns
    are no longer `path.Match`: `*` matches any run of characters (`/`
    included), `?` one character and every other character is literal — a
    `[...]` class such as `http.[sc]*` now matches nothing; rewrite it as one
    pattern per alternative (`http.s*,http.c*`). Code patterns are trimmed and
    blank ones ignored, like env items. `OTEL_HELPER_METRICS_PORT` must be
    ASCII digits with an optional `+` (`-0` now warns and uses 9464). The
    standalone listener answers only `GET`/`HEAD /metrics`: other methods get
    405 (`MetricsHandler()` on your own mux is unchanged). *Amended
    (B7/A21 fix round):* the method is checked by a wrapper, not a
    `GET /metrics` pattern, so `GODEBUG=httpmuxgo121=1` keeps the behavior.
    Known Go differences, unchanged: names drop a unit word, `total` or
    `ratio` found inside the name (`req.total.count` → `req_count_total`;
    Python and Node.js write `req_total_count_total`), and a data-point
    attribute named `otel.scope.name` fails the scrape.
24. **BREAKING (narrow) — stdout log fallback reserved keys (design D1 row
    "Stdout fallback fields" of 2026-11-02, A23).** With no logs exporter,
    a top-level attribute named `time`, `level` or `msg` (record or `With`)
    is no longer written as a second key of the JSON line — it is dropped
    (slog wrote `{"msg":"m","msg":"dup"}`, which pipelines read as either
    value); an error under one of those keys becomes `exception` like any
    other error. A top-level `logger` attribute is written once as the
    line's `logger` field, before the record's own attributes (after any `With`
    attributes, which slog writes first), the last one winning (a record
    attribute over a `With` one). Inside a `WithGroup` nothing changes. If a
    dashboard or pipeline read such an attribute from Go's stdout lines,
    rename it (e.g. `msg` → `message_detail`).

25. **BREAKING (narrow) — `OTEL_SEMCONV_STABILITY_OPT_IN` tokens (A25).**
    Only the contract trim set is trimmed and only A–Z fold, so a token
    padded with a non-breaking space or other Unicode whitespace is no longer
    read as `database`: write the value in plain ASCII.

26. **BREAKING (narrow) — Redis error status (A26).** A failed Redis command
    span from `ext/otelredis` keeps status Error but no longer carries the
    server's error text as its status description (it could quote a command
    argument: `ERR unknown command 'X', with args beginning with: '<arg>'`).
    Alerts or queries that matched on that text must use the status code;
    the text is still in the span's `exception` event.
27. **BREAKING (narrow) — AWS error status (A27).** A failed AWS SDK call
    span from `ext/otelaws` keeps status Error but no longer carries
    `err.Error()` as its status description (an AWS error message can quote
    request values), and `error.type` is now the AWS error code (`NoSuchKey`,
    `AccessDenied`, `ValidationException`; `_OTHER` when there is none)
    instead of the Go error type (the modeled type name, e.g.
    `QueueDoesNotExist`, when the code is a dotted query code; a transport
    error without an AWS error is `_OTHER`). Alerts or queries that matched on
    the description or the old `error.type` values must use the status code
    and the AWS codes. Spans no longer carry `aws.s3.key`,
    `aws.s3.copy_source` or `aws.s3.delete`.
28. **BREAKING (narrow) — URL query redaction (A28).** Client spans of
    `NewHTTPTransport` write the values of `sig`, `Signature`,
    `AWSAccessKeyId`, `X-Goog-Signature`, `X-Amz-Signature`,
    `X-Amz-Credential` and `X-Amz-Security-Token` as `REDACTED` in
    `url.full` (a presigned S3 URL kept its credential, signature and session
    token). Queries on those values in `url.full` no longer match.
29. **BREAKING (narrow) — Redis span names and AWS attribute values (A30).**
    `ext/otelredis` spans are named as in Python and Node.js: the command
    uppercased (`set` → `SET`, `cluster info` → `CLUSTER INFO`), a pipeline
    by its command names uppercased (`redis.pipeline set get` → `SET GET`),
    the dial span `connect` (was `redis.dial`); `db.operation.name` keeps
    go-redis's lower-case value. `ext/otelaws` SNS spans carry
    `messaging.system="aws.sns"` (was `aws_sns`), SQS spans no longer carry
    the queue URL as `server.address`, every AWS span carries
    `server.address`/`server.port` of the request, and DynamoDB spans add the
    legacy `db.system="dynamodb"` next to `db.system.name="aws.dynamodb"`
    unless `OTEL_SEMCONV_STABILITY_OPT_IN` holds `database` without
    `database/dup`. URL query redaction also covers `access_token`,
    `X-Goog-Credential` and `GoogleAccessId`. Update span-name queries,
    dashboards and alerts on those names and values.
30. **BREAKING — HTTP opt-in metrics and AWS RPC keys (A30, owner rulings
    of 2026-11-06).** `NewHTTPHandler` / `NewHTTPTransport` record only
    `http.server.request.duration` and `http.client.request.duration` by
    default: the body-size histograms (`http.server.request.body.size`,
    `http.server.response.body.size`, `http.client.request.body.size`) are
    gone until you set `OTEL_HELPER_HTTP_OPT_IN_METRICS=true` or
    `WithHTTPOptInMetrics(true)`. `ext/otelaws` spans carry the **legacy**
    RPC keys by default — `rpc.system="aws-api"`, `rpc.service="SQS"`,
    `rpc.method="SendMessage"` — instead of the 0.3.0 release candidates'
    `rpc.system.name` and `rpc.method="SQS/SendMessage"`; set
    `OTEL_SEMCONV_STABILITY_OPT_IN=rpc` to keep the current keys, or `rpc/dup`
    for both (`rpc.method` then holds `SQS/SendMessage`); `rpc/dup` also
    switches otelgrpc to dup, doubling the RPC metric series (`rpc` is
    harmless: otelgrpc's default is already the new mode).
    `messaging.operation.name` on SQS and SNS spans is the AWS operation
    (`Publish`, `SendMessage`; was `publish_input` on SNS, absent on SQS).
    Span names stay `<Service>.<Operation>`; SQS/SNS send and publish spans
    become PRODUCER and SQS receive spans CONSUMER (they were CLIENT); other
    calls stay CLIENT.
    **Trace-derived telemetry (Go):** SQS/SNS service-graph edges change with
    the kinds: a root SQS receive — one with no parent span — becomes a server-side edge
    that expires as `client="user"`, `connection_type=virtual_node`: Go and
    Python gain these edges on upgrade. The edge counts polls, empty ones
    included, and its latency includes the long-poll wait; a receive with a
    parent span adds none; the DynamoDB node moves from
    `server="aws.dynamodb"` to `server="dynamodb.<region>.amazonaws.com"`
    (`server.address` outranks the db name), and in the Collector connector
    from `aws.dynamodb` to `dynamodb` (the new legacy `db.system`); other AWS
    nodes appear by host too. Spanmetrics series change with `span_kind` and
    with the Redis `span_name` values. Collector `filter` / tail-sampling rules
    and TraceQL on the old Redis names or `kind = client` for those calls stop
    matching. Alerts, recording rules and KEDA or HPA triggers on the removed
    body-size series go quiet without an error unless they use `absent()`.
    Check rules keyed on `span_kind`, `connection_type`, `server`,
    `client="user"` or span names.
31. **BREAKING (narrow) — OTLP redirects are refused (A31, added
    2026-11-18).** An OTLP/HTTP endpoint behind a redirect (HTTP→HTTPS, a path
    rewrite, a load balancer answering 301/302/307/308) now drops that signal:
    the export fails, is not retried, and the helper writes one ERROR per
    signal and status code (`redirects are not followed … signal=<signal>
    status=<code>`). 0.2.x followed it (see the Go entry below). Configure the
    final endpoint URL (scheme, host, port and path).

### Migration guide 0.2 → 0.3 — Python

**First: the package name changed** ([ADR-011](https://github.com/StaffOps/otel-libs/blob/main/specs/decisions/ADR-011-owner-prefixed-package-names.md)).

| | 0.2.x and 0.3.0rc2 | 0.3.0rc3 and later |
|---|---|---|
| Install (distribution) name | `otel-helper` | `staffops-otel-helper` (extras `aws`, `redis`, `sql`, `all` unchanged) |
| Wheel file | `otel_helper-<v>-py3-none-any.whl` | `staffops_otel_helper-<v>-py3-none-any.whl` |
| Import | `import otel_helper` | `import staffops_otel_helper` (also `staffops_otel_helper.ext.*`, `.metrics`, `.config`, …) |
| Helper loggers | `otel_helper.*` | `staffops_otel_helper.*` |

- **Never have both distributions installed.** pip treats `otel-helper` and
  `staffops-otel-helper` as different projects, and both ship an
  `otel_helper/` directory: installing the new one over the old one makes the
  old wheel's files and the compatibility module overwrite each other, and a
  later `pip uninstall otel-helper` deletes the shim. Order: `pip uninstall -y
  otel-helper`, then install `staffops-otel-helper`. If both were already
  installed, uninstall both and reinstall the new one
  (`pip install --force-reinstall <wheel>`). In a lockfile or
  `requirements.txt`, replace the `otel-helper @ …` line — never add a second one.
- Update `requirements.txt` URL pins (name before `@` and the wheel file name),
  then `import` statements — e.g. `perl -pi -e 's/\botel_helper\b/staffops_otel_helper/g' $(git ls-files '*.py')`
  (covers `from otel_helper...` / `otel_helper.ext...`; BSD `sed` has no `\b`,
  so don't use `sed` on macOS for this), and isort `force_to_top` if you set it.
- **`import otel_helper` keeps working during 0.3.x**: the wheel ships a
  compatibility module that re-exports the public API — the same objects, and
  `otel_helper.<sub>` resolves to the same module as
  `staffops_otel_helper.<sub>` — and emits one `DeprecationWarning` naming the
  new import. It is **removed in 1.0**.
- **Logger names are not aliased.** Logging config, filters or alerts keyed on
  `otel_helper` / `otel_helper.*` must move to `staffops_otel_helper.*`.
- Environment variables (`OTEL_HELPER_*`) and the instrumentation scope name
  (`otel-helper`, shared with Go) do not change. The plain-text body of the
  503 that `metrics_app()` returns before setup / after shutdown now starts
  with `staffops_otel_helper:` instead of `otel_helper:` (status unchanged).

Dependencies and API:

1. **Lockstep bounds:** `opentelemetry-api/sdk/exporter-otlp` `>=1.42,<1.46`,
   contrib `>=0.63b0,<0.67b0`; resolve your app's OpenTelemetry pins inside
   that window. **Pin SQLAlchemy `<2.1`** (no supported contrib release yet;
   the helper warns when an instrumentor refuses the installed version).
2. **Removed:** `TelemetryOptions.resolve_insecure()`,
   `otel_helper.tracing.HEALTH_PATHS` / `otel_helper.instrumentation.HEALTH_PATHS`
   (use `staffops_otel_helper.DEFAULT_HEALTH_PATHS`).
3. **`TelemetryOptions` after setup:** `service_name` may be `None`;
   `environment` may be `None` or a plain `str` (values outside
   LOCAL/DEV/HML/PRD) — don't assume `options.environment.value`.
   `debug_level`, `extra_instrumentation`, `sample_ratio`, `disabled_signals`,
   `disabled_metrics`, `prometheus_metrics_port`, `export_interval_ms` and
   `metric_exporters` default to `None` and keep **only the value set in
   code**: read the effective value (code > env > default) from
   `options.resolved` (e.g. `options.resolved.sample_ratio`), not from the
   field. Any value set in code wins over the env, also one equal to the
   default (`sample_ratio=1.0`, `debug_level=False`, `disabled_metrics=[]`).
   **Stricter types:** `disabled_signals` / `disabled_metrics` must be a list
   or tuple of strings and `debug_level` a bool or int — a string such as
   `debug_level="false"` (which used to mean *true*) now raises `ValueError`.
4. **A second `setup_telemetry()`** returns the first resolved options and
   ignores its argument. Call it once per worker (gunicorn `post_fork`), not in
   the preloaded module.
5. **`otel_endpoint` in code** always gets `/v1/<signal>` appended for
   `http/protobuf`; a value already ending in `/v1/traces` must move to the new
   `traces_endpoint` (also `metrics_endpoint`, `logs_endpoint`, used verbatim).
6. **`staffops_otel_helper.ext.instrument_sql()` / `instrument_redis()` /
   `instrument_aws()`** return `True`/`False`; call them **before**
   `setup_telemetry()` and stop relying on `OTEL_HELPER_EXTRA_INSTRUMENTATION`
   (deprecated, warned) or its implicit `SQL` default.
7. **Import order:** when `OTEL_PROPAGATORS` may contain values other than
   `tracecontext`, `baggage`, `none`, import `staffops_otel_helper` before any
   `opentelemetry.*` module (isort sorts `opentelemetry` first — mark the import
   `# isort: skip`).

Configuration:

8. **Identity:** as Go (item 5 above) — `OTEL_SERVICE_NAME` and
   `OTEL_RESOURCE_ATTRIBUTES=deployment.environment.name=<env>`; no
   `my-service` / `LOCAL` default; unset environment → INFO.
9. **Timeouts are milliseconds:** `OTEL_EXPORTER_OTLP[_<SIGNAL>]_TIMEOUT=10`
   now means 10 ms (warned as "looks like seconds") — use `10000`.
   **gzip is now the default compression for every signal** (0.2 never set
   compression, so exports were uncompressed); set
   `OTEL_EXPORTER_OTLP_COMPRESSION=none` (or the per-signal variable) to opt out.
10. **TLS follows the scheme** (`INSECURE` only for schemeless endpoints; a
    non-`true` value is false and warned):

    | Endpoint | `OTEL_EXPORTER_OTLP_INSECURE` | 0.2.0 | 0.3.0 |
    |---|---|---|---|
    | `https://c:4317` | `true` | plaintext | TLS, warned |
    | `http://c:4317` | `false` | TLS | plaintext, warned |
    | `http://c:4317` | `yes` | TLS | plaintext (`yes` = false, warned) |
    | `c:4317` | `true` | plaintext | plaintext (`http://`) |
    | `c:4317` | _(unset)_ | TLS | TLS (`https://`) |

11. **Endpoints:** absolute env URLs are left to the SDK — path prefixes kept,
    HTTP without a port → 443/80, IPv6 literals work, except zone ids, which
    are invalid (item 20), per-signal variables
    honored (per-signal endpoints are used as-is). Credentials and header rules
    are the same as Go (item 8 above).
12. **Sampler is ParentBased:** a child of a remote `traceparent` with
    `sampled=0` is no longer recorded; `sample_ratio < 1` and
    `OTEL_HELPER_SAMPLE_RATIO` (deprecated) build
    `ParentBased(TraceIdRatioBased(x))`.
13. **Deprecated, warned once:** same list as Go item 10, plus
    `OTEL_HELPER_EXTRA_INSTRUMENTATION`.

Telemetry and runtime:

14. **HTTP metrics use the stable semconv:** `http.server.duration` (ms) →
    `http.server.request.duration` (s, `http.request.method`, `http.route`),
    same for the client; `OTEL_SEMCONV_STABILITY_OPT_IN=http/dup` emits both
    while you migrate. SQLAlchemy spans carry `db.system.name` and `db.system`.
15. **Health requests** are not traced but are now **counted** in
    `http_server_request_duration_seconds`; exclude probe routes in SLIs.
    Client-side exclusion is exact (`/users/ping` is traced again).
16. **`/metrics` serves only OTel series** (dedicated registry: no `process_*`,
    `python_*`, nor metrics registered on `prometheus_client.REGISTRY`);
    `metrics_app()` served from the app answers 503 before setup and after
    shutdown; register it on the exact path with
    `app.add_route("/metrics", metrics_app())` (`app.mount` redirects
    `/metrics` to `/metrics/`).
17. **Logging:** no OTel log handler without a logs exporter (stdout JSON
    fallback instead); root level is only set when root is untouched;
    `code.*` attributes are off unless `OTEL_PYTHON_LOG_CODE_ATTRIBUTES=true`;
    a second OTel `LoggingHandler` (`opentelemetry-instrument`) is removed —
    set `OTEL_PYTHON_LOG_AUTO_INSTRUMENTATION=false`.
18. **Shutdown:** call `shutdown_telemetry()` from your SIGTERM handler or the
    server's shutdown hook — Python skips `atexit` on an unhandled SIGTERM.
    Traces and metrics cannot be re-enabled by a setup after shutdown in the
    same process (API limitation).
19. **BREAKING — resource (design D1 rows of 2026-10-29, A16):** the helper
    builds the resource itself instead of `Resource.create()`, so
    `OTEL_EXPERIMENTAL_RESOURCE_DETECTORS` (`process`, `os`, `host`, contrib
    detectors) is **ignored** and warned once — add those attributes in the
    Collector (`resourcedetection`, `k8sattributes`); on SDK ≥ 1.45 the SDK's
    after-fork refresh no longer re-adds them either. `telemetry.sdk.*` set in
    `OTEL_RESOURCE_ATTRIBUTES` or `resource_attributes` are ignored (the SDK's
    values win; a code value warns once), the resource declares the schema URL
    `https://opentelemetry.io/schemas/1.43.0`, and the default service name is
    `unknown_service:<interpreter>` on every SDK version (1.42–1.44 had no
    suffix). A blank `service.name`, `deployment.environment.name` or
    `service.instance.id` now means "not provided", and `service_name=` /
    `environment=` beat the same key in `resource_attributes` on the wire.
    `resource_attributes` with an empty or non-string key, or a non-string
    `service.name` / `deployment.environment.name` / `service.instance.id`,
    now **raises `ValueError`**. An explicit `service.instance.id` now
    survives a fork on SDK ≥ 1.45 (the SDK replaced it before). The identity
    and parse warnings are written once per process (they were once per
    options object).
20. **BREAKING — endpoint hosts, ports and paths (design D1 rows of
    2026-10-29, A17).** Write the host as a canonical dotted quad or a DNS
    name: `127.1`, `0x7f.0.0.1`, `2130706433`, `01.2.3.4` and `1.2.3.256` are
    now **invalid** (env: warned as `<unparseable URL>`, the next endpoint
    applies; code: ``ValueError``). Port `0` is invalid. An invalid `%` escape in an
    http/protobuf path (`/%zz`) is invalid. Hosts are lowercased and non-ASCII
    hosts punycoded (UTS #46 non-transitional: `straße.de` →
    `xn--strae-oqa.de`). **Kubernetes:** a namespace made only of digits makes a
    short name end in a number — `collector.2024` is invalid; use the FQDN
    (`collector.2024.svc.cluster.local`) or `collector.2024.svc`. With an `@`
    in the path or query, diagnostics show only `<scheme>://`. IPv6 zone ids (`[fe80::1%eth0]`)
    are invalid too (they used to work over gRPC).
21. **BREAKING — export deadline, TLS files, header bytes (design D1 rows of
    2026-10-29, A18).** `OTEL_METRIC_EXPORT_TIMEOUT` is no longer honored by
    the periodic reader, and `OTEL_BSP_EXPORT_TIMEOUT` /
    `OTEL_BLRP_EXPORT_TIMEOUT` (which the SDK never used) now warn: set
    `OTEL_EXPORTER_OTLP_TIMEOUT` / `OTEL_EXPORTER_OTLP_<SIGNAL>_TIMEOUT`, which
    is now always the deadline of the exporter and the metric reader (10 s by
    default; the reader used 30 s; the 1.4x batch processors ignore any
    timeout). `export_timeout_ms`
    above 86 400 000 **raises `ValueError`**. The helper reads the TLS files
    itself (each per-signal, then generic) and passes them explicitly: a
    per-signal CA that cannot be used falls back to the generic one (traces
    used to fail), and an incomplete or rejected client pair warns and uses
    server authentication instead of aborting the process. A decoded header
    value that is not printable ASCII is skipped with a warning; `-bin` gRPC
    header keys now work (their value is sent as bytes). A value-length limit
    of `0` warns and the next level applies (per-signal, then generic, then no
    limit). `OTEL_BSP_MAX_EXPORT_BATCH_SIZE` above `OTEL_BSP_MAX_QUEUE_SIZE`
    (and the `OTEL_BLRP_*` pair) warns naming both and uses the queue size
    instead of failing setup.

22. **BREAKING — interval grammar and bound (design D1 rows of 2026-10-29,
    A19).** `OTEL_METRIC_EXPORT_INTERVAL` must be ASCII digits with an
    optional `+`: `5_000` and non-ASCII digits, which `int()` accepted, now
    warn and use 30 000; a value above 2 147 483 647 is clamped with a
    warning; any number of digits is accepted (it used to fall back to
    30 000). `export_interval_ms` above 2 147 483 647
    **raises `ValueError`**. Unknown `OTEL_HELPER_DISABLED_SIGNALS` entries
    now warn (they were dropped silently). A standard `OTEL_<SIGNAL>_EXPORTER`
    now wins over `OTEL_HELPER_DISABLED_SIGNALS` only when it holds a valid
    entry (`OTEL_TRACES_EXPORTER=bogus` no longer re-enables traces), and
    `metric_exporters` wins for metrics. `metric_exporters` and
    `disabled_signals` are de-duplicated after normalization:
    `["none", "none"]` disables metrics instead of raising.
    `OTEL_CONFIG_FILE` and `OTEL_EXPERIMENTAL_CONFIG_FILE` are not supported:
    they are now warned once and ignored. Env values echoed in warnings are
    cut to 64 characters. `options.resolved.metric_exporters` is the
    configured list, not the effective one (see the HOW-TO).

23. **BREAKING — Prometheus fallback rulings (design D1 rows of 2026-11-02,
    A21).** Gauges in unit `1` scrape with the `_ratio` suffix, as Go writes
    them (`system_cpu_utilization` → `system_cpu_utilization_ratio`; an
    UpDownCounter in `1` keeps its name): update dashboards and alerts that
    read such Gauges from `/metrics` (OTLP is unchanged). The standalone
    listener is now the helper's own server, not `prometheus_client`'s
    `start_http_server`: it binds dual-stack (`[::]`, IPv4 fallback) and
    serves only `GET`/`HEAD /metrics` — scrape configs pointing at another
    path (`/`) get 404 and must use `/metrics`; other methods get 405.
    `OTEL_HELPER_DISABLED_METRICS` / `disabled_metrics` patterns: `[` is
    literal (no classes), and a pattern with an upper-case letter matches
    nothing (the SDK lower-cases instrument names and patterns are
    case-sensitive): use lower-case patterns. Code items are trimmed, blanks
    ignored. `OTEL_HELPER_METRICS_PORT` must be ASCII digits with an
    optional `+`: `9_464`, `-0` and non-ASCII digits, which `int()`
    accepted, now warn and use 9464. *Amended (B7/A21 fix round):* attribute
    keys that collide once sanitized (`a.b` and `a_b`) now become one label
    with the values sorted and joined by `;` (`a_b="x;y"`, as Go), on
    series and on `target_info` — it used to keep only the last value; every
    method reaches the path check (TRACE/PROPFIND: 405 on `/metrics`, 404
    elsewhere, no more 501); idle connections are closed after 10 s; a failed
    collection answers 500 and is logged; no standalone listener runs when
    another MeterProvider was installed first (the mounted `metrics_app()`
    answers 503); an upper-case disabled-metric pattern is warned once.
24. **BREAKING — stdout log fallback time in UTC (design D1 row "Stdout
    fallback time zone" of 2026-11-02, A23).** With no logs exporter, the
    JSON lines on stdout carry `time` in **UTC with `Z`** whatever the
    process zone, as Go and Node.js write it. Before, a process with `TZ`
    set (or a host zone other than UTC) wrote local time with its offset
    (`2026-11-02T18:00:00.000-03:00`, now `2026-11-02T21:00:00.000Z`).
    Containers in UTC see no change. If a log pipeline parses `time` with a
    fixed offset layout or relies on local time, switch it to RFC 3339 in UTC.
    Non-finite float extras (`NaN`, `inf`) are now written as the strings
    `"nan"`, `"inf"`, `"-inf"`; before, the line held a bare `NaN`, which
    strict JSON parsers reject. The line uses compact separators
    (`{"time":"…","level":"INFO",…}`, no space after `:` and `,`), as Go
    and Node.js: a parser is unaffected, a grep or regex that expects
    `"level": "ERROR"` must drop the space (or allow both: `"level": ?"ERROR"`).

25. **BREAKING (narrow) — SQLAlchemy spans (A25).** A failed statement's span
    keeps status ERROR but no longer carries the database error text as
    its status description; alerts or queries that matched on that text must
    use the status code (the statement text is still recorded).
    `OTEL_SEMCONV_STABILITY_OPT_IN=http` (or an empty value) now emits
    `db.system.name` as well as `db.system`; to keep only the new keys, set
    `database` without `/dup`.

26. **BREAKING (narrow) — Redis spans (A26).** A failed Redis command's span
    (`instrument_redis()` or the deprecated `REDIS` flag of
    `setup_telemetry()`) keeps status ERROR but no longer carries
    `"<ExceptionType>: <server text>"` as its status description (it could
    quote a command argument). Match on the status code; the text is still in
    the `exception` event. If other code instruments Redis before the helper,
    that instrumentation is kept and a warning says failed commands may carry
    the text.
27. **BREAKING (narrow) — AWS spans (A27).** A failed botocore call's span
    (`instrument_aws()` or the deprecated `AWS` flag of `setup_telemetry()`)
    keeps status ERROR but no longer carries the error text as its status
    description (it could quote request values); `error.type` is the AWS
    error code (`NoSuchKey`, `AccessDenied`; `QueueDoesNotExist` for an SQS
    query-compatible code, `NotFound` for a body-less 404; a transport error
    without an AWS error gives its class name) or `_OTHER`. DynamoDB spans no
    longer carry `aws.dynamodb.item_collection_metrics` (it held the
    partition-key value). The text is still in the `exception` event. If other
    code instruments botocore before the helper, that instrumentation is kept
    and a warning says failed calls may carry the text.
28. **BREAKING (narrow) — URL query redaction (A28).** Every span the helper's
    TracerProvider starts writes the values of `sig`, `Signature`,
    `AWSAccessKeyId`, `X-Goog-Signature`, `X-Amz-Signature`,
    `X-Amz-Credential` and `X-Amz-Security-Token` as `REDACTED` in `url.full`,
    `http.url`, `http.target` and the server `url.query` (contrib redacted
    four names in client URLs and none in `url.query`).
29. **BREAKING (narrow) — gRPC span names, Redis and AWS attributes (A30).**
    gRPC client and server spans are named `pkg.Svc/Method` (semconv, as Go
    and Node.js) instead of contrib's `/pkg.Svc/Method`; the `rpc.*`
    attributes are unchanged. Redis command spans carry `db.operation.name`
    (`SET`; none on pipeline spans). botocore SQS spans carry
    `messaging.system="aws_sqs"` (was `aws.sqs`), and DynamoDB spans add
    `db.system.name="aws.dynamodb"` next to `db.system="dynamodb"` (the legacy
    key is dropped when `OTEL_SEMCONV_STABILITY_OPT_IN` holds `database`
    without `database/dup`). URL query redaction also covers `access_token`,
    `X-Goog-Credential` and `GoogleAccessId`. Update span-name queries and
    dashboards that match the leading `/`, and queries on `aws.sqs`.
30. **BREAKING — HTTP opt-in metrics and AWS spans (A30, owner rulings of
    2026-11-06).** Only `http.server.request.duration` and
    `http.client.request.duration` are recorded by default: contrib's
    `http.server.active_requests` and the HTTP body-size histograms (both
    semconv generations) are dropped until you set
    `OTEL_HELPER_HTTP_OPT_IN_METRICS=true` or
    `TelemetryOptions(http_opt_in_metrics=True)`. Every botocore call span is
    named `<Service>.<Operation>` (an SNS publish was `<topic> send`); SQS
    send spans become PRODUCER and receive spans CONSUMER (contrib's were
    CLIENT), SNS publishes stay PRODUCER, other calls CLIENT; SQS and SNS
    spans carry `messaging.operation.name` = the AWS operation.
    The RPC keys stay the legacy `rpc.*` unless `OTEL_SEMCONV_STABILITY_OPT_IN`
    holds `rpc` (`rpc.system.name`, `rpc.method="<Service>/<Operation>"`) or
    `rpc/dup` (both): set `http,rpc` / `http,rpc/dup`, because a value
    without `http` moves contrib to the old HTTP conventions. A portless
    `http://` endpoint records `server.port=80` (was 443); an out-of-range
    port records none.
    **Trace-derived telemetry (Python):** SQS service-graph edges change with
    the kinds: a root SQS receive — one with no parent span — becomes a server-side edge
    that expires as `client="user"`, `connection_type=virtual_node`: Go and
    Python gain these edges on upgrade. The edge counts polls, empty ones
    included, and its latency includes the long-poll wait; a receive with a
    parent span adds none. TraceQL `kind = client` on SQS spans stops matching. Spanmetrics series change with
    the gRPC names (`/pkg.Svc/Method` → `pkg.Svc/Method`), the SNS name
    (`<topic> send` → `SNS.Publish`) and `span_kind`. Collector `filter` /
    tail-sampling rules and TraceQL on `/grpc.health.v1.Health/Check`, other
    leading-`/` names or `<topic> send` stop matching. Alerts, recording rules
    and KEDA or HPA triggers on `http_server_active_requests` and the
    body-size series go quiet without an error unless they use `absent()`:
    move them to `http_server_request_duration_seconds_count`, or set the
    switch. Check rules keyed on `span_kind`, `connection_type`, `server`,
    `client="user"` or span names.
31. **BREAKING (narrow) — OTLP redirects are refused (A31, added
    2026-11-18).** An OTLP/HTTP endpoint behind a redirect (HTTP→HTTPS, a path
    rewrite, a load balancer answering 301/302/307/308) now drops that signal:
    the export fails (FAILURE to the processor, the SDK's own export error per
    batch), is not retried, and the helper writes one ERROR per signal and
    status code (`redirects are not followed … signal=<signal>
    status=<code>`). With exporter 1.42, 0.2.x followed it (see the Python
    entry below). Configure the final endpoint URL (scheme, host, port and
    path).

### Migration guide 0.2 → 0.3 — .NET (in progress, Phase C)

#### C0 — `net10.0` only (task C0, ADR-009, 2026-12-01; for apps still on .NET 8)

This is the section that the status note below and `dotnet/README.md`
announce.

- **BREAKING: the five `StaffOps.OtelHelper*` packages ship `lib/net10.0/`
  only.** A `net8.0` or `net9.0` project fails restore with `NU1202`.
  - Stay on `0.2.1` (net8.0 and net10.0 assets) or the published
    `0.3.0-rc.3` (net8.0; earlier rcs too) until the app targets `net10.0`.
  - The next .NET rc must bump the version (rc.4): a local pack of this tree
    at `0.3.0-rc.3` would collide with the published net8.0 package in a
    NuGet cache.
  - `DOTNET_ROLL_FORWARD` is no longer needed.
- **When you move:**
  - target `net10.0`;
  - use an `aspnet:10.0` / `sdk:10.0` image;
  - pin `Microsoft.Extensions.*` at 10.x. With 8.x, OpenTelemetry 1.20.1 on
    net10.0 fails restore with `NU1605`.
- **Telemetry the .NET 10 runtime changes**, measured in C0 with the same app
  on runtime 8.0.34 and on 10.0.15:
  - **Runtime metrics** move from meter `OpenTelemetry.Instrumentation.Runtime`
    (`process_runtime_dotnet_*`) to meter `System.Runtime` (`dotnet_*`).
    Update dashboards and alerts:

    | Before (`process_runtime_dotnet_*`) | After |
    |---|---|
    | `assemblies_count` | `dotnet_assembly_count` |
    | `exceptions_count_total` | `dotnet_exceptions_total` (adds label `error_type`) |
    | `gc_allocations_size_bytes_total` | `dotnet_gc_heap_total_allocated_bytes_total` |
    | `gc_collections_count_total{generation}` | `dotnet_gc_collections_total{gc_heap_generation}` |
    | `gc_committed_memory_size_bytes` | `dotnet_gc_last_collection_memory_committed_size_bytes` |
    | `gc_duration_nanoseconds_total` | `dotnet_gc_pause_time_seconds_total` (ns → s) |
    | `gc_heap_fragmentation_size_bytes{generation}` | `dotnet_gc_last_collection_heap_fragmentation_size_bytes{gc_heap_generation}` |
    | `gc_heap_size_bytes{generation}` | `dotnet_gc_last_collection_heap_size_bytes{gc_heap_generation}` |
    | `gc_objects_size_bytes` | none |
    | `jit_compilation_time_nanoseconds_total` | `dotnet_jit_compilation_time_seconds_total` (ns → s) |
    | `jit_il_compiled_size_bytes_total` | `dotnet_jit_compiled_il_size_bytes_total` |
    | `jit_methods_compiled_count_total` | `dotnet_jit_compiled_methods_total` |
    | `monitor_lock_contention_count_total` | `dotnet_monitor_lock_contentions_total` |
    | `thread_pool_completed_items_count_total` | `dotnet_thread_pool_work_item_count_total` |
    | `thread_pool_queue_length` (gauge) | `dotnet_thread_pool_queue_length_total` (exposed as a counter) |
    | `thread_pool_threads_count` (gauge) | `dotnet_thread_pool_thread_count_total` (exposed as a counter) |
    | `timer_count` | `dotnet_timer_count` |
    | (new) | `dotnet_process_cpu_count`, `dotnet_process_cpu_time_seconds_total{cpu_mode}`, `dotnet_process_memory_working_set_bytes` |

    The thread-pool queue length and thread count change from gauges to
    `_total` series. Check queries that use them as gauges.
  - **HttpClient `url.full`:** the query is written as `?*` (was
    `?key=Redacted`). The server `url.query` stays `key=Redacted`.
  - **ASP.NET Core 10** adds the `Microsoft.AspNetCore.MemoryPool` meters (and
    the Authorization, Authentication, Identity and Blazor meters where used).
  - Span names and kinds, `error.type`, exception events and the HTTP metric
    names and label sets are unchanged.
- **Profiling:** `StaffOps.OtelHelper.Profiling` is not measured on .NET 10.
  Profiling is out of scope for 0.3.0 in every language (owner, 2026-12-01).
- **Library change:** the mTLS client certificate is re-imported with
  `X509CertificateLoader.LoadPkcs12`, because the old constructor is
  `SYSLIB0057` on net10.0. Behavior is unchanged; this was checked with a real
  mutual-TLS handshake.
- **Tests and CI:** CI tests only `10.0.x`; the 8.0.x leg is gone. Compose,
  the example and the smoke images use pinned `sdk:10.0` / `aspnet:10.0`.

.NET `0.3.0` is not released; this guide grows with each Phase C task
([`specs/dotnet-otel-helper/`](https://github.com/StaffOps/otel-libs/tree/main/specs/dotnet-otel-helper)).
It has two parts, API and telemetry (requirement DN4). The telemetry part
starts when the first behavior task lands; the rename below changes no
emitted telemetry.

> **Status 2026-11-12 (task C18).** The guide is complete for tasks C1–C17 —
> the content of the release candidate `0.3.0-rc.1` — so "in progress" in the
> heading and "grows with each Phase C task" above are superseded; task C0
> (`net10.0` only, after the soak) adds its own section. Read **API item 2**
> (unkeyed `ActivitySource` injection) first: it compiles and silently changes
> where custom spans go. Items 19 and 20 of the API part and item 30 of the
> telemetry part were added by C18 from the design's "Migration guide inputs";
> items that a later task changed carry a dated note.
>
> **Version 2026-11-12 (task C19).** This guide is the one for
> `StaffOps.OtelHelper*` `0.3.0-rc.1` (tag `dotnet/v0.3.0-rc.1`): the five packed
> projects declare `<Version>0.3.0-rc.1</Version>`. The tag is pushed by the
> owner after the final refutation; until then the packages are not on GitHub
> Packages.
>
> *Update 2026-11-15:* **Tagged as `dotnet/v0.3.0-rc.1` (on the commit that carries this line);
> published by the `publish-dotnet-release` job** (the five
> `StaffOps.OtelHelper*` packages on GitHub Packages).
>
> *Update 2026-11-15:* **`dotnet/v0.3.0-rc.1` was tagged on `bedce89` but not
> published**: its CI run (43756837495) failed in a test on Kestrel 8.0.34's
> rejection of `#` in the request-target, so every publish job was skipped; no
> library change. This guide is the one for **`0.3.0-rc.2`** (tag
> `dotnet/v0.3.0-rc.2`), the first published 0.3 .NET package: the five
> packed projects declare `<Version>0.3.0-rc.2</Version>`.

**API part.**

1. **The packages and the namespace were renamed** ([ADR-011](https://github.com/StaffOps/otel-libs/blob/main/specs/decisions/ADR-011-owner-prefixed-package-names.md), task C2).
   There is no `OtelHelper` 0.3 compatibility package (owner decision O2):
   the `0.2.x` packages stay published under the old IDs, and `0.3.0-rc.1`
   and later exist only under the new ones. The compiler lists every place
   to change.

   | 0.2.x | 0.3 |
   |---|---|
   | `<PackageReference Include="OtelHelper" Version="0.2.*" />` | `<PackageReference Include="StaffOps.OtelHelper" Version="0.3.0-rc.1" />` (exact: a floating `0.3.*` matches no prerelease; use it once stable `0.3.0` is out) |
   | `OtelHelper.AWS`, `OtelHelper.Redis`, `OtelHelper.Sql`, `OtelHelper.Profiling` | `StaffOps.OtelHelper.AWS`, `StaffOps.OtelHelper.Redis`, `StaffOps.OtelHelper.Sql`, `StaffOps.OtelHelper.Profiling` |
   | `using OtelHelper;` (also `OtelHelper.AWS`, `.Redis`, `.Sql`, `.Profiling`, `.Tracing`, `.Metrics`, `.Logging`) | `using StaffOps.OtelHelper;` (and the same sub-namespaces under `StaffOps.OtelHelper`) |
   | fully qualified names `OtelHelper.TelemetryOptions` | `StaffOps.OtelHelper.TelemetryOptions` |
   | `nuget.config` source mapping `OtelHelper`, `OtelHelper.*` | add `StaffOps.OtelHelper`, `StaffOps.OtelHelper.*` ([`CONSUMING.md`](https://github.com/StaffOps/otel-libs/blob/main/CONSUMING.md)) |

   Unchanged: the entry points `AddOtelHelper()`, `AddOtelHelper(Action<TelemetryOptions>)`
   and `AddOtelHelper{Aws,Redis,Sql,Profiling}()`, the type names, and every
   environment variable name. The Profiling package's logger category stays
   `OtelHelper.Profiling` (its prerequisite warning still names it): do not
   rename `Logging:LogLevel` filters for that category.
   *Superseded 2026-11-12 (task C15; note added by C18): the category no
   longer exists — the prerequisite warning is an `otelhelper:` line on
   standard error; see item 18.*

2. **The helper's `ActivitySource` and `Meter` are keyed DI services** (task
   C5, requirement DN5, N1). 0.2.x registered them unkeyed, which replaced the
   `ActivitySource` ASP.NET Core resolves for its server spans (they were
   exported under the service's scope instead of `Microsoft.AspNetCore`). Inject
   them with `[FromKeyedServices(OtelHelperKeys.Instrumentation)] ActivitySource source`
   (and `Meter`), or `GetRequiredKeyedService<ActivitySource>(OtelHelperKeys.Instrumentation)`.
   Unkeyed injection still compiles and gives no error: in a worker it resolves to
   `null`; in a web host an unkeyed `ActivitySource` **silently** resolves to the
   `Microsoft.AspNetCore` source, so custom spans are exported under that scope;
   an unkeyed `Meter` is `null`. Search for `ActivitySource` and `Meter`
   constructor parameters and `GetService<ActivitySource>()`.
3. **`TelemetryOptions` holds only what the application sets** (task C5, design
   D-NET4, requirement DN4). Every option with an environment counterpart is
   nullable, `null` meaning "not set in code"; a value set in code wins over the
   environment whatever it is, including a value equal to the default (0.2.x
   compared with the default, so `ServiceName = "my-service"` or
   `Environment = LOCAL` in code lost to the environment). A blank string counts
   as not set. Reading `IOptions<TelemetryOptions>.Value` no longer gives the
   resolved values (environment, defaults): those are internal now.

   | 0.2.x | 0.3 |
   |---|---|
   | `string ServiceName = "my-service"`, `[Required]` | `string? ServiceName` |
   | `DeploymentEnvironment Environment = LOCAL` (enum `LOCAL/DEV/HML/PRD`) | `string? Environment`, written as is; the enum is removed, constants in `DeploymentEnvironments` (`DeploymentEnvironments.PRD` …) |
   | `static GetDefaultLogLevel(DeploymentEnvironment, bool debugLevel = false)` | `static GetDefaultLogLevel(string? environment, bool debug = false)`; an unknown name gives Information |
   | `string OtelCollectorEndpoint = ""` | `string? OtelCollectorEndpoint`; new `TracesEndpoint`, `MetricsEndpoint`, `LogsEndpoint` (used as written, no `/v1/<signal>` appended) |
   | `bool DebugLevel` | `bool? DebugLevel` |
   | `string ExtraInstrumentation = "SQL"` | `[Obsolete] string? ExtraInstrumentation`: no effect (it never had a production caller), one warning when set |
   | `int ExportTimeoutMs = 10_000` | `int? ExportTimeoutMs`, in [1, 86 400 000] |
   | `Sampler Sampler = new AlwaysOnSampler()` | `Sampler? Sampler`; new `double? SampleRatio` in [0, 1] → `ParentBased(TraceIdRatioBased(ratio))` |
   | `string DisabledSignals = ""`, `DisabledMetrics = ""`, `MetricExporters = ""` | `string?` each |
   | `int? ExportIntervalMs` | `long? ExportIntervalMs`, in [1, 2 147 483 647] (`int` assignments still compile) |
   | `int PrometheusMetricsPort = 9464` | `int? PrometheusMetricsPort`, in [0, 65535] |
   | — | new `bool? Insecure`, `string? Compression` (`gzip`/`none`), `List<string>? HealthPaths`, `List<string> AdditionalMeters`, `bool ForwardSdkDiagnostics = true` |
   | — | new constants `TelemetryOptions.TracesSamplerArgEnvVar` (`OTEL_TRACES_SAMPLER_ARG`) and `TelemetryOptions.PropagatorsEnvVar` (`OTEL_PROPAGATORS`) (task C10) |
   | public `IsSignalEnabled()`, `ResolvedMetricExporters()`, `ResolvedOtlpProtocol()` | removed (they answered from code-only state) |
   | public `TelemetryOptionsValidator` | internal |
   | — | new `IServiceProvider.ForceFlushOtelHelper(int timeoutMilliseconds = Timeout.Infinite)` (`TelemetryFlushExtensions`, task C12): flushes the helper's traces and logs and collects the push metric readers it built, returning their result; `MeterProvider.ForceFlush()` is `false` whenever a pull-only reader (the Prometheus listener in dual mode, a mounted scraping endpoint) is registered. .NET-only (contract D13 note); throws `ObjectDisposedException` on a disposed provider |
4. **Invalid values: environment warns, code fails at start** (task C5, design
   D-NET6). 0.2.x threw `OptionsValidationException` inside the
   `AddOtelHelper()` call for some environment values (`OTEL_METRICS_EXPORTER=console`,
   `OTEL_EXPORTER_OTLP_PROTOCOL=http/json`, an out-of-range
   `OTEL_HELPER_METRICS_PORT`, `otlp` without an endpoint). Now an environment
   value the helper cannot use is warned on standard error (telemetry row 7)
   and replaced by the default; the app starts. The same value set in code
   fails host start (`ValidateOnStart`, not `AddOtelHelper()` any more) with an
   `OptionsValidationException` that names the option (`TelemetryOptions.OtlpProtocol`,
   not `OTEL_EXPORTER_OTLP_PROTOCOL`) and never echoes URL userinfo or a query.
   A test that expected `AddOtelHelper()` to throw now sees the exception at
   `host.StartAsync()` (or at the first `IOptions<TelemetryOptions>.Value`).
   `ServiceName = ""` is no longer an error (blank = not set).
5. **Options bound from `IConfiguration` count as code** (requirement DN4):
   `services.Configure<TelemetryOptions>(configuration.GetSection("Otel"))`
   now beats `OTEL_*` environment variables — the reverse of the usual .NET
   order (environment over `appsettings.json`). Move a value you want the
   deployment to override out of the bound section.
6. **`Configure<TelemetryOptions>` after `AddOtelHelper()` is honored** (N4):
   0.2.x resolved the options inside `AddOtelHelper()`, so a later
   `Configure` changed `IOptions` but not the pipeline. Now every value,
   including whether the Prometheus listener binds, follows the final options.
7. **Smaller changes in code options:** a code `PrometheusMetricsPort` beats
   `OTEL_HELPER_METRICS_PORT` (N8; 0.2.x let the variable win); `ExportIntervalMs`
   is `long?`, but `OTEL_METRIC_EXPORT_INTERVAL` is still read as an `int` until
   task C9 (a larger value is ignored); a schemeless
   code endpoint (`collector:4317`) is resolved like the environment value
   (`https://`, or `http://` with `Insecure`), not taken as a URL with scheme
   `collector` (N10); a code `Sampler = new AlwaysOnSampler()` now beats
   `OTEL_TRACES_SAMPLER` (0.2.x let the variable win while the code sampler
   stayed `AlwaysOnSampler`); a second `AddOtelHelper()` call still changes
   nothing and now warns once.
8. **Code `ResourceAttributes` are validated, and the identity options follow
   the contract** (task C6, contract A16). An empty or whitespace-only key, a
   `null` value or a value the SDK `Resource` cannot hold (anything but a
   string, bool, number or an array of them) fails host start naming
   `TelemetryOptions.ResourceAttributes` (0.2.x: an empty key was passed to the SDK, an
   unsupported value threw `ArgumentException` while a provider was built);
   `service.name`, `deployment.environment.name` and `service.instance.id`
   there take strings only. A dedicated option beats the same key in
   `ResourceAttributes` in the emitted resource too (`ServiceName = "a"` with
   `ResourceAttributes["service.name"] = "b"` exports `a`). `telemetry.sdk.*`
   keys in `ResourceAttributes` are ignored with one warning per key.
   `TelemetryOptions.GetDefaultLogLevel` matches the environment name ignoring
   ASCII case after trimming (`"prd"` → Warning; 0.2.x matched the exact
   spelling only, so `"prd"` gave Information). A `ConfigureResource` the app
   registered before `AddOtelHelper()` keeps its attributes, except
   `service.name`, which the resolved name replaces with one warning; its
   `deployment.environment.name` and an explicit `service.instance.id`
   (`AddService(serviceInstanceId: "x")`) are kept when the helper resolves
   none of its own — used only then, below every helper source (the environment
   then also picks the default log level; one set only by a callback registered
   after `AddOtelHelper()` does not),
   else the resolved value wins with one warning per key; an
   `AddDetector(sp => …)` factory detector registered there is kept, and the
   helper then adds its attributes without rebuilding the resource (one
   warning, naming `deployment.environment.name` when the helper resolved
   none).
9. Supersedes the last sentence of item 4: **a blank code `ServiceName` or
   `Environment` fails at start** (task C6 fix round 1, as Go and Python): `""` or whitespace is an invalid code value
   (`OptionsValidationException` naming `TelemetryOptions.ServiceName` /
   `TelemetryOptions.Environment`); `null` is "not set". 0.2.x and C5 read a
   blank value as not set. An `appsettings.json` placeholder such as
   `"ServiceName": ""` bound into `TelemetryOptions` now fails at start:
   remove the key, or give it a value.
   *Same kind of placeholder (task C9 fix round 2, 2026-11-10):* a bound
   `"MetricExporters": ""` is now a set empty list and turns metrics off (C5
   read it as not set); the helper says so once at INFO
   (`TelemetryOptions.MetricExporters is empty: no metric exporter`; Go,
   Python and Node.js are silent). A bound `"DisabledSignals": ""` disables
   nothing and beats `OTEL_HELPER_DISABLED_SIGNALS`. Remove the keys to get
   the environment's values.
10. **Register `ConfigureResource` before `AddOtelHelper()`** (task C6 fix
   round 1): the SDK runs resource callbacks in registration order and has no
   hook after them, so a `ConfigureResource` (or `AddOpenTelemetry().ConfigureResource`)
   registered **after** `AddOtelHelper()` overrides the helper's resource on
   every signal — an `AddService("x")` there replaces `service.name` and the
   instance id, and its schema URL (1.44.0) conflicts with the helper's
   (1.43.0), so the resource has none; a `SetResourceBuilder(...)` registered
   after it replaces the helper's whole resource for that signal. At host start,
   after the providers are built, the helper compares each provider's resource
   with what it set and warns once naming the signals and the changed keys
   (`signals=traces changed=service.name,…`); a schema-URL merge conflict is one
   helper warning with both URLs (instead of the SDK's "conflicting Schema URLs"
   notice). An app without a host (a bare `ServiceProvider`) gets no such check.
11. **Code endpoints follow the contract grammar** (task C7a, contract D1,
   A17). The validator runs the resolver's own rules on
   `OtelCollectorEndpoint`, `TracesEndpoint`, `MetricsEndpoint` and
   `LogsEndpoint`, each with its signal's protocol and INSECURE setting, so a
   code value that passes is one the helper uses. Newly rejected at start,
   naming the option and showing at most `<unparseable URL>`: a control
   character or backslash anywhere, an empty host (`http:///x`), port 0, a
   space, `%` or IPv6 zone id in the host, `127.1` and other non-canonical
   numeric hosts, `a{b`, a host that fails IDNA, and for `http/protobuf` an
   invalid `%` escape in the path; `TelemetryOptions.Insecure` contradicting
   the scheme of a code URL (`Insecure = true` with `https://…`). Newly
   accepted: a schemeless per-signal value (`TracesEndpoint = "collector:4318"`;
   C5 required a URL) and a schemeless value with userinfo
   (`user:pw@collector:4317`; C5 read `user:` as a scheme) — the userinfo is
   removed with a warning. A generic value that all three per-signal options
   shadow is not checked (it is never used), as in Go and Python.

12. **Exporter settings are the helper's** (task C8, ADR-013). The export
   timeout of every signal is `TelemetryOptions.ExportTimeoutMs`, else
   `OTEL_EXPORTER_OTLP_<SIGNAL>_TIMEOUT`, else `OTEL_EXPORTER_OTLP_TIMEOUT`,
   else 10 000 ms; it also bounds the batch processors and the periodic
   reader, so an application `Configure<BatchExportActivityProcessorOptions>`
   or `Configure<MetricReaderOptions>` export timeout no longer applies to the
   helper's exporters (their queue size, delay and batch size still do).
   `TelemetryOptions.Compression` unset now means `gzip`, not `none`.
   *Fix round 1:* the same holds for `Configure<LogRecordExportProcessorOptions>`
   (`BatchExportProcessorOptions.ExporterTimeoutMilliseconds`). Each of the three
   options, when set while its variable (`OTEL_BSP_EXPORT_TIMEOUT`,
   `OTEL_BLRP_EXPORT_TIMEOUT`, `OTEL_METRIC_EXPORT_TIMEOUT`) is unset, warns once
   naming the option and pointing to `TelemetryOptions.ExportTimeoutMs`. With
   `OTEL_EXPORTER_OTLP_METRICS_DEFAULT_HISTOGRAM_AGGREGATION`, the helper sets the
   named reader's timeout last, so a `Configure<MetricReaderOptions>("StaffOps.OtelHelper.OtlpMetrics", …)`
   cannot change it. On Windows the client certificate's key is imported into the
   user key store for the life of the certificate (SChannel cannot use an
   ephemeral key); on Linux it stays ephemeral.
13. **Signal and exporter options** (task C9, contract A19, R8).
   `TelemetryOptions.MetricExporters` accepts `console`; `logging` there is an
   unknown exporter and fails start (it is a warned alias of `console` only in
   the variables). `TelemetryOptions.DisabledSignals` is trimmed, lowercased
   and de-duplicated, and an entry that is not `traces`, `metrics` or `logs`
   now fails start naming the option (0.2.x ignored it), as in Go and Python.
   `TelemetryOptions.ExportIntervalMs` keeps its [1, 2 147 483 647] bound; this
   supersedes the interval sentence of item 7: `OTEL_METRIC_EXPORT_INTERVAL` now
   follows the contract grammar (telemetry row 18). An exemplar filter set in
   code must be registered after `AddOtelHelper()`
   (`ConfigureOpenTelemetryMeterProvider(b => b.SetExemplarFilter(…))`), which
   then wins over the helper's.
   *Fix round 1 (2026-11-10):* "set in code" means not null for
   `DisabledSignals` and `MetricExporters`: `DisabledSignals = ""` disables
   nothing and still beats `OTEL_HELPER_DISABLED_SIGNALS`, `MetricExporters = ""`
   means no metric exporter (0.2.x and the first C9 round read a blank string
   as "not set"), as Go, Python and Node.js treat an empty list. A
   `SetExemplarFilter` registered before `AddOtelHelper()` is overridden by the
   helper's without a warning, and
   `OTEL_DOTNET_EXPERIMENTAL_METRICS_EXEMPLAR_FILTER_HISTOGRAMS` has no effect
   (the helper always sets a filter; 0.2.x did too).

14. **Health paths, HTTP opt-in metrics and meters** (task C11, contract R7,
   D5, A30; requirement DN5, DN7, N5). `TelemetryOptions.HealthPaths` replaces
   the default list (an empty list traces every HTTP path); each path must now
   be ASCII, start with `/` and have no `?`, `#` or `,`, or host start fails
   naming `TelemetryOptions.HealthPaths item #<n>` (0.2.x had no such option).
   New `bool? HttpOptInMetrics` (environment `OTEL_HELPER_HTTP_OPT_IN_METRICS`,
   constant `TelemetryOptions.HttpOptInMetricsEnvVar`); see telemetry row 20.
   `AdditionalMeters` (added in C5) is now documented with the
   `<ServiceName>.*` rule: a `Meter` named `<ServiceName>` or
   `<ServiceName>.<anything>` is exported without listing it (0.2.x exported
   only a `Meter` named exactly `ServiceName`; other meters needed
   `ConfigureOpenTelemetryMeterProvider(b => b.AddMeter(…))`, which still works).
   Apps with gRPC services set
   `OTEL_DOTNET_EXPERIMENTAL_ASPNETCORE_ENABLE_GRPC_INSTRUMENTATION=true` in
   their configuration (environment or `appsettings.json`) to get RPC server
   spans; the helper does not set it and warns once when gRPC endpoints are
   mapped without it (owner decision O7 (b)).

15. **`AddOtelHelperSql()` subscribes more** (task C14a, design D-NET14, O5):
   Npgsql and MySqlConnector spans and metrics (their `Npgsql` /
   `MySqlConnector` source and meter, added to `AdditionalActivitySources` /
   `AdditionalMeters` by a post-configure step) and the SqlClient
   `db.client.operation.duration` metric; 0.2.x added SqlClient tracing only.
   Call `AddOtelHelper()` too: without it the two driver names are not
   subscribed. Remove an `AddNpgsql()` / `AddSource("Npgsql")` /
   `AddSource("MySqlConnector")` of your own if you want them to follow the
   helper's signal switches (keeping them is harmless: no duplicate span).
   No new package dependency; the application brings its driver.

16. **`AddOtelHelperRedis()` without arguments works** (task C14b, C1 dev B1).
   0.2.x threw `NotSupportedException` when the tracer provider was built, so
   only `AddOtelHelperRedis(connection)` worked (the 0.2.1 workaround). It now
   instruments the `IConnectionMultiplexer` registered in the service
   collection (registered before or after the call), and building the tracer
   provider fails with `InvalidOperationException` when none is registered.
   Both overloads throw `ArgumentNullException` for a null argument. Keep the
   explicit overload if the multiplexer is not in DI. *Fix round 1:* the
   no-argument overload instruments the last registered unkeyed multiplexer;
   keyed or several multiplexers need the explicit overload once per
   multiplexer; the fail-fast also fires with traces off, and is skipped by a
   container without `IServiceProviderIsService`; a factory registration
   connects at start. Registering the same multiplexer twice still gives one
   span per command (two drain threads): call once per multiplexer.

17. **`AddOtelHelperAws()` suppresses the HttpClient span under an AWS call**
   (task C14c). It now calls `AddAWSInstrumentation(o =>
   o.SuppressDownstreamInstrumentation = true)` (0.2.x: no options) and throws
   `ArgumentNullException` for a null collection. AWSSDK.Core keeps the first
   pipeline customizer registered in the process: an `AddAWSInstrumentation()`
   of your own called before keeps its options. Create AWS clients after the
   tracer provider is built: a client built before gets no instrumentation
   attributes and no suppression (measured). In both cases the HttpClient
   child span may exist, but the helper replaces its URL path with `/`, so it
   carries no object key (fix round 1).
18. **`AddOtelHelperProfiling()` starts nothing at registration; stricter
   prerequisites; the `OtelHelper.Profiling` logger category is gone** (task
   C15, requirement DN9, N11). The profiler starts in a hosted service when the
   host starts; calling the method twice registers it once; a null collection
   throws `ArgumentNullException`. `ProfilingPrerequisites` gains
   `ProfilerEnvVar`, `ProfilerPathEnvVar`, `PreloadEnvVar`,
   `PyroscopeProfilerClsid`, `Profiler`, `ProfilerPathVariable`,
   `ProfilerPathExists`, `PreloadRequired`, `PreloadHasApiWrapper` and `Unmet`
   (the unmet items, in check order); `IsSatisfied` now also requires
   `CORECLR_PROFILER` = the Pyroscope CLSID, an existing profiler file and, on
   Linux, `LD_PRELOAD` with `Pyroscope.Linux.ApiWrapper`;
   `CORECLR_ENABLE_PROFILING` must be exactly `1` (0.2.x also took `true`,
   which the runtime does not); `PYROSCOPE_PROFILING_ENABLED` follows
   Pyroscope's rule (`1`, `t`, `y`, `true`, `yes`; 0.2.x took `1` and `true`
   only); `DescribeMissing()` lists the same items. This supersedes the
   sentence in item 1: the prerequisite warning is no longer an `ILogger`
   record, so `Logging:LogLevel:OtelHelper.Profiling` filters have no effect —
   delete them. Install `StaffOps.OtelHelper.Profiling` at the same version as
   `StaffOps.OtelHelper` (it uses the core's internal diagnostics channel).

19. **`appsettings.json` no longer configures the helper's `OTEL_*` rows**
   (ADR-013; added 2026-11-12, task C18). 0.2.x left the OTLP exporter, the
   resource detectors and the sampler to the SDK, which read `IConfiguration`,
   so an `OTEL_*` key in `appsettings.json` (or on the command line, or as a
   `DOTNET_`/`ASPNETCORE_` variable) worked. The helper now reads its rows from
   the **process environment**: endpoint, protocol, insecure, headers,
   timeout, compression and TLS files (no warning), the identity and resource
   variables, the exporter lists and the exemplar filter have no effect from
   `appsettings.json`; the sampler, propagator and interval variables warn
   once (`… is set only in IConfiguration and is not read`). Read from
   `IConfiguration` as before: `OTEL_SDK_DISABLED`,
   `OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE`, and the rows the SDK
   keeps (attribute limits, `OTEL_BSP_*` / `OTEL_BLRP_*` batch and queue
   sizes). Move the keys to the environment, or bind `TelemetryOptions` from
   the section (item 5). Table: `dotnet/HOW-TO.md` §2.
20. **The helper's `HttpClient` replaces the exporter clients** (ADR-013,
   task C5/C8; added 2026-11-12, task C18, from telemetry item 8). The named
   `IHttpClientFactory` clients `OtlpTraceExporter`, `OtlpMetricExporter` and
   `OtlpLogExporter`, and an `HttpClientFactory` or `Headers` an application
   set on `OtlpExporterOptions`, no longer reach the helper's exporters:
   headers, TLS files, timeout and compression come from the variables or
   `TelemetryOptions` (telemetry item 17). Do not add `UseOtlpExporter()` next
   to `AddOtelHelper()`: every signal is exported twice (warned once).

**Telemetry part.** Each row: before (0.2.x) → after, and what to check in
dashboards and alerts.

1. **OpenTelemetry .NET 1.15.x → 1.20.x** (task C3, owner decision O6; still
   `net8.0`). Measured on the three examples, same .NET 8 runtime: HTTP server
   and client spans, OTLP metric names and log records unchanged;
   `telemetry.sdk.version` `1.20.1`, the instrumentation scope versions follow
   the packages, and the OTLP `ResourceSpans`/`ResourceMetrics`/`ResourceLogs`
   carry the schema URL `https://opentelemetry.io/schemas/1.44.0` (was empty).
   Series of versioned instrumentation meters get a new `otel_scope_version`
   label value (`OpenTelemetry.Instrumentation.Runtime` `1.15.1` → `1.20.1`)
   wherever the scope version becomes a label (the Prometheus fallback; on the
   OTLP path, if the Collector or backend promotes it): a one-time series
   churn. Check recording rules and alerts that match the full label set, and
   `absent()` or `count` panels across the deploy.
2. **gRPC client spans** (`OpenTelemetry.Instrumentation.GrpcNetClient`
   1.16.0, semconv 1.42): `rpc.system=grpc` → `rpc.system.name=grpc`;
   `rpc.service` removed; `rpc.method` is the full name
   (`CancelOrder` → `order.OrderService/CancelOrder`);
   `rpc.grpc.status_code=0` → `rpc.response.status_code=OK` (a string: a
   failed call gives `UNIMPLEMENTED` where 0.2.x gave `12`), and a failed call
   adds `error.type` (`UNIMPLEMENTED`; measured with a consumer, the examples
   make no failing call). For a target given as an IP address,
   `server.socket.address` is removed and replaced by `network.peer.address`,
   and `network.peer.port` and `server.address` are added (0.2.x emitted only
   `server.port` beside it); a host-name target keeps `server.address` and
   `server.port`, as before. The GrpcNetClient scope carries the schema URL
   `https://opentelemetry.io/schemas/1.42.0`. Span names and parentage are
   unchanged (the HttpClient CLIENT span stays a child of the gRPC CLIENT
   span; one CLIENT span per call comes later, task C11). Check queries,
   dashboards and alerts that use the `rpc.*` or `server.socket.address` keys
   on .NET clients.
3. **Prometheus `/metrics` fallback** (`OpenTelemetry.Exporter.Prometheus.HttpListener`
   1.9.0-beta.2 → 1.20.1-beta.1). Still reachable from other pods: the
   listener binds `http://+:<port>/metrics/` (was `http://*:<port>/`); both bind
   every IPv4 address (`IPAddress.Any`); the upstream default `localhost`
   would not be reachable. No IPv6 bind, as before: on an IPv6-only cluster a
   pod-IP scrape fails. Still a fresh collection per scrape (no response
   cache). Same answers per path and method (`/metrics`, `/metrics/` and
   `/metrics/<x>` 200; `/` and `/METRICS` 404). `OTEL_EXPORTER_PROMETHEUS_HOST`
   / `_PORT` have no effect (use `OTEL_HELPER_METRICS_PORT`). Exposition
   changes, measured in both formats:
   - both: a `target_info` gauge with the resource attributes as labels
     (`service_name`, `service_instance_id`, `deployment_environment_name`,
     `telemetry_sdk_*` and the app's own); no sample timestamps; the
     `otel_scope_version` churn of row 1;
   - both: every counter whose name already ends in `<unit>_total` no longer
     gets the unit and `_total` again — in the examples `errors_total`,
     `external_calls_total`, `heavy_work_items_total`,
     `heavy_work_batches_total`, `heavy_work_errors_total` and
     `api_health_checks_total` (was `errors_total_errors_total` and so on); a
     name that does not end in its unit keeps the doubled form
     (`orders.received_total`, unit `orders` → `orders_received_total_orders_total`).
     Check recording rules, dashboards and alerts on the old doubled names;
   - Prometheus text format (`text/plain; version=0.0.4`): no `# UNIT` lines
     and no `# EOF` line;
   - OpenMetrics 1.0.0 (what a Prometheus server negotiates first; the
     `Content-Type` adds `escaping=underscores`): `_created` series for
     counters and histograms, exemplars (`trace_id`, `span_id`) on counters and
     histogram buckets, and no `otel_scope_info` series (the scope stays in
     the `otel_scope_name`/`otel_scope_version` labels); `# UNIT` and `# EOF`
     kept.
   The fallback series carry no `service_name` label (only `target_info`
   does), as in 0.2.x, so the repository dashboards, which filter on
   `service_name`, work on the OTLP → Collector path only; do not change them
   for the fallback.
4. **Attribute limits, only when the app sets the `OTEL_*_LIMIT` variables**
   (OTLP exporter 1.20.0): a `byte[]` attribute is truncated to
   `OTEL_ATTRIBUTE_VALUE_LENGTH_LIMIT` bytes (was exported whole); event and
   link attribute counts fall back to `OTEL_ATTRIBUTE_COUNT_LIMIT` (was
   `OTEL_SPAN_ATTRIBUTE_COUNT_LIMIT`), as does the instrumentation-scope
   attribute count (`ActivitySource` tags). Measured with
   `OTEL_ATTRIBUTE_VALUE_LENGTH_LIMIT=10`, `OTEL_SPAN_ATTRIBUTE_COUNT_LIMIT=2`,
   `OTEL_ATTRIBUTE_COUNT_LIMIT=3`: 100-byte array → 10 bytes; event, link and
   scope attributes 2 → 3.
5. **Known regression on this branch — OTLP `http/protobuf` behind a
   redirect** (OTLP exporter 1.20.1): when the exporter uses its own
   `HttpClient` (the app registers no `IHttpClientFactory`), a `3xx` answer is
   a failed export and **traces, metrics and logs are all dropped with no
   diagnostic**; 0.2.x followed the redirect. When the app calls
   `services.AddHttpClient()`, the exporter uses a factory client, which still
   follows redirects (both measured). Worker services without an `HttpClient`
   and an HTTP→HTTPS redirect at a load balancer are the exposed case. It must
   be fixed before the .NET release (task C8: the helper's own client refuses
   redirects loudly, with a diagnostic); until then point endpoints at the
   final URL.
   *Resolved 2026-11-10 (task C8; note added 2026-11-12 by C18): the helper's
   own client refuses every redirect with one ERROR line per signal and status
   code — item 17.*
6. Upstream fixes now included, visible only in the affected cases:
   - ASP.NET Core server spans and `http.server.request.duration` get
     `error.type` for a 5xx answer without an unhandled exception
     (AspNetCore 1.20.0; measured with a consumer: the 500 server span and the
     metric gain `error.type=500`, so 5xx series get an `error_type` label —
     alerts on `http_response_status_code=~"5.."` are unaffected, label-set
     matches split);
   - SqlClient spans no longer put the exception message in the status
     description (SqlClient 1.20.0; still recorded as an exception event with
     `RecordException`), and the query-sanitization fixes of SqlClient 1.16.0,
     1.18.0 and 1.20.0 (bracketed identifiers in `FROM`, `)` inside
     `IN (...)`, quoted identifiers, nested comments, PostgreSQL `E'...'`,
     quoted logins) remove literals that leaked into `db.statement` /
     `db.query.text` and change some `db.query.summary` values — and with
     them the span names that use the summary `[TO VERIFY C14a]`;
   - AWS client spans add `cloud.region` (AWS 1.16.0/1.17.0). The SNS/SQS
     `messaging.*` attributes and `aws.sns.topic.arn` (1.16.0) appear only
     with `SemanticConventionVersion.V1_40_0`/`Latest`, not under the default
     `V1_28_0`, which the helper keeps;
   - the OTLP exporters' own HttpClient Information logs are suppressed by
     default (OTLP 1.20.0/1.20.1): with `IHttpClientFactory` at Debug level
     those records no longer reach stdout or the log backend;
   - `OTEL_EXPORTER_OTLP_COMPRESSION=gzip` set by the deployment now
     compresses (OTLP exporter 1.16.0; the helper sets no compression yet).
     *Since task C5 (2026-11-10) the helper assigns the compression itself:
     the same variable, default none until task C8 makes `gzip` the default.*
   From the upstream CHANGELOGs unless marked measured.
7. **Helper diagnostics on standard error** (task C5, design D-NET5): 0.2.x
   wrote none. Each record is one line `otelhelper: <INFO|WARN|ERROR> <message> key=value…`
   (values cut at 64 code points, control characters escaped, no header value,
   URL userinfo or query). The OpenTelemetry SDK's own warnings and errors
   (its `EventSource` events, invisible in 0.2.x — export failures among them)
   are forwarded as `otelhelper: <LEVEL> sdk <EventSource>: <text>`, with the
   response body of a failed export dropped and the configured OTLP header
   values and endpoint credentials masked; `ForwardSdkDiagnostics = false`
   turns the forwarding off for that host's sink. One listener serves the
   process: each event is written once, to the most recently started host that
   forwards, with the secrets of every live host masked (also of a host that
   opted out). Three kinds of SDK events are not forwarded: the Prometheus
   listener's cancel once any host is stopping (always, in a service provider
   without a host), the "View configuration asks to drop this instrument" notices,
   and the SDK constructor's parse warnings for `OTEL_EXPORTER_OTLP_ENDPOINT`,
   `_PROTOCOL` and `_COMPRESSION` (the helper resolves those and warns itself);
   its warnings about the other OTLP variables (timeout, headers, certificate
   files, temporality) are forwarded. A log pipeline that collects the
   container's standard error sees these lines; they do not go through
   `ILogger`. A code value that fails validation is also reported once as an
   ERROR line when a provider or the host's first logger is built before
   start; start then fails with the `OptionsValidationException`.
8. **The helper builds the OTLP exporters** (task C5, ADR-013). Helper-owned
   `OTEL_EXPORTER_OTLP_*` rows come from the process environment only: a key
   that exists only in `IConfiguration` (`appsettings.json`, command line,
   `DOTNET_`/`ASPNETCORE_`-prefixed variables) no longer affects the endpoint,
   protocol, timeout, compression, headers or TLS files (0.2.x and the SDK read
   them from there). `OTEL_SDK_DISABLED` is still read from `IConfiguration`,
   as the SDK reads it. The exporters use the helper's own `HttpClient` (one
   per exporter, no redirects followed): the named `IHttpClientFactory` clients
   `OtlpTraceExporter`, `OtlpMetricExporter` and `OtlpLogExporter` an app could
   configure are no longer used, and with `services.AddHttpClient()` a `3xx`
   answer is no longer followed either, so the redirect regression of row 5
   now applies to every app until task C8. Unchanged on the wire: endpoint,
   protocol, compression (`OTEL_EXPORTER_OTLP_COMPRESSION`, default none), the
   10 s timeout, the SDK `User-Agent` (`OTel-OTLP-Exporter-Dotnet/<version>`)
   and, for an `https://` target, the CA and client certificate files — the
   parity export cases that passed before still pass. Changed in
   `OTEL_EXPORTER_OTLP_HEADERS`: a malformed item (no `=` or an empty key) is
   skipped with one warning naming the variable, where the SDK failed provider
   construction; each item's key and value are percent-decoded on their own
   (the SDK decoded the whole string, so a `%2C` split an item), and an invalid
   escape such as `%zz` is sent as written, without a warning until task C8; a
   repeated key keeps its last value (the SDK threw); an item whose decoded key
   or value holds a control character, or whose name the HTTP client rejects,
   is skipped with a warning naming the key.
   An unreadable CA file now warns and falls back to the system trust store;
   for an `http://` target the certificate files are not read at all (the
   warning that they are ignored there comes with task C8). The metric
   temporality (`OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE`) is still
   read from `IConfiguration` (by the helper now, into the default
   `MetricReaderOptions`, so an app's own `Configure<MetricReaderOptions>`
   still wins); an invalid value (also a number, which upstream accepted)
   warns and is cumulative. `OTEL_EXPORTER_OTLP_METRICS_DEFAULT_HISTOGRAM_AGGREGATION`
   still works (owner decision, 2026-11-10) when it is set to
   `base2_exponential_bucket_histogram` in the **process environment** (or in
   an `IConfiguration` instance registered before `AddOtelHelper`) as
   `AddOtelHelper` runs: the helper then keeps the SDK's `AddOtlpExporter`
   metric reader, which sends exponential histograms, and gives it the
   helper's endpoint, protocol, headers and client and the resolved interval
   (always the helper's value); from the default `MetricReaderOptions` it takes
   only the temporality and the export timeout, so an app's
   `Configure<MetricReaderOptions>` (default name, or that reader's name) still
   wins for those. Set only in `appsettings.json` or another host configuration
   source, it is **warned, not applied** (the host registers its configuration
   as a factory, which `AddOtelHelper` cannot read). If the process environment holds
   a different value while a source that outranks it holds
   `base2_exponential_bucket_histogram` (the command line; in the default host
   the environment outranks `appsettings.json`), the warning names the value
   `AddOtelHelper` used.
   `explicit_bucket_histogram` is the default and changes nothing; any other
   value — also a padded one, which the SDK ignores — warns and is ignored. If
   OTLP metrics turn out inactive, that reader only collects; on `ForceFlush`,
   shutdown and every ~24.8 days (interval `int.MaxValue`) it exports to a
   client that answers locally, never over the network, and the helper warns
   once; it still aggregates every subscribed series a second time, the app's
   meters included (the idle-reader cost of row 9). Without the variable the
   helper builds its own reader, as before. **Do not combine `UseOtlpExporter()`
   with `AddOtelHelper()`**: both export, so every signal is sent twice (the
   helper warns once at provider build when it exports over OTLP itself). With
   the variable set as well, `UseOtlpExporter()` called before `AddOtelHelper()`
   keeps the helper from registering its histogram reader (two warnings: no
   second reader, and the doubling; `UseOtlpExporter`'s own reader applies the
   variable), and called after it makes the SDK fail the
   `MeterProvider` build with `NotSupportedException`, which the helper
   announces with one ERROR line naming the variable. An env endpoint with `://` that is
   not a usable `http(s)` URL (another scheme, a port out of range, no host)
   is warned and configures no OTLP endpoint (0.2.x rewrote it into a
   schemeless `https://http://…` target).
   *Superseded in part 2026-11-10 (task C8; note added 2026-11-12 by C18):
   compression defaults to `gzip`, the timeout is the helper's, and redirects
   are refused with an ERROR line (no longer silent) — item 17.*
9. **"Off" is no exporter, not no instrumentation** (design D-NET3): with a
   signal in `OTEL_HELPER_DISABLED_SIGNALS` (or `DisabledSignals`) the
   instrumentations are still registered and spans are still created; only
   the source, meters and exporter of that signal are not added. The
   Prometheus listener reader always exists: when it is not active (port 0,
   no `prometheus` exporter, metrics or SDK disabled) it binds nothing. When
   metrics are disabled or no metric exporter is configured (`none`), a view
   drops the helper's own instrumentation meters (the service meter, the
   additional meters, `Microsoft.AspNetCore.*`, `System.Net.*`,
   `System.Runtime`, `OpenTelemetry.Instrumentation.*`), so the idle reader
   aggregates nothing of the helper's; the application's other meters, and
   its readers for them, are untouched. While helper metrics are off, the same
   view also drops an app's own ASP.NET Core or `HttpClient` metrics
   instrumentation and any meter named after the service (they share the
   helper's meter names), and the SDK's "will be ignored" notice for the
   service meter is not forwarded. `prometheus` with `PrometheusMetricsPort = 0` (the
   mounted-endpoint recipe of the HOW-TO) counts as an active exporter. With OTLP only, the idle Prometheus reader still
   aggregates every series a second time: measured on SDK 1.20.1 with 1 500
   series each of a counter and a histogram, the managed heap after recording
   grew 1 005 544 bytes with the OTLP reader alone and 1 950 832 bytes with
   the OTLP reader plus the idle listener reader (three runs, same numbers) —
   about 1.9×, roughly 315 bytes per extra metric stream. The log level and
   the `Microsoft`/`System.Net.Http` filters now apply also when logs are
   disabled.
10. **ASP.NET Core server spans change instrumentation scope** (task C5, N1,
   requirement DN5): measured on a minimal web app with `ServiceName =
   "scope-probe"`, the `GET /x` SERVER span had scope `scope-probe` with 0.2.x
   (the helper's unkeyed `ActivitySource` replaced the one ASP.NET Core
   resolves) and has scope `Microsoft.AspNetCore` now, as in every other
   language's HTTP server instrumentation. Span names and attributes are
   unchanged. Check queries, dashboards and sampling or filter rules that
   select server spans by `otel_scope_name` / `InstrumentationScope.Name` equal
   to the service name — also Collector `filter` / tail-sampling rules on the
   scope and TraceQL `instrumentation.name` queries.
11. **Service name precedence and default** (task C6, contract R5, ADR-003):
   0.2.x read `SERVICE_NAME` before `OTEL_SERVICE_NAME` and fell back to
   `my-service`. Now: `ServiceName` > `ResourceAttributes["service.name"]` >
   `OTEL_SERVICE_NAME` > `service.name` in `OTEL_RESOURCE_ATTRIBUTES` >
   `SERVICE_NAME` (deprecated) > `unknown_service:<process name>` with one
   warning naming `OTEL_SERVICE_NAME`; a blank value is not set at any level.
   A pod with both variables now reports `OTEL_SERVICE_NAME`; a service with
   none reports `unknown_service:<process>` instead of `my-service` — check
   dashboards, alerts and Collector routing on `service.name="my-service"`.
   The helper's `ActivitySource` and `Meter` keep the resolved name, so a
   service with no name configured now has a source and a meter named
   `unknown_service:<process>`. A `service.name` in `OTEL_RESOURCE_ATTRIBUTES`
   was overwritten by the helper's `AddService` in 0.2.x; it is now honored and
   beats `SERVICE_NAME`.
12. **Environment: no `LOCAL` default, unknown values kept** (task C6, R4,
   ADR-003): 0.2.x emitted `deployment.environment.name=LOCAL` when
   `ENVIRONMENT` was unset or unknown (`staging` → `LOCAL`) and ignored
   `deployment.environment.name` in `OTEL_RESOURCE_ATTRIBUTES` (overwritten by
   `ENVIRONMENT`). Now: `Environment` > `ResourceAttributes` >
   `OTEL_RESOURCE_ATTRIBUTES` > `ENVIRONMENT` (deprecated; a known name in any
   case is canonicalized, `prd` → `PRD`, any other value is emitted as
   written) > absent, with one warning; the default log level is Information
   when the environment is unset or unknown (0.2.x: Debug, through `LOCAL`).
   Check queries on `deployment_environment_name="LOCAL"` and services that
   relied on the Debug level without setting `ENVIRONMENT=LOCAL`.
   *Added 2026-11-12 (task C18, design "Migration guide inputs" item 1):* a
   value with `-` is kept as written: `ENVIRONMENT=PRD-BATCH` gives
   `PRD-BATCH`, which 0.2.x emitted as `PRD_BATCH`; check queries on
   `PRD_BATCH`.
13. **`OTEL_RESOURCE_ATTRIBUTES` parsed by the helper, the SDK detectors
   cleared** (task C6, A16, design D-NET7): 0.2.x left the SDK's
   `OtelEnvResourceDetector`, which trims Unicode whitespace, decodes `+` as a
   space, keeps an empty key and reads `IConfiguration`. Now the helper parses
   the process environment with the contract rules (blank items ignored, an
   item without `=` or with an empty key skipped, strict `%XX` decoding then an
   ASCII trim, an invalid escape kept literally, problems warned once by item
   position, values never echoed) and clears the SDK's detectors.
   Consequences: `a+b` stays `a+b`; a key with a leading U+00A0 keeps it;
   `OTEL_SERVICE_NAME` or `OTEL_RESOURCE_ATTRIBUTES` set only in
   `appsettings.json` / `IConfiguration` no longer reach the resource (set
   them in the process environment, or in `TelemetryOptions`); values for
   `telemetry.sdk.*` there are ignored silently. Code `ResourceAttributes` beat
   `OTEL_RESOURCE_ATTRIBUTES` per key, as before.
14. **Resource: `service.instance.id` and the schema URL** (task C6, D4, A16):
   `service.instance.id` is `ResourceAttributes` > `OTEL_RESOURCE_ATTRIBUTES` >
   one id per process (the one the SDK's `AddService` generates; 0.2.x always
   exported that generated id, so an id set in `OTEL_RESOURCE_ATTRIBUTES` was
   overwritten). The resource declares the contract schema URL
   `https://opentelemetry.io/schemas/1.43.0`, as Go, Python and Node.js
   (0.2.x on OpenTelemetry 1.15: none; since task C3 on this branch: 1.44.0).
   `telemetry.sdk.*` always come from the SDK. With an earlier factory
   detector (API item 8) the resource keeps the SDK's 1.44.0.
15. **Identity warnings are once per container** (task C6): the "no service
   name" and "environment not set" warnings, and the parse warnings of
   `OTEL_RESOURCE_ATTRIBUTES`, are written once per `IServiceProvider`
   (diagnostics sink), not once per process as in Go and Python. In a host the
   environment warning is written at start, after the three providers are
   built: "not set" only when no resource carries `deployment.environment.name`,
   and one "differs between signals" line naming the signals that lack it when
   an earlier `ConfigureResource` set it for some only; without a host it is
   written when a provider builds its resource.
16. **OTLP endpoints follow the 0.3 contract** (task C7a, contract R1, R2,
   D1.a–c, A17). Before (0.2.x) → after:

   | Input | 0.2.x | 0.3 (this branch) |
   |---|---|---|
   | URL with a path, `https://gw.example.com/otlp` | path dropped: `https://gw.example.com:4317` (+ `/v1/<signal>` for HTTP) | HTTP keeps it: `https://gw.example.com/otlp/v1/traces`; gRPC dials `https://gw.example.com:4317` |
   | URL without a port, `http/protobuf` | `:4317` added | scheme default port (80 or 443), as the OTLP specification says |
   | URL without a port, gRPC | `:4317` added silently | `:4317` added, one warning to set an explicit port |
   | explicit `:80` / `:443` | replaced by `:4317` (`Uri.IsDefaultPort`) | kept |
   | schemeless `host` with `http/protobuf` | `:4317` | `:4318`, plus a deprecation warning (use a URL) |
   | userinfo, query, fragment | dropped silently | removed with one warning per variable and value |
   | `OTEL_EXPORTER_OTLP_<SIGNAL>_ENDPOINT`, `_PROTOCOL`, `_INSECURE` | not read | read; they beat the generic variable for that signal (a per-signal endpoint is used as written) |
   | `OTEL_EXPORTER_OTLP_INSECURE=yes` | false, silently | false, warned (also with no endpoint) |
   | INSECURE contradicting an explicit scheme | scheme wins silently | scheme wins, warned |
   | `OTEL_EXPORTER_OTLP_PROTOCOL=http/json` | `OptionsValidationException` inside `AddOtelHelper()` | warned, ignored (port inference, else gRPC); since task C5 on this branch already warned |
   | port 4318, no protocol | `http/protobuf` inferred silently | inferred per signal (the endpoint that signal uses), logged once at INFO |
   | IDN host `bücher.de` | not converted by the helper | punycode `xn--bcher-kva.de` (UTS #46 non-transitional, the runtime's ICU) |
   | unparseable value (backslash, control character, zone id, space or `%` in the host, port 0 or > 65535, `127.1`, a host that fails IDNA, an invalid `%` escape with `http/protobuf`) | parsed by `Uri` or rewritten as a schemeless value, no warning | environment: warned with `<unparseable URL>`, the next value is used (per-signal → generic → none); code: host start fails |
   | unsupported scheme (`ftp://`, `unix:/path`) | rewritten as a schemeless value, no warning (task C5 on this branch: warned, no endpoint) | warned, no OTLP exporter for that signal |
   | `@` in the path | path dropped | used as parsed (HTTP sends the path), warned ("misplaced credentials?") naming the variable only |

   Check: an `http/protobuf` URL without a port now goes to 80 or 443 (0.2.x:
   4317), and the path of the generic URL is kept — a collector behind a path
   prefix now receives `/<prefix>/v1/<signal>`. The helper's diagnostics show
   at most `scheme://host:port/path`
   (`scheme://` when the path or query holds an `@`, `<scheme>:` for
   `unix:/…`). Not yet in this task: the per-signal `_HEADERS`, `_TIMEOUT`,
   `_COMPRESSION` and TLS-file variables (task C8) and the warning for a path
   on a gRPC endpoint (task C7b).
   *Update (task C7b):* the gRPC path warning now exists — a path on a gRPC
   endpoint (any source, schemeless too; not a bare `/`) is ignored as before
   and warned once per variable, naming only the variable (0.2.x: dropped
   silently). Still to come: the per-signal variables of task C8.

17. **Exporter settings follow the 0.3 contract** (task C8, contract A18,
   R2, R8, G10). Before (0.2.x) → after:

   | Input | 0.2.x | 0.3 (this branch) |
   |---|---|---|
   | `OTEL_EXPORTER_OTLP_HEADERS` | parsed by the SDK: the whole value unescaped before the split; an item without `=` or a duplicate key throws and the provider build fails | parsed by the helper: a malformed item (no `=`, a key outside `[A-Za-z0-9._-]`, an encoded key) skipped and warned by position; a value decoded as a whole, or kept literally on an invalid escape or non-UTF-8 bytes (warned); a value outside printable ASCII skipped; the last of a key wins |
   | `OTEL_EXPORTER_OTLP_<SIGNAL>_HEADERS` | not read | replaces the generic headers for that signal (no merge); with no valid item the generic ones apply |
   | gRPC header key ending in `-bin` | sent as written | value sent base64 (gRPC binary metadata: `abc` → `YWJj`) |
   | `OTEL_EXPORTER_OTLP[_<SIGNAL>]_TIMEOUT` | fixed 10 s: `ExportTimeoutMs` masked the variable | decimal milliseconds (`^[0-9]+(\.[0-9]+)?$`), clamped to [1, 86 400 000]; `0`, signs, exponents, a bare dot warn and the next level applies; the deadline of the exporter, `HttpClient.Timeout`, the batch processors and the periodic reader; gRPC sends `grpc-timeout` |
   | `OTEL_BSP_EXPORT_TIMEOUT`, `OTEL_BLRP_EXPORT_TIMEOUT`, `OTEL_METRIC_EXPORT_TIMEOUT` | read by the SDK (default 30 s) | not honored, one warning each pointing to `OTEL_EXPORTER_OTLP_TIMEOUT` |
   | compression | none sent (the helper set none; 1.15 had no compression) | `gzip` by default; `OTEL_EXPORTER_OTLP_<SIGNAL>_COMPRESSION` read; an unknown value warns and the next level applies |
   | TLS files | the generic CA and client pair, read by the SDK; no per-signal variables; nothing said on a plaintext target | per-signal, then generic, read and validated by the helper; an unreadable file or a CA with no PEM certificate warns and the next level applies (then the system roots); an incomplete or rejected client pair warns and server authentication is used; on `http://` (or schemeless with INSECURE) the files are ignored with one warning naming them |
   | batch size above queue size | lowered to the queue size silently by the SDK | lowered, one warning naming both variables |
   | value-length limit `0` | attribute values sent empty | still sent empty (no public override in the .NET exporter), now warned naming the variable |
   | `3xx` answer from the endpoint | redirect followed (1.15 client) | not followed: that export is dropped and one ERROR names the signal and the status code |

   Check: the Collector (or a proxy in front of it) must accept
   `Content-Encoding: gzip` (the OTLP receivers do); an endpoint that
   redirects must be replaced by its final URL; dashboards on attribute
   lengths are unaffected. *Update of row 16:* the per-signal `_HEADERS`,
   `_TIMEOUT`, `_COMPRESSION` and TLS-file variables listed there as task C8
   are read now.
   *Fix round 1 (2026-11-10):* the 0.2.x TLS cell, made precise against
   OpenTelemetry .NET 1.15.3 (`OtlpExporterOptions.cs`, `ApplyMtlsConfiguration`,
   added in 1.15.0): the SDK read the generic `OTEL_EXPORTER_OTLP_CERTIFICATE`,
   `_CLIENT_CERTIFICATE` and `_CLIENT_KEY` only on modern .NET (`#if NET`), and
   applied them only through its default client — an app that registered
   `IHttpClientFactory` (`services.AddHttpClient()`) got no CA and no client
   certificate. Since C8 the helper's own client applies them in every case.
   Also: a fractional timeout (`250.5`) is rounded to whole milliseconds (Go
   keeps the fraction); gRPC sends the configured deadline as `grpc-timeout`,
   not the time left on an SDK retry; a TLS file over 1 MiB (or a device) is
   "cannot be read"; the plaintext warning is one line per set of variables,
   naming every signal (`signals=traces,metrics,logs`). **Redirects (owner
   decision 2026-11-10):** the contract now refuses redirects in every
   language (task A31); until A31, Go and Python follow 307/308 and Node.js
   fails the export without a helper line.
   *Note 2026-11-18:* A31 landed on 2026-11-18 — Go, Python and Node.js refuse
   OTLP/HTTP redirects with the shared ERROR line; the gRPC line is task A51.

18. **Signals and exporters follow the 0.3 contract** (task C9, contract A19,
   R2, R8, ADR-013). Before (0.2.x) → after:

   | Input | 0.2.x | 0.3 (this branch) |
   |---|---|---|
   | `OTEL_TRACES_EXPORTER`, `OTEL_LOGS_EXPORTER` | not read (only `OTEL_METRICS_EXPORTER` was) | `otlp` (default), `console` (OpenTelemetry console exporter on standard output), `none` (signal off); `logging` = warned alias of `console`; unknown entries warned and dropped; `none` with others warned, `none` wins |
   | `OTEL_METRICS_EXPORTER=console` or `logging` | start failed (`Unknown metric exporter(s) 'console'`) | console exporter at the export interval (`logging` warned) |
   | `OTEL_METRICS_EXPORTER=otlp` without an endpoint | start failed | one warning, `otlp` dropped, the default applies (`prometheus`) |
   | `OTEL_HELPER_DISABLED_SIGNALS` next to a set `OTEL_<SIGNAL>_EXPORTER` | the deprecated variable disabled the signal | the standard variable wins for that signal (a code `MetricExporters` too, for metrics); unknown entries warn once each |
   | `OTEL_METRIC_EXPORT_INTERVAL` | `int.TryParse`: `" 9464"` and `"+9464"` accepted, a value above 2 147 483 647 or garbage ignored silently | `^\+?[0-9]+$` after the contract trim, any length, > 0; anything else warns and uses 30 000; above 2 147 483 647 clamped with a warning; process environment only |
   | Exemplar filter | `SetExemplarFilter(TraceBased)` in code, so `OTEL_METRICS_EXEMPLAR_FILTER` had no effect | the helper parses `OTEL_METRICS_EXEMPLAR_FILTER` (`always_on`, `always_off`, `trace_based`; others warn) and always sets the filter, default `trace_based` — the .NET SDK default would be `AlwaysOff` |
   | `OTEL_SDK_DISABLED` | handled by the SDK alone: no line; `maybe` silently meant enabled | still read from `IConfiguration` as the SDK reads it, plus one INFO line on `true` (task C5) and a warning naming the variable for a value other than `true`/`false` (means `false`) |

   Check: a deployment with `OTEL_METRICS_EXPORTER=otlp` and no endpoint now
   starts and serves `/metrics` instead of failing; dashboards that relied on
   exemplars keep them (same default); a pod with `OTEL_TRACES_EXPORTER=none`
   or `console` stops sending spans over OTLP. The console exporter is a
   debugging aid: its multi-line output is not the contract's JSON log line
   (the stdout log fallback is task C13).

19. **Sampler, propagators and the debug marker follow the 0.3 contract**
   (task C10, contract R6, R8, R9, A20; ADR-002, ADR-006). Before (0.2.x) →
   after:

   | Input | 0.2.x | 0.3 (this branch) |
   |---|---|---|
   | No sampler configured | bare `AlwaysOnSampler`: a span under an unsampled remote parent was sampled | `parentbased_always_on` (ADR-002): roots sampled, children follow the parent's flag |
   | `OTEL_TRACES_SAMPLER` / `_ARG` | read by the SDK, only when no code sampler was set and the variable was in the process environment (the helper checked the environment first, so a value only in `IConfiguration` was already ignored, silently); an unknown name was warned by the SDK only | parsed by the helper from the process environment, which always sets the sampler; the six spec names (ASCII case-insensitive); unsupported and unknown names, and an argument that is not a plain decimal in [0, 1], warn naming the variable; an `IConfiguration`-only value is still not read and now warns once |
   | `OTEL_HELPER_SAMPLE_RATIO` | clamped to [0, 1]; below 1.0 a bare `TraceIdRatioBasedSampler`; garbage ignored silently | `parentbased_traceidratio` for a plain decimal in [0, 1]; anything else warns `sample ratio is not a number in [0, 1]` and the default applies (not clamped) |
   | `OTEL_PROPAGATORS` | not read: W3C TraceContext + Baggage always | read per token: `tracecontext`, `baggage`, `none`; other tokens warned and skipped; installed also under `OTEL_SDK_DISABLED=true`, in both directions: the OpenTelemetry propagator, the runtime propagator `HttpClient` injects with (`DistributedContextPropagator.Current`) and the one ASP.NET Core extracts with (replaced in the container) all carry only the configured tokens — `none` and `baggage` start a new trace for an inbound `traceparent`, `tracecontext` sends no `baggage`; the default list behaves as 0.2.x |
   | `OTEL_HELPER_DEBUG_LEVEL=true` | attribute `debug=true` **and** `debug=true` prepended to the tracestate on spans with `Activity.Parent == null`: `debug=true,debug=true` under a remote parent, and in-process children started from an explicit context marked too | attribute only, on entry spans (`ParentSpanId == default` or `HasRemoteParent`); the tracestate is not written |
   | `StartRootActivity` | cleared `Activity.Current`; after the root was disposed it stayed null | the previous `Activity.Current` is current again after the root is disposed; when no activity is created it is left as it was |
   | Traces disabled (`OTEL_HELPER_DISABLED_SIGNALS`, `DisabledSignals`) or `OTEL_SDK_DISABLED=true` | a root request sent `traceparent …-01` of a new trace downstream; under the disabled SDK an inbound `traceparent` reached `HttpClient` only when logging made ASP.NET Core create a request activity | as Go's and Python's no-op tracer: a root sends no trace context, an inbound one is passed on unchanged (same `traceparent`, flags and `tracestate`); `OTEL_TRACES_EXPORTER=none` keeps the SDK behavior (a root starts a sampled trace) |

   Check: a service behind a caller that does not sample (`traceparent …-00`)
   now drops those spans instead of exporting them; a Collector policy that
   matched `debug=true` in the tracestate must match the span attribute
   (`string_attribute`, as for Go and Python); an app that set
   `OTEL_TRACES_SAMPLER` only in `appsettings.json` (never applied) now gets
   a warning — move it to the environment or to `TelemetryOptions.Sampler`;
   a service with `OTEL_PROPAGATORS=none` no longer joins its callers' traces;
   an app that registers its own `DistributedContextPropagator` service or
   sets `DistributedContextPropagator.Current` keeps it (one warning when the
   configuration needs another).

20. **HTTP and gRPC instrumentation and health** (task C11, contract R7, R10,
   D5, A22, A30; requirement DN7; design D-NET8). Before (0.2.x) → after:

   | Input | 0.2.x | 0.3 (this branch) |
   |---|---|---|
   | Health list | `/ping /health /healthz /ready`, matched against `HttpRequest.Path` case-insensitively, nothing else (no trailing-slash or encoding handling) | the contract list `/health /healthz /ready /readyz /live /livez /ping /metrics`, or `TelemetryOptions.HealthPaths`; the raw request path is cut at `?`/`#`, percent-decoded (a malformed escape keeps the raw path), ASCII-lowercased and stripped of trailing slashes before the exact match: `/Health/`, `/healthz?x=1`, `/%68ealth` and `/HEALTH%2f` get no span; `/users/ping` and `/healthcare` are still traced |
   | Health requests in metrics | counted in `http.server.request.duration` | unchanged (the framework meter does not see the filter); children of a dropped request are dropped under the ParentBased default (C10) |
   | HttpClient calls to a health path | client span dropped for the four 0.2.x paths, matched on the escaped `AbsolutePath` | same list and normalization as the server; `/grpc.health.v1.Health/*` too; `http.client.request.duration` still counts them (the `System.Net.Http` meter has no path to filter on) |
   | gRPC client call | two CLIENT spans: GrpcNetClient's `pkg.Svc/Method` and HttpClient's `POST` under it | one CLIENT span, `pkg.Svc/Method` (`SuppressDownstreamInstrumentation`); the server span is its child; calls to `grpc.health.v1.Health/*` get no client span |
   | gRPC server call | no gRPC server tracing: HTTP-shaped `POST /pkg.Svc/Method` spans, status from the HTTP status (200 also for a failed RPC); `grpc.health.v1.Health/*` traced | unchanged without the key; with `OTEL_DOTNET_EXPERIMENTAL_ASPNETCORE_ENABLE_GRPC_INSTRUMENTATION=true` in the app configuration, RPC spans `pkg.Svc/Method` with `rpc.system.name`, `rpc.method`, `rpc.response.status_code`, ERROR only for the six A22 codes (upstream); `grpc.health.v1.Health/*` (Check, Watch, List) gets no server span whatever the key and the health list; one warning when gRPC endpoints are mapped without the key |
   | gRPC calls in metrics | counted in `http.server.request.duration` with `http.response.status_code=200`, also when the RPC fails | unchanged: no RPC metric exists in the .NET instrumentations (`grpc.health_*_counted_in_metrics` stay `skip:no-upstream-rpc-metrics`) |
   | HTTP opt-in metrics | `http.server.active_requests`, `http.client.active_requests`, `http.client.open_connections`, `http.client.connection.duration`, `http.client.request.time_in_queue` exported by default | dropped unless `OTEL_HELPER_HTTP_OPT_IN_METRICS=true` or `HttpOptInMetrics = true` (one INFO line when on); only the `Microsoft.AspNetCore.Hosting` and `System.Net.Http` instruments, so an app meter's instrument of the same name is kept; `DisabledMetrics` still drops one; .NET has no body-size instrument |
   | `Meter` named `<ServiceName>.<x>` | not exported | exported (N5) |

   Check: dashboards or alerts on `http_server_active_requests`,
   `http_client_open_connections`, `http_client_active_requests`,
   `http_client_connection_duration_seconds` or
   `http_client_request_time_in_queue_seconds` go empty until the switch is
   set; spanmetrics and service-graph series of the HttpClient `POST` child of
   gRPC calls disappear (duplicate `http.client.*` span series, a leaf CLIENT
   edge); probes on `/live`, `/livez`, `/readyz`, `/metrics` and the
   trailing-slash and encoded forms no longer produce spans; gRPC server span
   names, `span_name` and `status_code` change only for apps that set the key
   (a fleet can show both shapes); a health-path `HttpClient` call made inside
   a sampled request still sends a `traceparent` with the sampled flag cleared
   (the filtered activity's), as 0.2.x did.

21. **Prometheus fallback: port, host, disabled metrics, flush** (task C12,
   contract A21, A29, N8; ADR-007; design D-NET11, D-NET3). This row
   supersedes the `OTEL_EXPORTER_PROMETHEUS_HOST`/`_PORT` sentence of
   telemetry row 3 and the "the Prometheus listener reader always exists"
   sentence of row 9. Before (0.2.x) → after:

   | Input | 0.2.x | 0.3 (this branch) |
   |---|---|---|
   | `OTEL_EXPORTER_PROMETHEUS_PORT` | no effect | the listener port: code `PrometheusMetricsPort` > `OTEL_EXPORTER_PROMETHEUS_PORT` > `OTEL_HELPER_METRICS_PORT` > 9464; `0` = no listener on either variable; an invalid value warns once and the next level applies |
   | `OTEL_HELPER_METRICS_PORT` grammar | `int.TryParse` (a sign, Unicode spaces accepted); an unparseable value silently used 9464 | `^\+?[0-9]+$` after the contract trim, in [0, 65535], leading zeros allowed; anything else (`9_100`, `-0`, a 40-digit string) warns once (`invalid port`) and falls back |
   | `OTEL_EXPORTER_PROMETHEUS_HOST` | no effect (every IPv4 interface) | the bind address: an IPv4 literal binds that address only; `localhost` binds `127.0.0.1`; unset, `0.0.0.0`, `::` and `[::]` bind every IPv4 interface (`+`, as 0.2.x); any other value warns once (`invalid host, not applied: the listener binds every interface, wider than a restriction …`) and binds every IPv4 interface (fails open, owner decision) |
   | an IPv6 host | — | the .NET `HttpListener` cannot bind an IPv6 literal (measured on .NET 8.0.33 and 10.0.14: `Invalid port in prefix`). Fix round 1 (2026-11-11): `::1` / `[::1]` binds `127.0.0.1` (one warning); `::` / `[::]` every IPv4 interface (one warning); any other IPv6 address gets no listener (one ERROR; start continues, never widened) |
   | a scrape of a host-bound listener | — | the managed `HttpListener` routes a specific-host bind by the `Host` header. Fix round 1: `127.0.0.1` (and `localhost`, `::1`) also registers a `localhost` prefix, so `http://localhost:9464/metrics` answers 200 from loopback for Go (Prometheus, vmagent) and .NET `HttpClient`; curl and Node.js (`AI_ADDRCONFIG`) get 404 in a container whose only IPv6 address is `::1` (use `127.0.0.1`); any other address answers only requests naming it |
   | a busy port, an address the machine does not own | the build failed (busy port) | one ERROR naming the address, the port and what set them (fix round 1), then the build fails (`InvalidOperationException`, "HttpListener could not be started") |
   | `OTEL_HELPER_DISABLED_METRICS` / `DisabledMetrics` | case-insensitive; `*` only, `?` literal; items trimmed with Unicode whitespace | the contract glob: **case-sensitive** on the instrument name, `*` any run, `?` one character, everything else literal; items trimmed with the contract set (ASCII) |
   | Prometheus listener reader | always registered (a non-listening reader when inactive) | registered only when the listener binds (`prometheus` exporter active, port > 0, metrics and SDK enabled), decided at provider build, so a late `Configure<TelemetryOptions>` still decides it |
   | `MeterProvider.ForceFlush()` / `Shutdown()`, OTLP only | no pull reader (0.2.x added the listener only for `prometheus` with a port above 0), so the OTLP result | the OTLP result again (on this branch before C12 both returned `false` with every request received) |
   | `MeterProvider.ForceFlush()` / `Shutdown()`, dual mode `otlp,prometheus` | `false` | still `false` (upstream: a pull-only reader fails every collection outside a scrape); new `IServiceProvider.ForceFlushOtelHelper(timeoutMilliseconds)` flushes the helper's traces and logs providers and collects only the push metric readers the helper built, and returns their result (a collector answering 500 → `false`) |
   | an application `AddPrometheusHttpListener()` next to an inactive helper listener | its options left alone | left alone (on this branch before C12 the helper's options cleared its prefixes) |
   | an application `AddPrometheusHttpListener()` next to an active helper listener | (0.2.x: the helper's own options delegate only) | both run on their own ports: the helper's reader and options are named `StaffOps.OtelHelper.Prometheus` (fix round 1; before, both got the helper's prefix and the second start failed) |

   *Corrected 2026-11-12 (C18):* in the OTLP-only row above, `ForceFlush()` returns the OTLP result; `Shutdown()` returns `true` whatever the export result (upstream, measured; the Check text below).

   Check: a deployment that set `OTEL_EXPORTER_PROMETHEUS_PORT` (or `_HOST`)
   for another purpose now moves (or restricts) the listener; scrape configs
   and `NetworkPolicy` follow the new port; a `OTEL_HELPER_DISABLED_METRICS`
   pattern written in another case than the instrument name no longer drops
   it; shutdown code that tested `MeterProvider.ForceFlush()` in dual mode
   should call `ForceFlushOtelHelper()` instead (HOW-TO §15). For traces and
   logs `ForceFlushOtelHelper` returns the SDK's result, which means "handed to
   the exporter in time", not "accepted by the collector". With OTLP only,
   `MeterProvider.Shutdown()` returns `true` even after a 500 (upstream,
   measured): only `ForceFlushOtelHelper()` reports the metric export result.
22. **Logs: stdout fallback, levels and filters** (task C13, contract D6, R4,
   A23; design D-NET10, requirement DN8, N9). Before (0.2.x) → after:

   | Input | 0.2.x | 0.3 (this branch) |
   |---|---|---|
   | no logs exporter (no endpoint, `OTEL_LOGS_EXPORTER=none`, logs disabled, `OTEL_SDK_DISABLED=true`, an endpoint the helper cannot use) | the OpenTelemetry logger provider was added with no processor: records were dropped there; stdout showed only what the host's own console provider wrote, in its format | the helper's provider (alias `OtelHelperStdout`) writes one JSON object per line on standard output: `{"time":"2026-11-11T12:00:00.000Z","level":"WARN","msg":"…","logger":"<category>",<state values>,"exception":"…"}` — `time` in UTC with milliseconds and `Z`, `level` one of `DEBUG` (Trace, Debug), `INFO`, `WARN`, `ERROR` (Error, Critical), `logger` the category, the record's name/value pairs after it (`{OriginalFormat}` left out, the first of duplicate names kept), `exception` the exception's `ToString()`; a value named `time`, `level`, `msg` or `logger` is dropped; numbers and booleans keep their JSON type, non-finite numbers and other values are text (`NaN`, `Infinity`); ILogger scopes are not written. The OpenTelemetry provider is held at `None`. The host's console provider is not removed: an app that keeps it gets both lines (`builder.Logging.ClearProviders()` before `AddOtelHelper()` keeps only the contract line, HOW-TO §4) |
   | a logs exporter active (OTLP with an endpoint, `console`) | OTLP | unchanged; the stdout provider writes nothing (no tee, D6) |
   | `OTEL_LOGS_EXPORTER=console` | not read | the OpenTelemetry console exporter (row 18): a multi-line debugging dump, not the JSON line |
   | the helper's level (R4: LOCAL Debug, DEV/HML/unset/unknown Information, PRD Warning) | `LoggerFilterOptions.MinLevel`, for **every** provider; any rule without a provider (`Logging:LogLevel:Default` in the template `appsettings.json`) beat it, so a PRD app with that file exported Information | on the helper's two providers only; precedence (owner decision 2026-11-11, as Python and 0.2.x): code `MinimumLogLevel` > your rule for the helper's provider without category (`Logging:OpenTelemetry:LogLevel:Default`) > your default for every provider (`Logging:LogLevel:Default`, `AddFilter(null, level)`, `SetMinimumLevel`) > the environment default. A PRD app with the template file still exports Information. `MinLevel` and the application's own providers are left as they are |
   | `Microsoft.*` and `System.Net.Http*` above Debug | held at Error on **every** provider (the host console included) | held at Error on the helper's providers only; the application's providers show framework warnings again |
   | an application rule without a provider for a category (`Logging:LogLevel:Microsoft.AspNetCore`, `AddFilter("Orders", …)`) | applied to every provider; a rule for exactly `Microsoft` or `System.Net.Http` lost to the helper's Error rule (registered later) | still applied to the helper's providers (copied as a rule for each), also when registered after `AddOtelHelper()`; a rule for exactly `Microsoft` or `System.Net.Http` now replaces the helper's Error rule |
   | a rule for one of the helper's providers (`Logging:OpenTelemetry:LogLevel:…`, `Logging:OtelHelperStdout:LogLevel:…`) | applied | applied; the helper adds no rule of its own for that category |
   | the stdout fallback next to the host's console provider | — | each record twice on stdout; one warning at host start names `ClearProviders()` (fix round 1) |
| the Profiling prerequisite warning | category `OtelHelper.Profiling` | unchanged (decision 2026-11-11, design D-NET10 note): `Logging:LogLevel:OtelHelper.Profiling` filters keep working; it is an application-side record, so it reaches the helper's providers at their level (Warning in PRD) |
| the Profiling prerequisite warning (*superseded 2026-11-12 by C15*) | — | moved to the diagnostics sink: one `otelhelper: WARN` line, no `ILogger` record; the `OtelHelper.Profiling` category is retired and its filters have no effect (telemetry item 27) |

   Check: log pipelines that tail stdout of a pod without a Collector now get
   one JSON object per line from the helper (and, if the app keeps the host's
   console provider, the console lines too — remove one); OTLP log volume per
   level is unchanged for apps with `Logging:LogLevel:Default` (it still wins)
   and for apps without one (the environment default, as 0.2.x's `MinLevel`);
   app-side consoles show `Microsoft.*` warnings again. Loki: `| json | level="ERROR"` matches .NET Error and
   Critical, as in Go, Python and Node.js; OTLP records keep the SDK's severity
   number and text (design D-NET10).

23. **Database spans: one sanitizer, two new drivers** (task C14a and its fix
   round 1, contract A25, R10; design D-NET14, D-NET15, DN9). Before (0.2.x) → after:

   | Input | 0.2.x | 0.3 (this branch) |
   |---|---|---|
   | SqlClient instrumentation | 1.15.2 | 1.20.2 (1.20.0 and 1.20.2 sanitizer fixes, telemetry item 6; 1.20.2 changes some `db.query.summary` values and with them the span names — delimited and multi-part identifiers, `TRUNCATE` — and moves to semconv 1.45; not measured: no SQL Server in the tests) |
   | SqlClient span keys | `db.system.name=microsoft.sql_server` only | also `db.system=mssql` (the helper, R10 default); only `db.system.name` with `OTEL_SEMCONV_STABILITY_OPT_IN=database` |
   | SqlClient metric | none | `db.client.operation.duration` (meter `OpenTelemetry.Instrumentation.SqlClient`; the keys SqlClient writes, no `db.system`) |
   | Npgsql, MySqlConnector | not subscribed (no span, no metric) unless the app added the sources | spans and metrics through `AddOtelHelperSql()`. Npgsql 10 spans: `db.system.name=postgresql`, `db.query.text`, `db.namespace`, plus `db.system=postgresql` from the helper. MySqlConnector 2.6 spans (its legacy conventions by default): `db.system=mysql`, `db.statement`, plus `db.system.name=mysql` and `db.query.text` from the helper; with `OTEL_SEMCONV_STABILITY_OPT_IN=database` only the new keys |
   | Npgsql / MySqlConnector metric attributes | — | the pool name (`db.client.connection.pool.name`, `pool.name`) is dropped by a view (an unnamed pool is named after its connection string, `SSL Password` / `Certificate Password` included); an allowlist of semconv keys is kept, so pools are merged |
   | failed DB span status | SqlClient 1.15.2: the exception message as description | `ERROR` without a description for SqlClient, Npgsql and MySqlConnector (A25); for MySqlConnector in what the helper's exporters send (it sets the status after the span ended); `error.type` as each driver writes it (Npgsql the SQLSTATE, MySqlConnector the exception type, or the error number with the stable conventions) |
   | query text | SqlClient sanitized upstream | also Npgsql and MySqlConnector: literals → `?`, comments dropped (`SELECT * FROM t WHERE a = 'x' -- c` → `SELECT * FROM t WHERE a = ? `); a PostgreSQL string with a backslash drops the rest of the text |
   | connection strings and bound values in spans | — | `db.connection_string` and `db.query.parameter.*` removed; password keys of `db.npgsql.data_source` written `REDACTED` |
   | `exception` event | the database's error text (message and stack trace) | only `exception.type` — the detail is in a correlated log record (telemetry item 24, ADR-014) |

   Check: span queries on `db_system` or `db_system_name` now see every .NET
   driver (both keys by default); metric queries on `db_system` see none of the
   .NET driver metrics, and `db_system_name` misses MySqlConnector's pool
   metrics. Per-pool Npgsql / MySqlConnector series are merged (no pool label).
   Telemetry item 6 marked the SqlClient span-name change from
   `db.query.summary` `[TO VERIFY C14a]`: not measured in C14a (no SQL Server
   in the test setup); it stays as the SqlClient CHANGELOGs (1.20.0, 1.20.2)
   state it.

   *Measured 2026-11-12 (task C19; Microsoft.Data.SqlClient 5.2.2 and
   instrumentation 1.20.2 on SQL Server 2022, `mcr.microsoft.com/mssql/server:2022-latest`):*
   the span name is `db.query.summary` — delimited and multi-part identifiers
   kept as written (`SELECT [dbo].[probe_items]`,
   `SELECT [master].[dbo].[spt_values]`), `TRUNCATE TABLE dbo.probe_items`,
   `INSERT dbo.probe_items`, `EXECUTE sp_who`, a bare `SELECT` with no table;
   `db.query.text` has every literal as `?` (strings, `N'…'`, numbers, `0x1F`,
   `nvarchar(50)` → `nvarchar(?)`, `IN ('a', 'b')` → `IN (?)`), comments
   dropped, a bound parameter kept as `@s`; no literal reached traces, metrics
   or logs in either semconv mode. The 0.2.x (instrumentation 1.15.2) names
   were not measured against these.

24. **DB exception message and stack trace moved from span events to a
   correlated log record** (task C14a round 2, owner decision
   [ADR-014](https://github.com/StaffOps/otel-libs/blob/main/specs/decisions/ADR-014-exception-detail-in-correlated-logs.md)).
   Before (0.2.x): a failed SqlClient span's `exception` event carried
   `exception.message` and `exception.stacktrace` (Npgsql and MySqlConnector
   were not instrumented). After: on failed SqlClient, Npgsql and
   MySqlConnector spans the event keeps only `exception.type`; one log record
   (category `StaffOps.OtelHelper.Database`, level Error, body = the message,
   attributes `exception.type`, `exception.message`, `exception.stacktrace`)
   carries the span's `trace_id` / `span_id` on OTLP, or `trace_id` / `span_id`
   fields on the stdout fallback line. Check: Tempo queries or alerts on
   `event.exception.message` of DB spans find nothing — search the logs
   (`{service_name="…"} | json | logger="StaffOps.OtelHelper.Database"` on the
   stdout fallback, or by trace id); log volume grows by one record per failed
   statement; logs may now hold the data values the error text quotes.
   MySqlConnector events seen by an application's own exporter keep the detail
   (added after the span ended; the helper's exporters handle them).
   *Round 3:* the record's time is the exception event's time; every stdout
   fallback line written while a span is current now carries `trace_id` and
   `span_id` right after `logger` (contract A23 amendment; an attribute of
   either name is dropped). The MySqlConnector case is an ADR-014 exception:
   export through the helper or use the Collector rule in HOW-TO §14.
   MySqlConnector spans also get `db.namespace` / `server.address` /
   `server.port` from `db.name` / `net.peer.*`, and lose `db.user` in every mode. Driver
   metrics: an application `Drop` view on an `Npgsql` / `MySqlConnector`
   instrument no longer drops it (the helper's view adds its own stream; use
   `OTEL_HELPER_DISABLED_METRICS`), and pools are merged (no pool label,
   unlike the semantic conventions).

25. **Redis spans** (task C14b, contract A26, R10; design O8 (b), D-NET15).
   `OpenTelemetry.Instrumentation.StackExchangeRedis` 1.15.1-beta.1 →
   1.20.1-beta.1 (task C3); measured on 1.20.1-beta.1 with StackExchange.Redis
   2.6.122; the 0.2.x column is upstream's behavior as documented, not
   measured on 1.15.1-beta.1. Before (0.2.x) → after:

   | Input | 0.2.x | 0.3 (this branch) |
   |---|---|---|
   | `AddOtelHelperRedis()` (multiplexer from DI) | provider build threw, no Redis span | spans for the registered multiplexer (API item 16) |
   | default span keys | legacy only (`db.system=redis`, `db.statement` = the command) | also `db.system.name=redis`, `db.operation.name` (the command, `SET`) and `db.query.text` (from `db.statement`), added by the helper (owner decision O8 (b), 2026-11-11; R10 as Go and the SQL drivers); `db.namespace` only with `database/dup` or `database` in the process environment |
   | `OTEL_SEMCONV_STABILITY_OPT_IN=database` | the instrumentation's new keys only | the same: no `db.system`, `db.statement`, `db.redis.database_index` (the helper removes them if the instrumentation wrote them), `db.query.text` sanitized |
   | `SetVerboseDatabaseStatements` | the key or the Lua script in `db.statement` (`SET orders:42`) | the command and one `?` (`SET ?`, `EVAL ?`); also `db.query.text` |
   | failed command | not marked ERROR (no status, `error.type` or `exception` event) | unchanged (upstream; README gap row): error ratios read 0% for .NET Redis |
   | `CreateBatch` commands | no span | unchanged: StackExchange.Redis does not profile batches |
   | `exception` event from an `Enrich` callback | message and stack trace on the span | only `exception.type`; the detail in the `StaffOps.OtelHelper.Database` log record (ADR-014) |

   Check: span queries on `db_system_name="redis"` and `db_operation_name`
   now see .NET Redis spans by default; Redis error counts cannot come from
   .NET Redis span status (count in the application); span names are the
   command (`SET`), a transaction is one `EXEC` span, batches none.

26. **AWS spans and URL query redaction** (task C14c, contract A27, A28;
   design O3, D-NET14; ADR-014). `OpenTelemetry.Instrumentation.AWS` 1.15.1 →
   1.20.3 (task C3; AWS SDK for .NET v4); measured on 1.20.3 with AWSSDK.Core
   4.0.3.3 against a local fake endpoint and DynamoDB Local 2.6.1; the 0.2.x
   column is upstream's behavior at 1.20.3 without the helper's rules, not
   measured on 1.15.1. Before (0.2.x) → after:

   | Input | upstream, no helper rules (not measured on 1.15.1) | 0.3 (this branch) |
   |---|---|---|
   | spans of one AWS call | `<Service>.<Operation>` CLIENT span, plus an HttpClient span (its `url.full` path is the S3 key) and the SDK's `HttpRequest` / `CredentialsRetrieval` internal spans | the CLIENT span only (suppression, API item 17) |
   | failed call status | `ERROR` with the exception message as description | `ERROR` without description |
   | `error.type` | absent | the AWS error code, else the modeled exception name (`QueueDoesNotExist`), else a non-SDK error's class (`HttpRequestException`), else `_OTHER` |
   | `aws.s3.key` | the request's `Key` | removed (also `aws.s3.copy_source`, `aws.s3.delete`, `aws.dynamodb.item_collection_metrics` if present) |
   | `exception.message` / `exception.stacktrace` span attributes (AWSSDK.Core) | present | removed |
   | `exception` event | message and stack trace | only `exception.type`; the detail in one ERROR record of category `StaffOps.OtelHelper.Aws` with the span's ids (ADR-014) |
   | HttpClient child of an early-built client or of the app's own first `AddAWSInstrumentation()` | `url.full` path = bucket and object key | path replaced with `/` (scheme, host, port, redacted query kept) |
   | `error.type` set by an `Enrich` callback on an AWS span | kept | replaced by the helper's value (the helper owns it) |
   | URL query, upstream redaction on | `Redacted` / `?*` | unchanged (O3) |
   | URL query, upstream redaction turned off | values as sent | the ten contract names `REDACTED`, the rest as sent (also for a `Uri` value) |

   Check: dashboards or alerts on the AWS span status description, on
   `aws.s3.key` or on `event.exception.message` of AWS spans find nothing —
   use `error.type` / `aws.error_code` and the `StaffOps.OtelHelper.Aws`
   records; traces of AWS calls have one span per call (no HTTP child);
   log volume grows by one record per failed AWS call, and logs may now hold
   the request literals DynamoDB quotes, item values or an SNS phone number
   from a failed publish: treat the log pipeline as sensitive.
27. **Profiling start, warning and span link** (task C15, N11, design D-NET5;
   measured 2026-11-12 with the native Pyroscope profiler 0.14.5 on
   `linux/amd64`). Before (0.2.x) → after:

   | Input | 0.2.x | 0.3 (this branch) |
   |---|---|---|
   | when the profiler starts | at `AddOtelHelperProfiling()` | at host start, only when every check passes |
   | a prerequisite missing: the warning | an `ILogger` warning of category `OtelHelper.Profiling` (into the app's log pipeline, OTLP included) | one line on standard error: `otelhelper: WARN profiling prerequisites not met (<items>): the helper does not start the Pyroscope profiler and spans get no pyroscope.profile.id; …` (no `ILogger` record) |
   | a prerequisite missing: root spans | `pyroscope.profile.id` written anyway (the span processor was always added) | no `pyroscope.profile.id` |
   | a prerequisite missing: standard output | without the native library, Pyroscope's multi-line `[Profiler] Failed to load Pyroscope.Profiler.Native.so : System.DllNotFoundException: …` text (measured when its API is called) | nothing (the API is not called) |
   | checks | `CORECLR_ENABLE_PROFILING` (`1` or `true`), `PYROSCOPE_PROFILING_ENABLED` (`1` or `true`), `PYROSCOPE_SERVER_ADDRESS` | also `CORECLR_PROFILER` (the Pyroscope CLSID), the profiler path (architecture-specific variable first, an existing file), `LD_PRELOAD` on Linux; `CORECLR_ENABLE_PROFILING` exactly `1`; Pyroscope's boolean rule for its switch |
   | the start throws | the exception escaped `AddOtelHelperProfiling()` | one `otelhelper: ERROR … error.type=<type>` line; the host starts |
   | everything met | profiler started, root spans tagged | the same (no helper line) |

   Check: alerts or queries on log records of category `OtelHelper.Profiling`
   find nothing — collect the container's standard error; a dashboard that
   links traces to profiles through `pyroscope.profile.id` sees the attribute
   only on services whose profiler is configured; a deployment that set
   `CORECLR_ENABLE_PROFILING=true` never loaded the profiler (measured) and now
   gets the warning.

28. **Deprecated variables warn** (task C16, contract D8, R8). 0.2.x read
   `SERVICE_NAME`, `ENVIRONMENT`, `OTEL_HELPER_SAMPLE_RATIO` and
   `OTEL_HELPER_DISABLED_SIGNALS` without a word, and accepted
   `OTEL_HELPER_EXTRA_INSTRUMENTATION` without effect. Now each one that is set
   (empty or whitespace only counts as unset) writes one `otelhelper: WARN` line
   on standard error, once per container, also when a standard variable or
   code wins over it; the value is never printed. The four deprecated variables
   keep their 0.3 effect until 1.0, which removes them. Migrate to:

   | Variable | Use instead |
   |---|---|
   | `SERVICE_NAME` | `OTEL_SERVICE_NAME` |
   | `ENVIRONMENT` | `OTEL_RESOURCE_ATTRIBUTES=deployment.environment.name=<value>` |
   | `OTEL_HELPER_SAMPLE_RATIO` | `OTEL_TRACES_SAMPLER=parentbased_traceidratio` and `OTEL_TRACES_SAMPLER_ARG=<ratio>` |
   | `OTEL_HELPER_DISABLED_SIGNALS` | `OTEL_TRACES_EXPORTER` / `OTEL_METRICS_EXPORTER` / `OTEL_LOGS_EXPORTER` `=none` |
   | `OTEL_HELPER_EXTRA_INSTRUMENTATION` (no effect) | the packages `StaffOps.OtelHelper.Sql`, `.AWS`, `.Redis` |

   Check: the container's standard error lists every deprecated variable a
   chart still sets; remove it after setting the replacement.
   The fifth D8 deprecation, a schemeless endpoint with `http/protobuf`, warns
   since task C7a: see item 16.

29. **Log records no longer carry the `SpanId`, `TraceId`, `ParentId`
   attributes** (task C17, design D-NET10 (g); measured 2026-11-12 with
   `otel/opentelemetry-collector-contrib` 0.160.0). Under the generic host
   (`Host.CreateApplicationBuilder`, `WebApplication.CreateBuilder`) the logger
   factory's activity-tracking scope was exported as attributes, repeating the
   record's own trace context. Before (0.2.x) → after:

   | Record written inside an activity | 0.2.x | 0.3 (this branch) |
   |---|---|---|
   | worker (`Host.CreateApplicationBuilder`) | `{OriginalFormat}`, `SpanId`, `TraceId`, `ParentId` + the record's trace_id/span_id | `{OriginalFormat}` + the record's trace_id/span_id |
   | ASP.NET Core request | the above + `ConnectionId`, `RequestId`, `RequestPath` | `{OriginalFormat}`, `ConnectionId`, `RequestId`, `RequestPath` + the record's trace_id/span_id |
   | an application scope with a `SpanId` key | exported | exported (unchanged) |
   | `ActivityTrackingOptions.Tags` / `Baggage` scopes | exported | exported (unchanged) |

   Check: query the record's own OTLP `trace_id`/`span_id` fields (the log
   backend's trace correlation) instead of the attributes; Loki
   structured-metadata or LogQL queries on `SpanId`/`TraceId`/`ParentId` stop
   matching, and so do Collector rules that read them. Other logging providers
   (console, third-party) still get the scope.

30. **Moving to the .NET 9+ runtime** (added 2026-11-12, task C18; design
   "Migration guide inputs" item 14). Not a helper change: it follows the
   runtime, for any helper version (a `net8.0` app under roll-forward
   included), and is already listed in the `0.2.1` notes. On the .NET 9+
   runtime the runtime metrics come from the built-in `System.Runtime` meter
   (`dotnet.*`, e.g. `dotnet.gc.collections`, instead of
   `process.runtime.dotnet.*`); the HttpClient `url.full` query is redacted as
   `?*` (the .NET 8 runtime writes `?key=Redacted`), userinfo removed; ASP.NET
   Core 10 adds the `Microsoft.AspNetCore.Authorization`, `.Authentication`,
   `.Identity` and `.MemoryPool` meters. The `0.3.0-rc.1` packages target
   `net8.0` (`dotnet/README.md` ".NET 10 Note"); task C0 retargets to
   `net10.0` and adds the section for consumers still on the .NET 8 runtime.

31. **The helper's own OTLP exports leave the HttpClient metrics** (added
   2026-11-15, task C19 fix round 1; design D-NET2 note). Before (this branch
   until C19; 0.2.x not measured, it exported through the SDK's default
   HttpClient the same way): each export POST of the helper — traces, metrics
   and logs, gRPC and http/protobuf — was recorded on the `System.Net.Http`
   meter the helper exports, as `http.client.request.duration` with the
   Collector's `server.address` / `server.port` (measured: 45 points in 10 s
   at a 2 s metric interval, with no application `HttpClient` call; and in
   `http.client.active_requests` and the connection metrics with the HTTP
   opt-in switch). After: the export clients record on a private meter the
   helper never exports; only application requests remain. Check: dashboards
   or SLOs on `http_client_request_duration_seconds` that showed the Collector
   as a dependency lose those series; `dns_lookup_duration_seconds` still
   includes the exporter's lookups.

### Collector / platform prerequisites (before rolling 0.3.0 out)

Owned outside this repo (design D11); each item blocks the rollout, not the rc:

1. Tail sampling: a default branch for spans **without**
   `deployment.environment.name` at the PRD rate (ADR-003).
2. Tail sampling: the `debug=true` policy combined (`and`) with an environment
   allow-list and a `rate_limiting` sub-policy, so a debug-enabled PRD service
   cannot force 100% retention of every trace it touches (ADR-006). This
   covers every language: Go and Python 0.3 mark spans with no parent or a
   remote parent, and .NET 0.2.x marks entry spans (no in-process parent,
   which includes spans continuing a remote trace) and prepends `debug=true`
   to the propagated tracestate.
3. Gateway: `loadbalancingexporter` with `routing_key: traceID`;
   `decision_wait` ≥ the observed p99 trace duration (measure it first); the
   sampled-decision cache enabled for late spans (ADR-006 relies on it).
4. Charts: set `OTEL_SERVICE_NAME` and `OTEL_RESOURCE_ATTRIBUTES` with
   `deployment.environment.name`. Do **not** set `service.instance.id` for
   multi-worker containers (design D4); single-process pods may use the
   semconv K8s recipe.
5. Istio: mesh tracing at 100% or disabled — it interacts with the
   ParentBased sampler (ADR-002).
6. VictoriaMetrics OTLP ingest promotes every resource attribute to a label:
   use `-opentelemetry.ignoreResourceAttributes` for volatile attributes (e.g.
   `process.pid`); keep `service.instance.id` (design D4).
7. A Collector `filterprocessor` dropping health spans, as defense in depth
   (design D5).
8. Consumers using portless gRPC URLs: add an explicit `:4317` (design D1.b
   warning).
9. OTLP endpoints behind a redirect (added 2026-11-18, task A31): every
   language refuses OTLP redirects, so an endpoint reached through an
   HTTP→HTTPS redirect, a path rewrite or a load balancer answering a `3xx`
   loses that signal (one ERROR per signal and status code). Point
   `OTEL_EXPORTER_OTLP[_<SIGNAL>]_ENDPOINT` at the final URL before the
   rollout.

### .NET

No changes in this release. .NET stays on 0.2.x; the 0.3 contract and the
.NET backlog (`specs/config-contract-v0.3/tasks.md`, Phase C) land later.

Phase C work on this branch (no .NET release yet; the first will be
`dotnet/v0.3.0-rc.1`, spec
[`specs/dotnet-otel-helper/`](https://github.com/StaffOps/otel-libs/tree/main/specs/dotnet-otel-helper)):

- **.NET: `StaffOps.OtelHelper.Kafka` (new opt-in package, task MX11,
  2026-12-12; specs/messaging-instrumentation, MQ-D2/MQ-D3/MQ-D24).**
  Helper-owned Kafka spans for `Confluent.Kafka` 2.11 to 2.x (range
  `[2.11.0,3.0.0)`: 2.11.0 is the first client whose bundled librdkafka needs
  no JoinGroup v0, which Apache Kafka 4.0 removed). The ConfluentKafka contrib
  package is not used.
  - Enable with `AddOtelHelperKafka()` (with `AddOtelHelper()`); build clients
    with `new OtelHelperProducerBuilder<K,V>(config, KafkaOptions?)` and
    `new OtelHelperConsumerBuilder<K,V>(config, KafkaOptions?)`. A producer
    built with a plain `ProducerBuilder` gives no span and propagates nothing.
  - Send: one PRODUCER span `send {topic}` per `ProduceAsync` /
    `Produce(…, handler)`, with partition and offset after the acknowledgement,
    `server.address` / `server.port` from the first `bootstrap.servers` entry
    (never its userinfo) and `messaging.client.id` when configured. A failed
    send or delivery report ends ERROR with the Apache Kafka error name
    (`MESSAGE_TOO_LARGE`, not the .NET enum name) or librdkafka's local name
    (`_MSG_TIMED_OUT`), and writes no record (the error goes to the caller).
    `traceparent`, `tracestate` and `baggage` (OpenTelemetry `Baggage.Current`)
    are injected into a copy of the message, so `DeliveryResult.Message` is the
    helper's copy. `Activity.Current` is restored on the caller after
    `Produce`, and on the client's delivery thread around the span's end.
    With `dotnet.producer.enable.delivery.reports=false` the span ends when
    the call returns, without partition or offset; with
    `dotnet.producer.enable.background.poll=false` it stays open until the
    application polls.
  - Process: `consumer.ProcessAsync(result, handler)` (or `Process`, or
    `KafkaMessaging.ProcessAsync` without a helper consumer) gives a CONSUMER
    span `process {topic}`, a child of the producer's context with a link to
    it (link-only option: `KafkaOptions.LinkOnly` / `KafkaProcessOptions`),
    the handler running with the extracted baggage. A handler exception ends
    ERROR with its D15 `error.type` and writes one record in category
    `StaffOps.OtelHelper.Failure`; the caller's cancellation stays Unset.
  - Outbox and links: `KafkaMessaging.StoreContext()`,
    `using (KafkaMessaging.BeginOutbox(stored))` (the send span is a child of
    the stored context and links to the relay span; an invalid map writes one
    diagnostics line per reason, then at most one every five minutes with a
    count) and `using (KafkaMessaging.BeginSendLinks(links))`.
  - Metrics on the meter `StaffOps.OtelHelper.Kafka`, sampled or not, with
    the span current (exemplars): `messaging.client.operation.duration`,
    `messaging.client.sent.messages`, `messaging.client.consumed.messages`,
    `messaging.process.duration`. Scope `StaffOps.OtelHelper.Kafka`, schema
    URL 1.45.0. `kafka.message.key` only with `KafkaOptions.RecordMessageKey`.
  - Limits: a send still pending when the producer is disposed never ends
    its span (Confluent.Kafka drops its delivery reports): call `Flush`
    first. A producer from `DependentProducerBuilder(handle)` gives no spans
    (only `OtelHelperProducerBuilder` builds the decorator).
  - The handler's `Baggage.Current` is its own: the message's baggage never
    reaches the caller or a concurrent flow (if OpenTelemetry's baggage slot
    is missing, the handler runs without it and one line says so).
  - `KafkaMessaging` and `RabbitMQMessaging` share one scope API:
    `StoreContext()` returns `IReadOnlyDictionary<string,string>`,
    `BeginOutbox(stored)` accepts null, `BeginSendLinks` takes an
    `IEnumerable<ActivityLink>?` or `params ActivityLink[]`.
  - One diagnostics line when the contrib's
    `OpenTelemetry.Instrumentation.ConfluentKafka` source emits spans in the
    process.
  - Parity: the 16 `kafka_message` cases run on .NET (`pass`).
- **.NET: `StaffOps.OtelHelper.RabbitMQ`** (specs/messaging-instrumentation task MX12, A63): RabbitMQ instrumentation for
  RabbitMQ.Client `[7.3.0, 8.0.0)`, helper-owned spans (scope `StaffOps.OtelHelper.RabbitMQ`, schema 1.45.0, semantic
  conventions v1.45 keys only). RabbitMQ.Client's native `ActivitySource`s are not subscribed.
  - `services.AddOtelHelperRabbitMQ(o => o.LinkOnly = …)`: subscribes the package's source and meter through
    `AddOtelHelper`'s additional lists and warns once when another component enables RabbitMQ.Client's native spans. It
    configures no `ConnectionFactory`.
  - `factory.UseOtelHelper()` (before the factory's first connection): a no-output propagator in
    `ConnectionTracingOptions`, so native spans never overwrite the helper's `traceparent`.
  - `connection.CreateOtelHelperChannelAsync()` (or `channel.WithServerAddress(host, port)`): records the configured
    broker address for `server.address` / `server.port`.
  - `channel.PublishAsync(...)`: PRODUCER span `publish {exchange}` (`amq.default`), context and baggage injected into a
    copy of the properties and headers; with publisher confirmation tracking the span includes the confirm.
    `error.type`: `broker-nack`, `no-route` (a returned mandatory message), the AMQP name of a channel/connection close
    (`channel-error` for a normal close). No record for a send failure.
  - `channel.ProcessAsync(RabbitMQDelivery, handler, options)` and the consumer decorator
    `OtelHelperAsyncConsumer(inner, queue)`: CONSUMER span `process {queue}`, child of the creation context with links
    (link-only option), extracted baggage for the handler, ERROR + one `StaffOps.OtelHelper.Failure` record for a
    handler exception, Unset for the caller's cancellation. The handler gets a `Baggage.Current` of its own; if the
    OpenTelemetry baggage slot is missing (a future OpenTelemetry .NET), it runs without the message's baggage and one
    diagnostics line says so, never leaking it to other flows.
  - `channel.NackAsync` / `RejectAsync`: `otelhelper.messaging.settlement` / `otelhelper.messaging.requeue` on the
    active process span (`multiple`, tag 0 = all outstanding), set before the client call as in Go; the status is
    unchanged.
  - `RabbitMQMessaging.StoreContext()`, `BeginOutbox(stored)`, `BeginSendLinks(links)`, `BeginSendTemplate(template)`.
  - The four messaging metrics (`messaging.client.operation.duration`, `messaging.client.sent.messages`,
    `messaging.client.consumed.messages`, `messaging.process.duration`), sampled or not, with the template (else the
    exchange), never the routing key.
  - `RabbitMQQueueDepth.Register(connection, virtualHost, queues)`: gauge `otelhelper.rabbitmq.queue.messages`
    (passive declare, 2 s bound per collection). Unregister or dispose it before closing the connection; registrations
    are collected one after the other, so N hanging reads can hold a collection for N × the timeout.
  - Parity: the 18 `amqp_message` cases pass for .NET.
  - `AddOtelHelperRabbitMQ()` warns once when another component enables RabbitMQ.Client's native spans; its guard
    listener costs RabbitMQ.Client a per-message trace-header parse (no span, no header write).
  - CI packs eight `StaffOps.OtelHelper*` packages with `StaffOps.OtelHelper.Kafka`.
- **.NET: `StaffOps.OtelHelper.Mongo` (new opt-in package, tasks MT9a/MT9b,
  2026-12-11; specs/mongodb-instrumentation, MG-D7).** `AddOtelHelperMongo()`
  plus `MongoClientSettings.WithOtelHelper()` for `MongoDB.Driver` 3.9 to 3.x
  (range `[3.9.0,4.0.0)`, owner ruling 2026-12-11: 3.7 and 3.8 bring in
  Snappier 1.0.0 (GHSA-pggp-6c3x-2xmx) and 3.7 to 3.8.1 SharpCompress 0.30.1
  (GHSA-6c8g-7p36-r338)). The rules apply only with `AddOtelHelperMongo()`:
  a `MongoDB.Driver` source added without it keeps the driver's own spans
  untouched (owner ruling 2026-12-11).
  - Spans come from the driver's own `MongoDB.Driver` activity source (scope
    `MongoDB.Driver`, owner Q17); the helper rewrites them: one CLIENT span per
    operation, command spans not exported, orphan `getMore` and change-stream
    resume `aggregate` promoted to operation spans, `killCursors` /
    `endSessions` dropped.
  - `server.address` is the configured address; retried attempts become
    `otelhelper.db.attempt_failed` events, read from a command-event
    subscriber that `WithOtelHelper()` adds through `ClusterConfigurator`
    (an existing configurator is chained).
  - Failures end ERROR with the server code in `db.response.status_code` /
    `error.type` (lowest-index write error first, write-concern errors on
    commit) and one record in category `StaffOps.OtelHelper.Mongo`; its text
    is the driver's exception message (a duplicate-key message quotes the key,
    in the record only, never on the span). For a collection bulk the record's
    `exception.type` is the driver-internal
    `MongoDB.Driver.Core.Operations.MongoBulkWriteOperationException`, not the
    exception the caller catches. Cancellation and aborts stay Unset. A failed
    write retry reports the last attempt's error unless it is labelled
    `NoWritesPerformed`.
  - `db.operation.batch.size` (requests sent) is set on failed and cancelled
    bulks too (owner ruling 2026-12-11), never for insert-only bulks, which
    the driver does not tell apart from `InsertMany`.
  - `db.client.operation.duration` on the meter `StaffOps.OtelHelper.Mongo`,
    with exemplars from the operation span.
  - A failed sensitive command (`createUser`, `updateUser`) gives a record
    with an empty body and `exception.message`, its type and codes, and no
    stack (MG3/MG5; fixed with MT9c, 2026-12-11).
  - Parity (MT9c): the .NET driver runs the `mongo_command` kind; the 29
    `xfail:MT9c` cases and `mongo.client_bulk_error_batch_size` pass; five
    recorded differences stay skipped (driver scope, no `getMore` link on a
    promoted span, no batch size on insert-only bulks, no code for a
    sensitive command).
  - From the k8s01 run mt7a (2026-12-11): the driver's `transaction` span is
    made INTERNAL with status Unset, so it adds no `unknown` node to the
    service graph (owner ruling; through the non-public `Activity.Kind`
    setter, as the OpenTelemetry .NET instrumentations do; without it the
    span is not exported and one warning says so). A failed sensitive command
    carries `network.peer.*`. `exception.type` is no longer a span attribute:
    a failed span has one `exception` event with the type only, as in the
    other languages.
  - CI and release (MT9d): the second .NET leg runs MongoDB.Driver 3.14.1
    (the first the 3.9.0 floor), and `publish-dotnet-release` packs and checks
    six `StaffOps.OtelHelper*` packages.
  - Core: `DbSpanRules` recognises `MongoDB.Driver`; `DisabledTracers` treats
    it as an opt-in source (a matching pattern warns, the source stays); the
    driver's source is subscribed only while a Mongo lease exists, never for
    SQL alone. Helper failures fail closed (command spans dropped, exception
    text and `db.mongodb.lsid` stripped) and are reported once through the
    diagnostics sink.
- **.NET: `TelemetryOptions.DisabledTracers` turns off named
  `ActivitySource`s (specs/scope-filter, A65, task SFT7, 2026-12-10).**
  - Globs (`*`, `?`) on the whole source name, letter case ignored with
    `OrdinalIgnoreCase`, as the SDK compares exact source names. Wildcard
    items the SDK matches with a case-insensitive regex can differ for some
    non-ASCII letters.
  - A matching service-name source, exact `AdditionalActivitySources` item,
    or identical wildcard item is not subscribed. `StartActivity` returns
    `null` and `Activity.Current` stays the caller's, so an `HttpClient` call
    inside a Kiota request parents to your span. Kiota for .NET uses
    `Microsoft.Kiota.Http.HttpClientLibrary`, `Microsoft.Kiota.Abstractions`
    and `Microsoft.Kiota.Authentication.Azure`.
  - Never disabled, and warned: `StaffOps.OtelHelper.*`, and the `Npgsql` /
    `MySqlConnector` sources whose meter is in `AdditionalMeters`.
  - Not removed, and warned: different wildcard items, and sources that
    instrumentation packages subscribe (`Microsoft.AspNetCore`,
    `System.Net.Http`, gRPC client, SqlClient, Redis, `AWSSDK.*`); so server
    spans and the server failure record stay.
  - One INFO line `disabled tracers:` at start. A null item fails host start.
    No environment variable. Traces only.
  - Under a disabled source, `Failures.RecordFailure(e)` marks the parent
    activity ERROR (the `Activity.Current` fallback); `WithSpan` does not.
    The .NET `scope_filter` parity cases now pass.
- **.NET (fixed, task A60, 2026-12-02; not in `0.3.0-rc.4`): the exemplar of
  the helper's `db.client.operation.duration` is the command's own DB span.**
  In rc.4 the points of successful Npgsql statements named the parent span
  (demo: `demo.order.process`, 17 of 20 resolved exemplar spans not a DB
  CLIENT span); only failures named the DB span, and MySqlConnector's
  deferred points had none. Npgsql stops a successful command's activity in
  the caller's flow, after `Activity.Current` is back on the parent, and the
  SDK takes the exemplar from `Activity.Current`. When the driver starts an
  activity, the helper now builds a small execution context that holds only
  that activity as current (no async-local value of the caller's flow is kept
  alive) and records every point inside it, MySqlConnector's deferred ones
  and commands run under `ExecutionContext.SuppressFlow()` included. Under
  the default `trace_based` filter an unsampled command's point has no
  exemplar. Also fixed (since A55): a command the sampler dropped under a
  recorded parent in the same process inherited the parent's `Recorded` flag,
  so it was exported and given an exemplar; the helper now clears the flag on
  the activities it forces. A MySqlConnector command stopped under
  `SuppressFlow` no longer raises a false "point could not be recorded"
  warning. That warning now reads "a db.client.operation.duration point
  could not be recorded, or was recorded without its exemplar": it also
  reports an `Activity.CurrentChanged` handler that throws while the helper
  builds the context (the exception never reaches the driver). SqlClient's
  duration (upstream's instrument) still names the parent span. Design D16,
  amendment "Amended 2026-12-02 (A60, owner)"; tests
  in `DbOperationDurationTests.cs` and `SqlDriverIntegrationTests.cs`.
- **.NET: release candidate `0.3.0-rc.5` (tag `dotnet/v0.3.0-rc.5`,
  2026-12-02).** It carries A60 (the `db.client.operation.duration` exemplar
  names the command span; owner: fixed before the combined re-soak). The five
  packed projects declare `<Version>0.3.0-rc.5</Version>`.
  - **Checked before the tag** (`testing/verify.sh --release --only dotnet
    --only demo-dotnet --only e2e`):
    - .NET suite with the parity release gate: 2384/2384, line coverage
      98.22 %, branch 96.92 %;
    - .NET demo 159/159;
    - e2e smoke: 64/64.
  - `0.3.0-rc.4` stays published (fix forward).
- **.NET: release candidate `0.3.0-rc.4` (tag `dotnet/v0.3.0-rc.4`).** It
  carries C0 (`net10.0` only) and everything since rc.3: A55 and A57, and the
  shared changes of the pre-release batch. The five packed projects declare
  `<Version>0.3.0-rc.4</Version>`.
  - **Checked before the tag:**
    - pack: exactly five `StaffOps.OtelHelper*` packages, `lib/net10.0/` only;
    - `testing/verify.sh --release --only dotnet`: 2371/2371, line coverage
      98.26 %, branch 96.87 %; .NET demo 159/159;
    - e2e smoke: 64/64 across the four languages.
  - `0.3.0-rc.3` (net8.0) stays published (fix forward).
- **Release candidates of the pre-release batch (2026-12-01):**
  - Python `0.3.0rc3` (tag `v0.3.0-rc.3`), the first under the name
    `staffops-otel-helper` (ADR-011).
  - Go `0.3.0-rc.3`:
    - `go/v0.3.0-rc.3` first;
    - then `go/ext/{otelaws,otelredis,otelsql}/v0.3.0-rc.3`, on the commit
      where `ext/otelsql` requires core `v0.3.0-rc.3`. The Python tag goes on
      that commit too: on a `v*` tag, CI makes the ext-without-replace step
      blocking.
  - Node.js `0.3.0-rc.2` (tag `nodejs/v0.3.0-rc.2`, npm dist-tag `next`).
    `nodejs/demo` and the examples move to rc.2 after the publish. Until then
    the CI `demo-node` job is red (owner, 2026-12-01).
  - .NET `0.3.0-rc.4`, as above.
  - **Checked before the tags with `testing/verify.sh --release`:**
    - Go and go-ext;
    - Python 3.10 lower (2014 passed), 3.13 lower (2013) and 3.13 latest
      (2020); coverage at least 97 %;
    - Node.js (1169 passed, release gate);
    - .NET.

    E2e smoke: 64/64.
- **.NET: release candidate `0.3.0-rc.3` (tag `dotnet/v0.3.0-rc.3`,
  2026-11-30).** It carries C20–C23 (next item). The five packed projects
  declare `<Version>0.3.0-rc.3</Version>`, and the `publish-dotnet-release`
  job publishes them to GitHub Packages.
  - **Checked before the tag:**
    - pack: exactly five `StaffOps.OtelHelper*` packages;
    - .NET smoke: 16/16;
    - `testing/verify.sh --release --only dotnet`: 2166/2166, line coverage
      98.2 %, branch 96.49 %;
    - no `xfail` or `skip:phase-c` .NET parity status.
  - The .NET re-soak runs on this rc.
  - `0.3.0-rc.2` stays published (fix forward).
- **.NET parity with Go, Python and Node.js: failure helper, exception detail
  in logs, A42 (tasks C20–C23, owner 2026-11-30).** The D10 code freeze is
  opened for the .NET library only. A new .NET rc and a separate .NET re-soak
  follow before .NET 0.3.0 final. The re-soak runs all four languages, with
  Go, Python and Node.js at their `soak/<run>` images, and judges only the .NET
  cells.
  - **Added: `ActivitySource.WithSpan` / `WithSpanAsync` and
    `Failures.RecordFailure`** (C23, the .NET part of A45; ADR-016, design D15,
    D-NET17).
    - A failure sets the span to ERROR with no description, adds `error.type`
      and no `exception` event.
    - It writes one ERROR log record (category `StaffOps.OtelHelper.Failure`)
      with the message and stack trace. The record carries the span's
      `trace_id`, `span_id` and trace flags on OTLP and on the stdout fallback,
      whether the span is sampled or not.
    - A success stays Unset, never Ok.
    - A cancellation stays Unset and writes no record. That is an
      `OperationCanceledException` without a `TimeoutException` cause, an
      `AggregateException` made only of cancellations, or gRPC `Cancelled`.
    - A failure that crosses N helper spans writes N records.
    - `exception.Data["otel.error_type"]` overrides `error.type`.
    - Work that returns a null task throws `InvalidOperationException` and
      the span is not marked.
    - Records are written as soon as the container builds its logger or
      tracer provider, so a logs-only process writes them too.
  - **Changed: ASP.NET Core and HttpClient spans no longer carry
    `exception.message` or `exception.stacktrace`** (C20, C21; A37 .NET part,
    ADR-014 decision 4, D-NET18).
    - `RecordException` is now false. Each exception gets one `exception`
      event with its type only. That also holds when the app turns
      `RecordException` back on, and on .NET 9+, where the runtime records its
      own HttpClient event.
    - The ERROR description is dropped on SERVER, HttpClient and gRPC CLIENT
      spans.
    - A failed SERVER span writes one correlated ERROR record, sampled or
      not. A failed span is one where an exception escaped, or a 5xx answered
      with an exception, through `UseExceptionHandler` or the developer page
      as well. An unsampled request's record has OTLP trace flags `00`. The
      record carries:
      - `error.type` (the status code, or `500`);
      - `http.request.method`, honoring `OTEL_INSTRUMENTATION_HTTP_KNOWN_METHODS`;
      - `http.route`;
      - `http.response.status_code`;
      - `rpc.*` when present.
    - There is no record for a cancellation, a 4xx, or a 5xx without an
      exception.
    - Only the container that hosts the request writes the record. If a
      container has a server registered but no ASP.NET Core
      DiagnosticListener, it warns once.
    - CLIENT spans write no record.
    - The helper's HttpClient enricher still calls an enricher the app sets,
      before or after `AddOtelHelper`.
  - **Changed: a 5xx ASP.NET Core SERVER span's `error.type` is the status
    code (`500`)**, as in Go, Python and Node.js (A42). It was the exception
    type name.
    - The framework metric `http.server.request.duration` keeps its own
      `error.type`: the exception type on an unhandled exception, none on a 5xx
      without one.
  - **Changed: the ADR-014 database and AWS records carry their span's trace
    flags on OTLP.**
  - **Known differences:**
    - No helper record for a gRPC server failure. Grpc.AspNetCore catches the
      handler's exception, and its own `ErrorExecutingServiceMethod` log
      carries the detail, without `error.type` or `rpc.*` (C21, owner ruling
      2026-11-30).
    - Kestrel, `ExceptionHandlerMiddleware`, `DeveloperExceptionPageMiddleware`
      and Grpc.AspNetCore keep their own full-exception logs.
  - **Internal:**
    - The parity driver reads `input.traceparent` / `input.tracestate` (C22).
      The case `propagation.traces_disabled_inbound_passed_unchanged` is
      restored, so the fixture has 396 cases.
    - Demo task DE23 updates `verify.py demo` and `expected.json` when the new
      .NET demo images are deployed.
  - **Measured:** .NET suite 2166/2166, line coverage 98.16 %. On the .NET 10
    runtime (roll-forward), the two new test classes ran 73/73. Also passed:
    the .NET e2e smoke (16 OK), the Prometheus scrape check (3/3) and the .NET
    demo tests (114/114).
- **.NET: packages, assemblies and namespace renamed to `StaffOps.OtelHelper*`
  (task C2, ADR-011, N13). BREAKING (source).** Package IDs
  `StaffOps.OtelHelper` and `StaffOps.OtelHelper.{AWS,Redis,Sql,Profiling}`,
  root namespace `StaffOps.OtelHelper`, project folders and
  `dotnet/StaffOps.OtelHelper.sln`; no `OtelHelper` 0.3 compatibility package
  (owner decision O2). Same code and behavior as `0.2.x` (the 179 existing
  test cases pass unchanged, line coverage unchanged at 95.96%). Migration:
  the .NET guide above. CI (`dotnet-test`, `build-lib`, `publish-dotnet`,
  `publish-dotnet-release`), the example `Dockerfile`/`Dockerfile.demo`s and
  `CONSUMING.md` use the new names; `build-lib`, `publish-dotnet` and
  `publish-dotnet-release` fail unless they packed exactly the five
  `StaffOps.OtelHelper*` packages (the release job: each at the tag version).
- **.NET: build hygiene (task C2, N12).** New `dotnet/Directory.Build.props`
  for every project: deterministic build, warnings as errors (no blanket
  `CS1591` exemption; NuGet warnings that depend on the network or on advisory
  data, `NU1801` and `NU1900`–`NU1905`, stay warnings so the tree builds
  offline from a filled cache, as does `NU5104`, stable package with a
  prerelease dependency), and SourceLink for the libraries (the SDK's
  built-in one, with `PublishRepositoryUrl`, `EmbedUntrackedSources` and the
  PDB embedded in the assembly, because GitHub Packages hosts no symbol
  packages). `dotnet/Directory.Build.targets` gives the packable
  `StaffOps.OtelHelper*` projects their package metadata (`Authors`,
  `PackageLicenseExpression`, `PackageProjectUrl`, `RepositoryUrl`,
  `RepositoryType`); tests and examples get none. The CI pack
  steps pass `/p:ContinuousIntegrationBuild=true`. The 26 public members that
  had no XML doc comment (`DeploymentEnvironment` and its values, the
  `TelemetryOptions` `*EnvVar` constants, `ServiceName`, `Environment`,
  `OtelCollectorEndpoint`, `TelemetryOptionsValidator`, `TelemetryExtensions`)
  are documented. The nuspec of every package carries the repository URL and
  commit (before, only the CI pack steps passed `RepositoryUrl` for the core).
  CI `dotnet-test` sets `VSTEST_TESTHOST_SHUTDOWN_TIMEOUT=10000`: vstest
  killed the test host before `coverlet.msbuild` wrote its hit files, so the
  coverage total sometimes dropped below the gate with every test green. The
  example proto's generated namespace is `Examples.Grpc` (was
  `OtelHelper.Grpc`; example code only, the gRPC service names on the wire are
  unchanged).
- **.NET: OpenTelemetry 1.15.x → 1.20.x (task C3, owner decision O6, design
  D-NET1).** Core `OpenTelemetry`, `.Api`, `.Extensions.Hosting`,
  `.Exporter.OpenTelemetryProtocol` 1.20.1; `Exporter.Prometheus.HttpListener`
  1.20.1-beta.1 (was 1.9.0-beta.2); `Instrumentation.AspNetCore`, `.Http`,
  `.Runtime`, `.SqlClient` 1.20.1; `.GrpcNetClient` and `.StackExchangeRedis`
  1.20.1-beta.1; `.AWS` 1.20.3; still `net8.0`. Tests: `Microsoft.Extensions.*`
  8.0.1 (was 9.0.0), `OpenTelemetry.Exporter.InMemory` 1.20.1. Telemetry
  changes: the .NET migration guide above, telemetry part. The Prometheus
  listener keeps the 0.2.x behavior on the new exporter: bound on every IPv4
  address with the `http://+:<port>/metrics/` prefix (the upstream default
  `localhost` is unreachable from other pods, and `Host = "*"` aborts the
  build; no IPv6 bind, as before), no response cache, and
  `OTEL_EXPORTER_PROMETHEUS_HOST`/`_PORT` without effect (the one-time
  warning comes with task C12). Known regression until task C8: an
  `http/protobuf` endpoint that redirects drops all telemetry silently when the
  app registers no `IHttpClientFactory` (migration guide, telemetry row 5).
  New `testing/e2e/dotnet-prom-scrape.sh` (verify step `dotnet-scrape`, CI job
  `dotnet-prom-scrape` on PRs, `main` and `dotnet/v*`, required by
  `publish-dotnet` and `publish-dotnet-release`) scrapes the `dotnet-process`
  example from another container in the text and OpenMetrics formats; four new
  unit tests (`PrometheusListenerTests`, no network needed); suite 183/183,
  line coverage 96.31%.
  The `release` skill has a .NET SDK-bump checklist.
- **.NET: parity runner (task C4, design D-NET12, DN11).** The .NET suite now
  runs every case of `parity/cases.json` in its own process
  (`StaffOps.OtelHelper.ParityDriver`, not packed) against the shared fake
  OTLP receiver, with strict xfail and the release gate; compose service
  `dotnet-tests`, `testing/verify.sh` step `dotnet`, CI `dotnet-test` with the
  receiver. The fixture now records the 0.2 behavior of .NET: 91 `pass`, 252
  `xfail:C<n>`, 13 `skip:C5-no-api`, 12 known-difference skips. No library
  change; suite 571/571 on SDK 8 and on SDK 10 (roll-forward), line coverage
  98.77%.
- **.NET: resolver core (task C5, ADR-013, design D-NET3–D-NET6). BREAKING
  (source and behavior).** `AddOtelHelper()` no longer builds a bootstrap
  service provider: services are registered eagerly (instrumentations, the
  logger provider and the Prometheus listener reader, always) and every value
  is applied when the providers are built, from options resolved once per
  container (`Configure<TelemetryOptions>` after `AddOtelHelper()` is honored,
  N4). The OTLP exporters are constructed by the helper with every option
  assigned and the helper's `HttpClient` factory (headers and TLS files from
  the process environment; contract parsing of those comes with task C8).
  `TelemetryOptions` gets nullable code fields and the new members of the
  design API table (`TracesEndpoint`, `MetricsEndpoint`, `LogsEndpoint`,
  `Insecure`, `Compression`, `SampleRatio`, `HealthPaths`, `AdditionalMeters`,
  `ForwardSdkDiagnostics`, `long? ExportIntervalMs`); `Environment` is a
  string; the service `ActivitySource`/`Meter` are keyed DI services. One
  diagnostics channel on standard error (`otelhelper: <LEVEL> …`, redacted,
  cut, line-forging characters escaped) with the SDK `EventSource` warnings
  forwarded; environment values warn, code values fail at start naming the
  option; `OTEL_CONFIG_FILE` / `OTEL_EXPERIMENTAL_CONFIG_FILE` warned once by
  name; the `OTEL_SDK_DISABLED=true` INFO line (read from `IConfiguration`, as
  the SDK); a second `AddOtelHelper()` warns. Migration: the .NET guide above,
  API items 2–7 and telemetry rows 7–10. Parity: the 13 `skip:C5-no-api` cases
  now run.
  Fixture: 133 `pass` (was 91), 223 `xfail:C<n>`, 12 known-difference skips,
  no `skip:C5-no-api` left; four warning cases also assert `helper_log`, and
  the code-error regexes accept the .NET option names (`OtelCollectorEndpoint`,
  `TracesEndpoint`, `SampleRatio`, `Insecure`, qualified `TelemetryOptions.`); suite 782/782, line coverage
  98.72% (cobertura line rate 0.9872; SDK 10 roll-forward 98.8%; the figure varies by about ±0.1 point between runs), on SDK 8 and SDK 10 (roll-forward).
- **.NET: identity and resource (task C6, contract R4, R5, D4, A16, A24;
  design D-NET7). BREAKING (telemetry).** Service name and environment follow
  the 0.3 precedence (standard variables first, `SERVICE_NAME` and
  `ENVIRONMENT` deprecated aliases read last; no `my-service` or `LOCAL`
  default: `unknown_service:<process>` and an absent environment, each warned
  once); the R4 log levels (unset or unknown → Information, names matched
  ignoring ASCII case); the helper parses `OTEL_RESOURCE_ATTRIBUTES` with the
  contract rules and rebuilds each provider's resource (`Build()` of what
  earlier `ConfigureResource` callbacks added, then `Clear()`: env < earlier
  app attributes < code attributes < identity < `telemetry.sdk.*`, schema URL
  `https://opentelemetry.io/schemas/1.43.0`); `service.instance.id` from code,
  env, or one id per process; invalid code `ResourceAttributes` fail at start.
  Migration: the .NET guide above, API item 8 and telemetry rows 11–14.
  Parity: the 29 `xfail:C6` cases pass (the C6 group's 14 others already
  passed: 43 of the 46 now pass; `fork.*` and the detector case stay skipped). Fixture: 162 `pass` (was 133), 194 `xfail:C<n>`, 12 known-difference skips.
  Fix round 1: a blank code `ServiceName`/`Environment` fails at start (API
  item 9; two new cases `config.code_blank_service_name_fails` and
  `config.code_blank_environment_fails`, passing in every language); a
  `ConfigureResource` registered after `AddOtelHelper()` is detected and
  warned (API item 10); earlier app identity keys handled per key, an app
  environment picks the log level (API item 8). Fixture: 370 cases; .NET 164
  `pass`, 194 `xfail:C<n>`, 12 known-difference skips.
  Fix round 2: the later-change check runs at host start on the built
  providers (each detector runs once per provider; a later
  `SetResourceBuilder` is detected too, naming the signal); the schema-URL
  conflict warning carries both URLs. Suite 854/854 on SDK 8 (three runs) and SDK 10 (roll-forward), line coverage 98.64%.
  Fix round 3: in a host the environment warning moves to the start-time
  check over the three built resources (telemetry row 15); the check skips an
  empty resource and `OTEL_SDK_DISABLED`. Suite 858/858 on SDK 8 and SDK 10 (roll-forward), line coverage 98.67%.
- **.NET: endpoint parsing and diagnostics (task C7a, contract R1, R2,
  D1.a–c, A17). BREAKING (telemetry and configuration).** The helper parses
  every OTLP endpoint by RFC 3986 with the rules Go, Python and Node.js use
  (`Resolution/EndpointGrammar.cs`, `Resolution/EndpointResolver.cs`): ports
  compared numerically (1–65535), host rules (no space, `%` or zone id; an
  IPv6 literal or an RFC 3986 name; canonical dotted quads only), IDN hosts in
  punycode (UTS #46 non-transitional, through `IdnMapping`), userinfo, query
  and fragment removed with one redacted warning per variable and value, an
  `@` in the path warned naming the variable only, `<unparseable URL>` for
  anything that cannot be parsed. URLs keep their path and the scheme default
  port for `http/protobuf` (0.2.x rebuilt `scheme://host:4317`); a portless
  gRPC URL gets `:4317` with a warning; schemeless values get `https://`
  (`http://` with INSECURE=true) and the protocol's port, deprecated for
  `http/protobuf`. Per signal: `OTEL_EXPORTER_OTLP_<SIGNAL>_ENDPOINT`,
  `_PROTOCOL` and `_INSECURE` are read (code per-signal > code generic >
  env per-signal > env generic; an unparseable environment value falls back,
  an unsupported scheme leaves the signal unconfigured), the 4318 inference
  uses the endpoint each signal resolves to and is logged once at INFO, and
  `http/json` or unknown protocol values are warned and skipped. INSECURE is
  `true`/`false` (ASCII case-insensitive), anything else false and warned even
  without an endpoint; a contradiction with an explicit scheme is warned (the
  scheme wins), and `TelemetryOptions.Insecure` contradicting a code URL fails
  at start. Code endpoints are validated by the same rules (schemeless
  per-signal values now accepted). Migration: the .NET guide above, API item
  11 and telemetry row 16. Parity: the 45 `xfail:C7a` cases pass, so the
  whole C7a group passes (62 cases by the ownership rule: the 60 of C4 plus
  the two C6 fix-round `config.code_blank_*` cases); 26 `xfail:C7b` cases
  pass as well (per-signal export and URL handling on the wire), leaving 4
  of the C7b group's 55 to C7b: the gRPC-path warning cases (A29).
  Fixture: 235 `pass` (was 164), 123 `xfail:C<n>`, 12 known-difference skips.
  Measured (2026-11-10): compose `dotnet-tests` on `sdk:8.0` 1026/1026 and
  SDK 10.0.403 roll-forward 1026/1026, line coverage 98.45% (branch 96.26%,
  method 99.32%); 20 mutations of the new rules each fail a test. The IDN
  conversion needs ICU: in globalization-invariant mode a non-ASCII host is
  invalid (warned or failing at start, "needs ICU"), never dialed unconverted.
  Fix round 1 (2026-11-10): hosts that `System.Uri` refuses (sub-delims
  other than `-` and `_`, such as `a!b`, and empty labels such as `a..b` or
  `1.2.3.4..`) are invalid with the grammar's warning (Go accepts them); the
  path reshaping by `System.Uri` (`/a/../v1` → `/v1`, `%7E` → `~`) is
  documented, not fixed; environment endpoint failures use Go's wording
  (`<why>; ignored`, the variable as an attribute), and the userinfo warning's
  `using` is the URL the signal uses; warnings are deduplicated by a hash of
  the raw value; `AuthenticationException: …` and other exception or error
  type names are no longer read as credential names by the SDK-text
  redaction; the IDN divergence is recorded in the contract (D1 row "IDN hosts:
  Python residual divergence") and the root README gap list. Suite 1038/1038
  on `sdk:8.0` and SDK 10.0.403 roll-forward, line coverage 98.5%.
  Fix round 2: that exemption is narrowed to a type name (`^[A-Z][A-Za-z0-9]*(Exception|Error)$`),
  `:` plus whitespace and a value that starts like prose, so `TokenError: <token>`,
  `AuthError=x` and `X-Auth-Error: x` stay masked. Suite 1046/1046 on `sdk:8.0` (line 98.51%)
  and SDK 10.0.403 roll-forward (98.45%).
- **.NET: OTLP exporters per signal on the wire (task C7b, contract R1, R2,
  D1 row "Path on a gRPC endpoint", A29).** A path on a gRPC endpoint is
  ignored (the target stays `host:port`) and warned once per variable, naming
  the variable only: `endpoint path is ignored by the gRPC exporter
  variable=OTEL_EXPORTER_OTLP_ENDPOINT` — for the generic and per-signal
  variables, code options and schemeless values; a bare `/` is no path, an
  HTTP path is not warned, and a value the resolution skipped is not warned.
  Code values only warn (a path is ignored, not invalid). The rest of the C7b
  scope (explicit generic, per-signal and code targets, `/v1/<signal>` for
  generic HTTP only, per-signal "configured", the TLS scheme rule, IPv6, path
  escapes) already passed with C7a; unit tests now also pin per-signal HTTP
  targets for metrics and logs. Parity: the last 4 `xfail:C7b` cases pass
  (`export.grpc_endpoint_path_ignored_warned`, `_per_signal_`, `_code_`,
  `_schemeless_`); the C7b group (55 cases) passes in full. Fixture: 239
  `pass`, 119 `xfail:C<n>`, 12 known-difference skips. Suite 1062/1062 on `sdk:8.0`
  and SDK 10.0.403 roll-forward, line coverage 98.45%.

- **.NET: exporter settings (task C8, contract A18, R2, R8, G10, ADR-013).**
  The helper resolves `OTEL_EXPORTER_OTLP[_<SIGNAL>]_HEADERS`, `_TIMEOUT`,
  `_COMPRESSION`, `_CERTIFICATE`, `_CLIENT_KEY` and `_CLIENT_CERTIFICATE` per
  signal (per-signal, then generic, then the default) and hands each exporter
  the result on its own `HttpClient`; `OtlpExporterOptions.Headers` stays
  empty. Headers follow the contract grammar (keys `[A-Za-z0-9._-]+`, not
  decoded; values decoded as a whole or kept literally; non-printable-ASCII
  values skipped; last key wins; warnings by item position, never a value); a
  per-signal value replaces the generic one; a gRPC `-bin` value is sent
  base64. The timeout is decimal milliseconds, clamped to [1, 86 400 000],
  invalid values warn and fall back; it is the deadline of the exporter, the
  client (`HttpClient.Timeout`), the batch span and log processors and the
  periodic reader, and gRPC sends it as `grpc-timeout`. `OTEL_BSP_EXPORT_TIMEOUT`,
  `OTEL_BLRP_EXPORT_TIMEOUT` and `OTEL_METRIC_EXPORT_TIMEOUT` are not honored
  and warn. Compression defaults to `gzip`. TLS files are read and validated
  by the helper (a CA with no PEM certificate, an unreadable file, an
  incomplete or rejected client pair: warned by variable, next level or
  server authentication); on a plaintext target they are ignored with one
  warning naming them. A batch size above the queue size
  (`OTEL_BSP_*`, `OTEL_BLRP_*`) warns naming both variables and the queue size
  is used. A value-length limit of 0 is warned; the .NET OTLP exporter has no
  public override and still sends those values empty (D-NET15 skip
  `no-upstream-dotnet-attribute-limit`).
  **Release blocker closed:** a `3xx` answer is no longer dropped silently —
  the helper client never follows a redirect and writes one ERROR per signal
  and status code (`the OTLP endpoint for traces answered HTTP 307 (a
  redirect); redirects are not followed …`, never the `Location` value);
  tests per signal against a local listener answering 301, 302, 307 and 308.
  Parity: the 37 remaining `xfail:C8` cases pass, the two value-length cases
  are `skip:no-upstream-dotnet-attribute-limit`, and a new case
  `tls.certificate_readable_with_plaintext_warns` (a readable CA on a
  plaintext target: the plaintext warning, not an unreadable-file one) passes
  in every language. Fixture: 371 cases; .NET 277 `pass`, 80 `xfail:C<n>`, 14
  known-difference skips. Suite 1143/1143 on `sdk:8.0` (line coverage 98.5%,
  branch 96.64%) and SDK 10.0.403 roll-forward (98.55%).
- **.NET: C8 fix round 1 (2026-11-10).** Owner decision: OTLP redirects are
  refused in every language (contract D1 row "OTLP export redirects", task
  A31). New cases `export.http_redirect_refused_warned` (.NET `pass`; Go,
  Python, Node.js `xfail:A31`; the fake receiver answers
  `/parity-redirect-<letter>/…` with a 3xx status and a `Location` holding a
  token) and `export.headers_bin_short_value_unpadded` (a 2-byte `-bin`
  value: Go, Python and .NET send `YWI`; Node's grpc-js sends `YWI=` and takes
  the D-JS14 skip `skip:no-upstream-node-bin-padding`, task A32). App-set export
  timeouts warn naming the option; the histogram path applies the deadline
  last; TLS files are read with a 1 MiB bound; the plaintext TLS warning names
  every signal; the SDK-text drop rule covers the per-signal OTLP keys; the
  batch clamp names the options when the values came from code; the client
  key is ephemeral on Linux. Found and left to task C12:
  `MeterProvider.ForceFlush()` returns `false` because of the pull-only
  Prometheus reader, even when the OTLP export succeeded.
  Fixture: 373 cases; .NET 279 `pass`, 80 `xfail:C<n>`, 14 known-difference
  skips. Suite 1155/1155 on `sdk:8.0` (line coverage 98.58%) and SDK 10.0.403
  roll-forward (98.53%).
- **.NET: C8 fix round 2 (2026-11-10).** `export.http_redirect_refused_warned`
  now matches the contract wording (fragment `redirects are not followed`
  with `signal=` and `status=` per signal; the receiver prefix is
  `/parity-redirect-c/`, letters a–d for 301/302/307/308, so the path holds no
  status) and a followed redirect fails `received`. The contract row is
  amended: one shared wording, both protocols (gRPC on an HTTP/2 3xx), once
  per process (once per container in .NET), and Node.js does not follow
  redirects (its exporter fails a 3xx), so for Node.js task A31 is only the
  helper line. `export.headers_bin_short_value_unpadded` keeps the exact
  unpadded `YWI` for Go, Python and .NET; Node's padded form is the D-JS14
  skip `skip:no-upstream-node-bin-padding` (task A32 closed as a recorded
  difference). An application timeout on the histogram path's named
  reader options is warned when the deadline replaces it. Measured for task
  C12: `MeterProvider.Shutdown()` also returns `false` with the always-registered
  Prometheus reader.
- **.NET: signals and exporters (task C9, contract A19, R2, R8, ADR-013).**
  `OTEL_TRACES_EXPORTER` and `OTEL_LOGS_EXPORTER` are read (`otlp`, `console`,
  `none`) and `OTEL_METRICS_EXPORTER` gains `console`; `logging` is a warned
  alias of `console` in the variables and fails in code; the console exporters
  are the SDK's (new dependency `OpenTelemetry.Exporter.Console` 1.20.1,
  Apache-2.0, the same OpenTelemetry .NET release as the core packages),
  constructed by the helper at provider build. An environment `otlp` without
  a metrics endpoint warns and falls back to the default. The deprecated
  `OTEL_HELPER_DISABLED_SIGNALS` no longer disables a signal whose standard
  exporter variable holds a valid entry (for metrics also a code
  `MetricExporters`); its unknown entries warn once each; a code
  `DisabledSignals` with an unknown signal fails start. `OTEL_METRIC_EXPORT_INTERVAL`
  follows the contract grammar (any length, clamped at 2 147 483 647, garbage
  warned). The helper parses `OTEL_METRICS_EXEMPLAR_FILTER` and always sets the
  filter (default `trace_based`; the .NET SDK default is `AlwaysOff`), checked
  by `ExemplarFilter_DefaultsToTraceBased_AndHonorsEnv` on the built provider.
  An unparseable `OTEL_SDK_DISABLED` warns naming the variable. Parity: 19 of
  the 20 `xfail:C9` cases pass; `config.disabled_signals_standard_var_wins`
  moves to `xfail:C16` (its precedence passes; the warning it asserts is the
  deprecation task C16 adds). The C9 group (36 cases) is 35 `pass` and 1
  `xfail:C16`. Fixture: 373 cases; .NET 298 `pass`, 61 `xfail:C<n>`, 14
  known-difference skips. Suite 1233/1233 on `sdk:8.0` (line coverage 98.6%)
  and SDK 10.0.403 roll-forward (98.65%); 13 mutants of the new rules each
  fail a test.
- **.NET: C9 fix round 1 (2026-11-10).** A code `DisabledSignals` or
  `MetricExporters` that is set but empty wins over the environment (new case
  `config.code_disabled_signals_empty_wins`, passing in Go, Python, .NET and
  Node.js). The SDK's own parse lines for `OTEL_METRIC_EXPORT_INTERVAL` and
  `OTEL_SDK_DISABLED` are no longer forwarded (the helper resolves and warns
  about both; `+1000` was accepted by the helper while the SDK's "invalid
  value" line still printed). The unknown-entry and "`none` combined" warnings
  of one exporter variable no longer share a once-key, so `bogus,none,otlp`
  prints both. New `resolve` snapshot field `exemplar_filter`, read from the
  installed provider in every driver (Go and .NET by reflection, Python from
  the provider's SDK configuration; Node.js has no exemplar filter and takes
  the permanent skip `skip:no-upstream-node-exemplar-filter`), and two cases:
  `metrics.exemplar_filter_default_trace_based` (Go, Python, .NET pass) and
  `metrics.exemplar_filter_env_always_off` (Go and .NET pass; Python
  `xfail:A33` — it passes `TraceBasedExemplarFilter()` and ignores the
  variable; new contract task A33, before the next Python release
  candidate). `config.disabled_signals_standard_var_wins` now asserts only
  the precedence (.NET `pass`); the deprecation warning moved to the new case
  `deprecation.disabled_signals_standard_var_set_still_warns` (.NET
  `xfail:C16`). Fixture: 377 cases; .NET 302 `pass`, 61 `xfail:C<n>`, 14
  known-difference skips. Suite 1251/1251 on `sdk:8.0` and SDK 10.0.403
  roll-forward (line coverage 98.6% on both).
- **.NET: C9 fix round 2 (2026-11-10).** An `OTEL_METRIC_EXPORT_INTERVAL`
  set only in `IConfiguration` (`appsettings.json`) is not read (ADR-013) and
  the SDK's parse line for it is dropped, so the helper now warns once
  naming the variable (`… is set only in IConfiguration and is not read`),
  for a valid and an invalid value alike (principle 8). An empty code
  `MetricExporters` writes one INFO line. The parity driver requires exactly
  one `ExemplarFilter` member on `MeterProviderSdk` (an auto-property and its
  backing field count as one). Suite 1255/1255 on `sdk:8.0` and SDK 10.0.403
  roll-forward (line 98.61%).
- **.NET: sampler, propagators and debug marker (task C10, contract R6, R8,
  R9, A20; ADR-002, ADR-006; design D-NET9, N2, N3).** The helper parses
  `OTEL_TRACES_SAMPLER`/`_ARG` and always sets the sampler (default
  `parentbased_always_on`, also when traces are off), and the deprecated
  `OTEL_HELPER_SAMPLE_RATIO` builds `parentbased_traceidratio` or warns. An
  `OTEL_TRACES_SAMPLER`, `_ARG` or `OTEL_PROPAGATORS` set only in
  `IConfiguration` warns once and is not read. `OTEL_PROPAGATORS` is parsed
  per token with the A20 diagnostics and installed with
  `Sdk.SetDefaultTextMapPropagator` when the helper's settings resolve (host
  start), so also under `OTEL_SDK_DISABLED=true`; without `tracecontext` the
  runtime's `DistributedContextPropagator.Current` is replaced by its
  no-output propagator (measured: `HttpClient` then sends neither
  `traceparent` nor `tracestate`), undone by a later container whose list has
  `tracecontext`, and an application's own runtime propagator is kept with
  one warning. Debug mode sets only the `debug=true` attribute, on spans with
  `ParentSpanId == default` or `HasRemoteParent` (new
  `Tracing/DebugMarkerProcessor.cs` replaces `DebugTraceStateProcessor.cs`).
  `StartRootActivity` restores the previous `Activity.Current` when the root
  stops (the runtime's `_previousActiveActivity` field, set by reflection;
  checked on .NET 8 and 10). Decision: with traces off the provider keeps the
  resolved sampler — `Traces_Off_Server_Passes_The_Inbound_Trace_On` shows
  the inbound trace id and sampled flag reaching the next `HttpClient` call,
  while an `AlwaysOffSampler` would forward `00`. Parity: the 12 `xfail:C10`
  cases pass (C10 group: 32 `pass`); the ParentBased default also makes
  `http.health_child_span_dropped` (C11 group) pass. Fixture: 377 cases; .NET
  315 `pass`, 48 `xfail:C<n>` (C11 12, C12 26, C13 3, C16 7), 14
  known-difference skips. Suite 1336/1336 on `sdk:8.0` and SDK 10.0.403
  roll-forward (line coverage 98.55%); 16 mutants of the new rules each fail
  a test.
- **.NET: C10 fix round 1 (2026-11-10).** The runtime propagation path follows
  `OTEL_PROPAGATORS` in both directions: a helper `DistributedContextPropagator`
  (delegating to the runtime default, dropping what is not listed) is
  `DistributedContextPropagator.Current` for `HttpClient` and replaces the
  container's `DistributedContextPropagator` service ASP.NET Core extracts
  with (measured: the web host's `TryAddSingleton` runs before the
  application's services in `WebApplication`, before or after in `HostBuilder`;
  the replacement wins in all three). With `none` or `baggage` an inbound
  `traceparent` now starts a new trace; with `tracecontext` no `baggage` is
  sent on; the default list is unchanged. Traces disabled
  (`OTEL_HELPER_DISABLED_SIGNALS`, `DisabledSignals`) and `OTEL_SDK_DISABLED`
  propagate as a no-op tracer: a root sends no trace context, an inbound one is
  passed on unchanged (sampler `ParentBased(root: AlwaysOff)`; under the
  disabled SDK a non-recording listener lets ASP.NET Core continue an inbound
  trace without logging); `OTEL_TRACES_EXPORTER=none` keeps the SDK behavior.
  New contract row "Propagation with traces off" and parity snapshot field
  `server_continues_inbound` (`http_server`, all four drivers); five cases
  `propagation.default_server_continues_inbound_traceparent`,
  `propagation.none_server_ignores_inbound_traceparent`,
  `propagation.baggage_only_server_ignores_inbound_traceparent`,
  `propagation.tracecontext_only_drops_baggage`,
  `propagation.traces_disabled_root_no_traceparent` — Go and .NET pass all
  five; Python `xfail:A34` on the `none` server case (with
  `OTEL_PROPAGATORS=none` the helper's empty propagator returns no context and
  the ASGI request fails; new contract task A34, before the next Python
  release candidate; the Python parity driver now records a failed request as
  a 500 instead of crashing); Node.js `xfail:A35` on the disabled-traces case
  (a root still injects `traceparent`; new contract task A35). Fixture: 382
  cases; .NET 320 `pass`, 48 `xfail:C<n>`, 14 skips. Suite 1364/1364 on
  `sdk:8.0` and SDK 10.0.403 roll-forward (line coverage 98.44%); 9 more
  mutants each fail a test.
- **.NET: C10 fix round 2 (2026-11-10).** `AddOtelHelper` already sets
  `DistributedContextPropagator.Current` (from `OTEL_PROPAGATORS`, environment
  only), so an `HttpClient` created before the host starts follows the list;
  the disabled-traces part is added at host start. A `Current` the application
  sets after `AddOtelHelper` is kept for later handlers and warned; a
  `DistributedContextPropagator` service the application registered is kept,
  with a warning that ASP.NET Core extracts with it. Pass-through uses only a
  remote parent (`HasRemoteParent`). With traces or the SDK disabled the API's
  expected "Failed to inject activity context … 'Invalid context'" line is
  not forwarded. Parity drivers (Go, Python, Node.js, .NET): `http_server`
  records `response_statuses`, and any 5xx is an adapter error unless the case
  sets `input.allow_server_error` (only
  `propagation.none_server_ignores_inbound_traceparent`, which also expects
  `[200]`). Suite 1371/1371 on `sdk:8.0` and SDK 10.0.403 roll-forward (line
  coverage 98.37%).
- **.NET: HTTP/gRPC instrumentation and health (task C11, contract R7, R10,
  D5, A22, A30; requirement DN5, DN7; design D-NET8, N1, N5; implemented
  2026-11-10, awaiting review).** New `Tracing/HealthMatching.cs`: the
  contract default list, the D5 normalization (cut at `?`/`#` on the raw
  target, strict percent-decoding — a malformed escape or non-UTF-8 bytes keep
  the raw path —, cut again, ASCII lowercase, trailing slashes) and the whole
  `grpc.health.v1.Health/` service, used by the ASP.NET Core `Filter` (on the
  raw request target, `IHttpRequestFeature.RawTarget`, since Kestrel keeps
  `%2F` encoded in `HttpRequest.Path`), the HttpClient
  `FilterHttpRequestMessage` and the gRPC client `Filter`.
  `TelemetryOptions.HealthPaths` is validated as in Go, Python and Node.js.
  `GrpcClientTraceInstrumentationOptions.SuppressDownstreamInstrumentation =
  true` gives one CLIENT span per gRPC call (measured with HTTP
  instrumentation 1.20.1: the HttpClient `POST` span is gone and the server
  span's parent is the gRPC client span). New `Tracing/GrpcServerTracingCheck.cs`
  (O7 (b)): at `ApplicationStarted`, when traces are exported, gRPC endpoints
  are mapped (endpoint metadata `Grpc.AspNetCore.Server.GrpcMethodMetadata`,
  by type name; the name verified at Grpc.AspNetCore.Server 2.62.0) and
  `OTEL_DOTNET_EXPERIMENTAL_ASPNETCORE_ENABLE_GRPC_INSTRUMENTATION` in the app
  `IConfiguration` is not `true` (`bool.TryParse`, as the instrumentation
  reads it), one warning. `OTEL_HELPER_HTTP_OPT_IN_METRICS` / `HttpOptInMetrics`
  (A30): a view drops the opt-in names of the `Microsoft.AspNetCore.Hosting`
  and `System.Net.Http` meters unless the switch is on (one INFO line then).
  Meters `<ServiceName>.*` are subscribed (the SDK wildcard; also dropped by
  the idle view and quiet in the SDK "not subscribed" filter). The parity
  driver maps the code key `http_opt_in_metrics` and writes the snapshot field
  `http_opt_in_metrics`; it already registered the `parity` meter through
  `AdditionalMeters`. The `dotnet-backend` example sets the O7 key in its
  `appsettings.json`. Parity: the 12 `xfail:C11` cases pass (C11 group: 25
  `pass`, the two `no-upstream-rpc-metrics` and three
  `no-upstream-dotnet-http-body-size` skips stay). Fixture: 382 cases; .NET
  332 `pass`, 36 `xfail:C<n>` (C12 26, C13 3, C16 7), 14 known-difference
  skips; only `status.dotnet` changed. Tests: `HttpGrpcInstrumentationTests`
  (114 cases); 11 mutants of the new rules each fail a test. Suite 1485/1485
  on `sdk:8.0` and SDK 10.0.403 roll-forward (line coverage 98.44%).
- **.NET: C11 fix round 1 (2026-11-10).** An HttpClient call to a health path
  is sent without trace context, as Go's `NewHTTPTransport` (before, the
  downstream received `traceparent …-01` naming a span that is never
  exported): the HttpClient filter removes the context headers the
  instrumentation injected, and the helper's runtime propagator writes none
  for such a request. This corrects the last sentence of .NET migration
  telemetry row 20 ("still sends a `traceparent` with the sampled flag
  cleared"): the measured header was sampled (`-01`), and nothing is sent now.
  The server filter decodes an absolute-form target once (`PathBase + Path` is
  already decoded: `GET http://host/%2568ealth` is traced). The .NET parity
  driver makes `grpc.health.v1.Health/*` calls from an uninstrumented client
  (no client span, no `traceparent`, as a kubelet or `grpc_health_probe`), so
  `grpc.health_check_no_span` and `grpc.health_watch_no_span` need the server
  filter; the driver keeps enabling the O7 key, so the `grpc.server_*` cases
  describe a correctly configured app. Documented: options registered after
  `AddOtelHelper()` replace the helper's filters (HOW-TO §9); .NET framework
  series beyond the two HTTP durations and gRPC calls counted as HTTP (root
  README gap rows); the gRPC key and metadata type in the release skill's .NET
  SDK-bump checklist. Fixture unchanged. Suite 1498/1498 on `sdk:8.0` (line
  coverage 98.49%) and SDK 10.0.403 roll-forward (98.42%); 3 more mutants each
  fail a test.
- **.NET: C11 fix round 2 (2026-11-10).** The HttpClient health filter
  removes only the trace context the propagators wrote (a `traceparent` or
  `Request-Id` naming the client activity, a `tracestate` equal to its trace
  state): an application's own `baggage` or `tracestate` on a health request
  is kept, and the runtime propagator still writes baggage on it (round 1
  removed every context header). With traces disabled the pass-through
  propagator writes no trace context on a health request either. This narrows
  round 1's statement to "a sampled client call": an unsampled health call
  keeps `traceparent …-00` (it names no exported span). The health list the
  runtime propagator checks is process-wide (the last container wins), as the
  C10 propagation settings. Parity drivers: the Node.js driver makes
  `grpc.health.v1.Health/*` calls under `suppressTracing`, so
  `grpc.health_check_no_span` and `grpc.health_watch_no_span` need the
  server-side drop in Node.js too (measured: they passed on the unsampled parent
  alone before; Python already needed it). Fixture unchanged. Suite 1502/1502
  on `sdk:8.0` (line coverage 98.39%) and SDK 10.0.403 roll-forward (98.31%);
  3 more mutants each fail a test.
- **.NET: Prometheus fallback (task C12, contract A21, A29, N8; ADR-007;
  design D-NET11, D-NET3; implemented 2026-11-11, awaiting review).** Port:
  code > `OTEL_EXPORTER_PROMETHEUS_PORT` > `OTEL_HELPER_METRICS_PORT` > 9464,
  both variables on the A21 grammar (`TelemetryResolver.TryParseMetricsPort`),
  an invalid value warned once with the echo redacted; the unparseable
  `OTEL_HELPER_METRICS_PORT` is no longer silent. Host:
  `OTEL_EXPORTER_PROMETHEUS_HOST` parsed as Go's `parsePrometheusHost`
  (`TryParsePrometheusHost`: strict dotted quad, IPv6 without zone, IPv4-mapped
  → IPv4, all-zero → every interface, `localhost` → `127.0.0.1`) and bound
  through the listener prefix (`http://<ip>:<port>/metrics/`, `+` for every
  interface and `0.0.0.0`); an IPv6 host is one ERROR line and a failed build
  (no IPv6 bind in the managed `HttpListener`, measured). The listener reader
  is added at provider build only when it binds: `AddPrometheusHttpListener()`
  without a configure delegate registers no service, only a reader factory, so
  the deferred step can call it (revises D-NET3; it also drops the idle
  reader's second aggregation of every series, measured at about 1.9× the
  managed heap in the C5 note). With it, `MeterProvider.ForceFlush()` and
  `Shutdown()` return `true` in an OTLP-only setup (were `false`, the C8
  release blocker). New public `TelemetryFlushExtensions.ForceFlushOtelHelper`
  for dual mode: tracer and logger provider flushes plus a `Collect` of each
  push reader the helper built (OTLP, console); on the exponential-histogram
  path it uses `MeterProvider.ForceFlush()` (the SDK builds that reader).
  `OTEL_HELPER_DISABLED_METRICS` follows the contract glob (case-sensitive,
  `?`, literal rest, contract trim; `MetricsSetup.DisabledMetricPatterns`).
  Parity driver: snapshot field `prometheus_metrics_host`. Parity: of the 26
  `xfail:C12` cases, 23 pass and 3 are upstream exposition residuals —
  `metrics.scrape_gauge_unit_one_ratio` and `metrics.scrape_ratio_inside_name`
  `skip:no-upstream-dotnet-prom-ratio` (no `_ratio` for a unit-`1` Gauge),
  `metrics.scrape_colliding_label_values_sorted`
  `skip:no-upstream-dotnet-prom-label-order` (values joined in key order,
  `a_b="y;x"`); the exporter's serializer is internal and a View rename would
  rename the OTLP stream too. Fixture: 382 cases; .NET 355 `pass`, 10
  `xfail:C<n>` (C13 3, C16 7), 17 known-difference skips; only
  `status.dotnet` changed. `testing/e2e/dotnet-prom-scrape.sh` adds the
  bind-host negative control: a second app with
  `OTEL_EXPORTER_PROMETHEUS_HOST=127.0.0.1` answers on loopback inside its
  container and refuses another container (curl exit 7; exit 0 on the
  pre-C12 tree). Tests: `PrometheusFallbackC12Tests` (non-loopback connect
  refused with `127.0.0.1`, answered when unset); 7 mutants of the new rules
  each fail a test. Suite 1598/1598 on `sdk:8.0` (line coverage 98.41%) and
  SDK 10.0.403 roll-forward (98.44%).
- **.NET: C12 fix round 1 (2026-11-11).** Loopback: a `127.0.0.1` bind (also
  `localhost`) registers `http://127.0.0.1:<port>/metrics/` and
  `http://localhost:<port>/metrics/`, so a Go sidecar (Prometheus, vmagent)
  scraping `localhost` gets 200 (it got 404: the `HttpListener` routes by
  `Host`); still loopback only (measured: another container's connect is
  refused). `localhost` binds the resolver's first address (`::1` when the host
  has an IPv6 loopback, `127.0.0.1` with IPv6 off, measured on .NET 8.0.33 and
  10.0.14); Go and .NET `HttpClient` dial `::1` first. Residual (measured):
  curl and Node.js resolve with `AI_ADDRCONFIG`, so in a container whose only
  IPv6 address is `::1` they connect to `127.0.0.1` with `Host: localhost` and
  get 404; scrape `127.0.0.1` with them. IPv6 (coordinator decision, never widen, never fail start for an env
  value): `::1` → `127.0.0.1` with one warning, `::` → every IPv4 interface with
  one warning, any other IPv6 address → no listener and one ERROR (was a failed
  build). A failed bind writes one ERROR naming the address, the port and what
  set them before the upstream exception. The helper's reader and listener
  options are named `StaffOps.OtelHelper.Prometheus`, so an application's own
  `AddPrometheusHttpListener()` runs beside it. `OTEL_EXPORTER_PROMETHEUS_PORT`
  and `_HOST` join the helper-owned SDK "invalid value" noise (no SDK line for
  `+9464`, one line for `abc`). The glob anchors with `\z`. The two
  non-loopback bind tests are skipped with a reason offline.
  `ForceFlushOtelHelper` documents `ObjectDisposedException`. New parity case
  `metrics.listener_prometheus_host_ipv6_loopback` and the optional
  `metrics_listener` input `connect_host` (`127.0.0.1` or `localhost`) in the
  four runners; the case passes in Go, Python, Node.js and .NET (.NET through
  the `127.0.0.1` mapping). Root README gap rows and contract notes (Prometheus
  host row, D13 `.NET flush result`).
- **.NET: C12 round 2 (2026-11-11).** The bind-failure ERROR is written only
  when the exporter's exception wraps an `HttpListenerException` (a busy port,
  errno 98, and an address this machine does not own, 99, measured on .NET
  8.0.33 and 10.0.14), and echoes its OS text; another failure of the listener
  reader's factory (an options `Configure` that throws) propagates without it.
- **.NET: Logging (task C13, contract D6, R4, A23; design D-NET10, DN8, N9;
  implemented 2026-11-11, awaiting review).** Stdout fallback: with no logs
  exporter active (no endpoint, `OTEL_LOGS_EXPORTER=none`, logs disabled,
  `OTEL_SDK_DISABLED=true`, an unusable endpoint) the new provider
  `Logging/JsonLineLoggerProvider.cs` (alias `OtelHelperStdout`) writes one
  JSON object per line on standard output — `time` (UTC, milliseconds, `Z`),
  `level` (`DEBUG`/`INFO`/`WARN`/`ERROR`), `msg`, `logger` (the category), the
  state values, `exception` — with the reserved keys dropped (A23); it writes
  nothing while OTLP or `console` is active. Before, the OpenTelemetry provider
  had no processor there and the records were lost unless the host's console
  provider printed them. The level (R4) and the `Microsoft` /
  `System.Net.Http` Error rules are now provider-specific rules on the
  helper's two providers only (`LoggingSetup.ApplyHelperRules`, a
  post-configure step); `LoggerFilterOptions.MinLevel` and the application's
  own providers and rules are no longer changed, the application's category
  rules still reach the helper's providers, and the idle helper provider is
  held at `None`. Fix round 1 (2026-11-11, owner decision): the application's
  explicit default (`Logging:LogLevel:Default`, `AddFilter(null, level)`,
  `SetMinimumLevel`, a rule for the helper's provider) wins over the R4
  environment default, code `MinimumLogLevel` over everything; one warning at
  host start when the fallback writes next to the host's console provider;
  `JsonLine.Format` inside the logger's guard with a minimal fallback line;
  lone surrogates written as U+FFFD; characters outside the BMP raw UTF-8
  when `Console.OutputEncoding` is UTF-8 (escaped otherwise, round 2);
  collections capped at 1000 items; new case `logging.stdout_logger_field`
  (Go `skip:no-logger-name`, A23 (b)). The Profiling logger category stays `OtelHelper.Profiling` (decision
  2026-11-11: C15 moves that warning to the diagnostics sink). Migration
  guide: telemetry item 22. Parity: the 3 `xfail:C13` cases pass; new cases
  `logging.stdout_line_shape` and `logging.stdout_reserved_keys_dropped` and
  the `logging` kind input `attributes` in the four runners (pass in Go,
  Python, Node.js and .NET); 386 cases, .NET 362 `pass`, 7 `xfail:C16`, 17
  known-difference skips. The .NET driver's `log_level` reads the level a
  logger enables instead of `MinLevel`. Tests: `StdoutLoggingTests`; 12
  mutants, plus the fix-round ones, each fail a test. Suite and coverage:
  `dotnet/TESTS.md`.
- **.NET: Sql package and the database sanitizer (task C14a, contract A25,
  R10; design D-NET14, DN9, O5; implemented 2026-11-11, awaiting review).**
  Core now adds one sanitizing processor (`Tracing/SanitizingProcessor.cs`)
  before the helper's export processors — also when the helper exports no
  traces — and its OTLP and console exporters apply the same rules again to
  each batch (MySqlConnector 2.6.2 sets a failed command's status after the
  span ended). Database rules (`Tracing/DbSpanRules.cs`), for the
  `OpenTelemetry.Instrumentation.SqlClient`, `Npgsql` and `MySqlConnector`
  sources whoever subscribed them: a failed span keeps `ERROR` without its
  description; the literals of Npgsql and MySqlConnector `db.query.text` /
  `db.statement` become `?` and comments are dropped
  (`Tracing/DbQuerySanitizer.cs`, PostgreSQL and MySQL lexical rules, fails
  closed on unterminated text); `db.connection_string` is removed; password
  keys of `db.npgsql.data_source` are written `REDACTED`; a rule that throws
  removes those attributes and warns once (exception type only).
  `AddOtelHelperSql()` subscribes the Npgsql and MySqlConnector sources and
  meters through `AdditionalActivitySources` / `AdditionalMeters` and adds
  the SqlClient metric; no new package dependency (no `Npgsql.OpenTelemetry`),
  SqlClient instrumentation 1.20.1 (1.20.2 since fix round 1). Tests: `DbQuerySanitizerTests`,
  `DbSpanSanitizerTests`, `SqlDriverIntegrationTests` (Npgsql 10.0.3 and
  MySqlConnector 2.6.2, test-only references, against compose `sql-postgres`
  / `sql-mysql`; `dotnet-tests` now starts both). README gap rows for
  `db.system`, query text and pool names, and the MySqlConnector status.
  Migration guide: API item 15, telemetry item 23. No parity case (no
  database fixture kind). Suite and coverage: `dotnet/TESTS.md`.
  Fix round 1 (2026-11-11): a view on the `Npgsql` and `MySqlConnector`
  meters drops the pool-name attribute (an unnamed pool carried its
  connection string, `SSL Password` / `Certificate Password` included);
  `db.system` / `db.system.name` on spans follow R10 as Go (both by default,
  the new keys only with `database`), MySqlConnector also gets
  `db.query.text`; `db.query.parameter.*` removed; a PostgreSQL string with a
  backslash drops the rest of the text; tags are written only when they
  change; SqlClient instrumentation 1.20.1 → 1.20.2; CI `dotnet-test` runs the
  database tests against `postgres` / `mysql` services.
  Round 2 (2026-11-11, owner decision ADR-014): failed DB spans keep only
  `exception.type` in their `exception` event; the message and stack trace
  go to one ERROR log record of category `StaffOps.OtelHelper.Database` with
  the span's trace context (`Tracing/DbExceptionEvents.cs` rebuilds the event
  list through `Activity`'s private `_events` field, warned once if absent;
  `Logging/DbExceptionLog.cs` writes the record and its `CorrelationProcessor`
  sets the OTLP trace context). Migration guide: telemetry item 24.
  Round 3 (2026-11-11): `DbExceptionEvents.Handle` serialized (two exporter
  passes on two threads logged twice); the correlation processor accepts only
  lower-case non-zero hex ids (a bad id no longer throws inside `OnEnd`) and
  sets the record's timestamp to the event time; stdout lines carry
  `trace_id` / `span_id` for any record written in a span context (contract
  A23 amendment, parity case `logging.stdout_span_context`, `in_span` input in
  the four drivers; `xfail:A36` for Go, Python and Node.js); MySqlConnector
  legacy name and peer keys mapped, `db.user` removed in every mode; the lazy exception
  logger returns null once the container is disposed.
  Round 4 (2026-11-11): `DbExceptionEvents.Handle` reads without the lock,
  rewrites under it, and calls the logger after releasing it (a blocking log
  sink no longer stalls other span ends); the `in_span` parity input is a
  fixed, non-recording span context in the four drivers.

- **.NET: AWS package and URL query redaction (task C14c, contract A27, A28;
  design O3, DN9, D-NET14; ADR-014; implemented 2026-11-11, awaiting
  review).** The core sanitizer gains `Tracing/AwsSpanRules.cs` for the
  `AWSSDK.*` sources (status description removed; `error.type` from
  `aws.error_code` when it has the code shape, else the modeled exception
  name, else a non-SDK error's class, else `_OTHER`; `aws.s3.key`,
  `aws.s3.copy_source`, `aws.s3.delete`, `aws.dynamodb.item_collection_metrics`
  and AWSSDK.Core's `exception.message` / `exception.stacktrace` span
  attributes removed) and applies ADR-014 to them: the exception event keeps
  only `exception.type`, and the detail goes to a correlated ERROR record of
  the new category `StaffOps.OtelHelper.Aws` (OTLP trace context, or
  `trace_id` / `span_id` on the stdout line). Measured: the SDK copies the
  service's error message verbatim, and DynamoDB Local 2.6.1 quotes request
  literals (`Invalid UpdateExpression: Syntax error; token: "98765", near:
  "= 98765"`); a `ConditionalCheckFailed` with `ALL_OLD` keeps the item out of
  the message. `Tracing/UrlQueryRedaction.cs` writes the values of the ten
  contract names as `REDACTED` in `url.full`, `http.url`, `url.query` and
  `http.target` of every span, leaving upstream's `Redacted` text alone
  (O3): it matters when upstream redaction is turned off
  (`OTEL_DOTNET_EXPERIMENTAL_{ASPNETCORE,HTTPCLIENT}_DISABLE_URL_QUERY_REDACTION`,
  `DOTNET_SYSTEM_NET_HTTP_DISABLEURIREDACTION`; measured on the .NET 8 and
  .NET 10 runtimes). `AddOtelHelperAws()` sets
  `SuppressDownstreamInstrumentation`, so an AWS call is one CLIENT span (the
  HttpClient span under it had the S3 key in its `url.full` path).
  Test-only dependencies `AWSSDK.S3` 4.0.14, `AWSSDK.DynamoDBv2` 4.0.10.1,
  `AWSSDK.SimpleNotificationService` 4.0.2.7, `AWSSDK.SQS` 4.0.2.5
  (Apache-2.0; resolved `AWSSDK.Core` unchanged at 4.0.3.3). Tests:
  `AwsTests` (real SDK clients against a local fake endpoint; ASP.NET Core +
  HttpClient round trip for the URL rule). README AWS section and gap rows,
  HOW-TO §14 "AWS" with measured success, failure and warning examples.
  Migration guide: API item 17, telemetry item 26. No parity case (no AWS or
  HTTP-client fixture kind).
  Fix round 1 (2026-11-11): a span whose in-process parent is an AWS SDK span
  (the HttpClient span of a client built before the tracer provider, or of the
  application's own `AddAWSInstrumentation()` registered first) gets its
  `url.full` / `http.url` path replaced with `/`, `url.path` `/`,
  `http.target` `/` plus its query (measured: no key on .NET 8 and 10 in
  both cases; the SDK's internal spans carry no URL); the URL rule also
  redacts the text of a `Uri` or other object value and skips a query
  holding none of the ten names; the helper owns `error.type` on AWS spans;
  the SDK's "not subscribed" warnings for runtime-private
  `Private.InternalDiagnostics.*` meters are dropped (32 `msquic.*` lines at
  start on the .NET 10 runtime, measured, now none). Docs: the correlated
  log can hold an SNS phone number or item values from a failed call.
  Round 2 (2026-11-12): the child-span rule walks up to 16 in-process
  ancestors (a handler span between the AWS span and the HttpClient span is
  covered), and a URL counts as absolute only when `://` comes before its
  first `/`, `?` or `#`.

- **.NET: Redis package (task C14b, contract A26, R10; design O8 (b), DN9,
  D-NET15; implemented 2026-11-11, awaiting review).** `AddOtelHelperRedis()`
  uses upstream's DI-resolving `AddRedisInstrumentation()` (0.2.x called
  `AddRedisInstrumentation(connection)` inside a deferred callback and the
  provider build threw `NotSupportedException`, C1 dev B1) and a check-only
  callback that fails the build with `InvalidOperationException` when no
  `IConnectionMultiplexer` is registered (`IServiceProviderIsService`,
  nothing created). The core sanitizer (`Tracing/DbSpanRules.cs`) treats the
  `OpenTelemetry.Instrumentation.StackExchangeRedis` source as a database
  source: status, ADR-014 exception-event and connection-string rules, and
  `RedisStatement` — a `db.statement` / `db.query.text` with more than the
  command (`SetVerboseDatabaseStatements` appends the key or the Lua script)
  becomes the command and one `?`; no semantic-convention key is derived
  (O8 (c); reversed to (b) in fix round 1, below). Measured on compose `redis-test` (`redis:7.4.12-alpine`): failed
  commands whose error text quotes data (WRONGTYPE, Lua `error_reply` with an
  argument, a Lua runtime error over a literal, an unknown command with an
  argument, a wrong `AUTH`) leave no text on the span — no status, no
  description, no `exception` event — so .NET has no Redis exception detail
  to move to a log (input for the A36 Redis scope question). Span names: the
  command; a transaction is one `EXEC` span. Tests: `RedisTests`,
  `RedisIntegrationTests` (compose `dotnet-tests` now starts `redis-test`,
  `REDIS_TEST_URL`, `REDIS_TEST_REQUIRE=1`; CI's `dotnet-test` runs them
  against a `redis` service since fix round 1); 7 mutants each fail a test. README gap rows
  for failed commands and `database/dup`, HOW-TO §14 Redis subsection.
  Migration guide: API item 16, telemetry item 25. No parity case.
  Fix round 1 (2026-11-11, owner decision O8 (b) reversing (c)): Redis spans
  follow the R10 key rule — `db.system.name=redis`, `db.operation.name` and
  `db.query.text` added by default, `db.system` / `db.statement` removed with
  `database`, no key overwritten; the system-key switch is exhaustive (an
  unknown source gets no key). CI `dotnet-test` gets a `redis` service, so
  the integration tests run there; new tests for the stable mode, batches
  (no span, pinned), a double registration and keyed / several
  multiplexers. HOW-TO §14 gains examples (Redis and SQL spans, the
  correlated record on OTLP and stdout, an application-side Redis error
  counter, the fail-fast message) and an "Exceptions: traces vs logs"
  subsection with Grafana trace-to-logs settings (not tested).
- **.NET: Profiling package (task C15, requirement DN9, N11; design D-NET5;
  implemented 2026-11-12, awaiting review).** `ProfilingStartup`, an
  `IHostedService`, reads the prerequisites once per container
  (`ProfilingState`, shared with the tracer build) and calls `Start()` at host
  start; unmet checks give one `otelhelper: WARN` line through the diagnostics
  sink (the container's, else the registration fallback), no start and no
  `PyroscopeSpanProcessor`; a throwing start gives one `otelhelper: ERROR` line
  with the exception type. New checks: `CORECLR_PROFILER` (the Pyroscope CLSID
  `{BD1A650D-AC5D-4896-B64F-D6FA25D6B26A}`, any case, braces), the profiler
  path (`CORECLR_PROFILER_PATH_64` / `_ARM64` / `_32` / `_ARM32` first, then
  `CORECLR_PROFILER_PATH`, the file must exist), `LD_PRELOAD` with
  `Pyroscope.Linux.ApiWrapper` on Linux; `CORECLR_ENABLE_PROFILING` exactly
  `1`. Measured with the `pyroscope/pyroscope-dotnet:0.14.5-glibc-x86_64`
  files on `aspnet:8.0` (`linux/amd64` under emulation) and a Pyroscope 1.10.0
  server: profiles arrived, root spans carried `pyroscope.profile.id`, and each
  check's failure case did what the HOW-TO table says. The logger category
  `OtelHelper.Profiling` is retired (decision 2026-11-12, design D-NET10 (d)
  addition). The default provider is now created by the container and is also
  `IDisposable` (a synchronous `ServiceProvider.Dispose()` threw for the
  `IAsyncDisposable`-only type, found by the new tests). Core declares
  `InternalsVisibleTo` for the Profiling assembly. The HOW-TO's old CLSID
  (`{918728DD-…}`) and library names were wrong; replaced by the measured ones.
  Tests: `ProfilingTests` (55 with theory rows); 13 mutants each fail a test.
  README "Profiling (Pyroscope)", HOW-TO §14 "Profiling (Pyroscope)" (checks,
  success, failure and error examples), root README gap row. Migration guide:
  API item 18, telemetry item 27. No parity case. Not verified: Arm64, musl,
  the .NET 10 runtime with the native profiler.

- **.NET: deprecation warnings (task C16, contract D8, R8, requirement DN3;
  implemented 2026-11-12, awaiting review).** The resolver writes one
  `otelhelper: WARN <variable> is deprecated and will be removed in 1.0; use
  <replacement> variable=<variable> replacement=<replacement>` line through the
  diagnostics sink for each
  of `SERVICE_NAME`, `ENVIRONMENT`, `OTEL_HELPER_SAMPLE_RATIO` and
  `OTEL_HELPER_DISABLED_SIGNALS` that is set (blank under the contract trim set
  = unset), once per container, also when a standard variable or code wins;
  `OTEL_HELPER_EXTRA_INSTRUMENTATION` gives one `… has no effect in .NET and is
  ignored; add the opt-in packages (StaffOps.OtelHelper.Sql, .AWS, .Redis)
  instead` line. Message and attributes as in Go and Node.js (fix round 1:
  `replacement=` is written whole through a new sink path for helper-controlled
  constants, `ReportOnceWithConstants`; user values stay cut at 64 code
  points); the value is never printed. Fix round 1 also: `OTEL_CONFIG_FILE` /
  `OTEL_EXPERIMENTAL_CONFIG_FILE` count as set under the contract trim set (a
  lone U+00A0 now warns; 0.3 branch before: ignored as whitespace). The 7 `xfail:C16` parity
  cases pass (`deprecation.*`, with
  `deprecation.disabled_signals_standard_var_set_still_warns`); .NET parity:
  370 pass, 0 xfail, 17 skip. Tests: `DeprecationTests` (25 with theory rows),
  6 existing tests now ignore the one deprecation line
  (`TestDiagnostics.LinesWithoutDeprecation`); 19 mutants each fail a test.
  README "Deprecated variables", HOW-TO §10 "Deprecated variables" (every
  line verbatim, success = no line). Migration guide: telemetry item 28.
- **.NET: e2e smoke and examples (task C17, requirement "Acceptance" e2e and
  examples rows; design D-NET11, O7; ADR-014).** New compose service
  `dotnet-smoke` (`sdk:8.0`, `testing/e2e/run-dotnet.sh`) and 16 .NET rows in
  `testing/e2e/smoke.sh` (`SMOKE_LANGS` default now `go python node dotnet`):
  gRPC, http/protobuf with an `/otlp` path prefix, a per-signal traces
  endpoint, TLS with a custom CA, and the log/span correlation, all against
  `otel/opentelemetry-collector-contrib:0.160.0` with the markers
  `e2e-smoke-span`, `e2e.smoke.runs`, `e2e-smoke-log`; with `dotnet` selected
  the script also runs `testing/e2e/dotnet-prom-scrape.sh` as one more row
  (`SMOKE_DOTNET_SCRAPE=0` skips it; `testing/verify.sh`'s `e2e` step sets it,
  its `dotnet-scrape` step runs the script). The smoke program
  (`testing/e2e/dotnet-smoke/`) and `dotnet-prom-scrape.sh` build against the
  `StaffOps.OtelHelper` package packed from the tree into a local feed, not
  the project reference. Measured 2026-11-12: 16 `OK` rows and the scrape row
  `OK`; Go, Python and Node.js rows 48 `OK` on the changed script.
  Examples: each csproj takes `-p:OtelHelperVersion=<version>` (then a
  `PackageReference`; unset, the project reference as before); every
  `Dockerfile` packs the helper in a `pack` stage and every `Dockerfile.demo`
  takes CI's packages, both restoring through the new
  `dotnet/example/nuget.packages.config` (`StaffOps.OtelHelper*` only from
  `/packages`) instead of rewriting the csproj with `sed`. `dotnet-api` uses
  the keyed `ActivitySource`/`Meter`, the `dotnet-process` workers inject the
  keyed `Meter`, `dotnet-backend` subscribes its meter `sample-backend.orders`
  through `AdditionalMeters` (before: meters named after `SERVICE_NAME`, not
  exported when `OTEL_SERVICE_NAME` named the service otherwise); the
  backend keeps the O7 key in `appsettings.json` (RPC-shaped server spans,
  measured: one trace process → api → backend of nine spans). Spans that
  recorded an exception message as the status description now set status
  ERROR without one plus `error.type`, the detail staying in the correlated
  ERROR/WARN log (ADR-014). New example `dotnet/example/dotnet-custom-signals`
  with the Go/Python/Node.js names (`orders.process-batch`, `order.process`,
  `order.processed`, `order.duration`, `order.active`, `order.queue.depth`,
  `order processed` / `order failed` / `batch finished`); its failed span
  carries `exception.type` only (Go/Python/Node.js record the message too).
  Docs: `dotnet/README.md` (examples, e2e smoke), `dotnet/HOW-TO.md` (§8
  complete example on the keyed source and ADR-014, "Running the examples and
  the e2e smoke", §4 log scopes: the scopes the helper exports as attributes;
  the activity-tracking `SpanId`/`TraceId`/`ParentId` are no longer exported
  since fix round 1, ASP.NET Core's `ConnectionId`/`RequestId`/`RequestPath`
  still are, as in 0.2.x), `dotnet/TESTS.md`,
  `dotnet/example/README.md`, `dotnet/example/EXAMPLES.md`, `testing/README.md`.
- **.NET: C17 fix round 1 (2026-11-12).** **Log records no longer carry
  `SpanId`, `TraceId`, `ParentId` attributes** (design D-NET10 (g)): the
  generic host's activity-tracking scope repeated the record's own trace
  context (0.2.x and the C17 tree exported it; Go, Python and Node.js emit
  none). The SDK's logger provider gets the factory's scope provider without
  that one scope object, identified by origin (the activity's
  `__ActivityLogScope__` property or the runtime's `ActivityLogScope` type),
  never by key: an application scope named `SpanId` and the opt-in
  `Tags`/`Baggage` scopes are kept, other logging providers still get the
  scope. Kept: ASP.NET Core's `ConnectionId`, `RequestId`, `RequestPath` — new
  root README gap row with a Collector `transform` recipe (validated and run
  against `dotnet-api`). Tests: `ActivityScopeFilterTests` (11), 6 mutants each
  fail a test. CI: new job `e2e-smoke-dotnet` (`SMOKE_LANGS=dotnet`,
  `SMOKE_DOTNET_SCRAPE=0`; same tag gate as `dotnet-prom-scrape`), needed by
  `publish-dotnet` and `publish-dotnet-release`; `example-images` builds
  `dotnet-custom-signals/Dockerfile.demo` (new). The example Dockerfiles and
  `run-dotnet.sh` fail unless `/packages` holds exactly one core package.
  `dotnet-custom-signals` passes its log attributes as the record's state (the
  stdout fallback now writes `order.id`, `order.amount`, `batch.size`,
  `orders.failed`) and prints only the exception type on an unexpected failure.
  Docs: `dotnet/README.md`, `dotnet/HOW-TO.md` and `dotnet/TESTS.md` links to
  ADR-014 and `parity/README.md` are absolute (`mkdocs build --strict` passes),
  HOW-TO §4 (scope filter, Collector recipe, state-based attributes), example
  README/EXAMPLES (`error.type` `FullName` vs short name, `_total` names kept
  for the dashboards).
- **.NET: C17 fix round 2 (2026-11-12).** Migration guide telemetry item 29
  (the three attributes gone, with the queries to check). The scope-filter
  installer only hands the filter to a provider that takes a scope provider; if
  none of the SDK's does, one `otelhelper: WARN the OpenTelemetry logger
  provider accepts no scope provider: the activity-tracking scope (SpanId,
  TraceId, ParentId) will be exported as log attributes` line (3 tests, 4
  mutants). Docs: the Collector recipes for the ASP.NET Core request scope and
  the database exception detail show the `service.pipelines` wiring (both
  `otelcol-contrib validate` clean, contrib 0.160.0); HOW-TO §4 warns against a
  second `LoggerFactory` over the host's providers (scope-aware providers keep
  only the last scope provider: upstream behavior).
- **.NET: documentation pass (task C18, 2026-11-12).** No code change.
  `dotnet/README.md`, `HOW-TO.md`, `TESTS.md`, `example/EXAMPLES.md` (now in
  English) and `example/README.md` describe the 0.3 contract as the branch
  implements it: version notes rewritten, every measured C4–C17 behavior in
  the user docs with the exact `otelhelper:` lines from the code (a new README
  section "Helper diagnostics (standard error)"; HOW-TO §2 on where settings
  are read — environment, `appsettings.json`, code — bound options, keyed DI
  and `ClearProviders`), the exception rule (ADR-014) stated wherever a span
  can carry an exception (the HOW-TO "Mark Span with Error" sample no longer
  puts `ex.Message` on the span; HTTP and gRPC spans still record the message
  and stack trace, now said). Corrected against the code: the stale "the
  Prometheus variables have no effect" text, the OTLP-only `Shutdown()` result,
  the gRPC portless and TLS warning texts, the batch-size defaults. Root
  `README.md` (contract heading for every language, ".NET notes" replacing
  ".NET 0.2.x differences", new gap rows for the `/metrics` requests and the
  resource detectors, the stale ".NET still on 0.2.x" row replaced),
  `AGENTS.md`, `CONSUMING.md` (the `0.3.0-rc.1` install), and the `release` and
  `parity-case` skills (.NET steps). Migration guide: a status note, API items
  19–20, telemetry item 30 and dated notes on items superseded by later tasks.
- **.NET: final validation for `0.3.0-rc.1` (task C19, 2026-11-12).** The five
  packed projects (`StaffOps.OtelHelper`, `.AWS`, `.Redis`, `.Sql`,
  `.Profiling`) declare `<Version>0.3.0-rc.1</Version>`, the version the
  `publish-dotnet-release` job checks against the tag `dotnet/v0.3.0-rc.1`.
  Fixed (C10 code-review LOW): only the first `AddOtelHelper` of the process
  writes the `OTEL_PROPAGATORS` token settings of the runtime propagator; a
  second `AddOtelHelper` (a second host) no longer resets an earlier
  container's resolved settings — its traces-disabled pass-through included —
  before its own container resolves (`PropagatorSetup.Register`; test
  `A_Second_AddOtelHelper_Keeps_The_Resolved_Settings_Until_It_Resolves`;
  HOW-TO §13). SqlClient instrumentation 1.20.2 measured on a real SQL Server
  2022 (span names from `db.query.summary`, sanitized `db.query.text`, the
  ADR-014 exception split with the correlated log record; `dotnet/README.md`
  "Sql (databases)", migration guide telemetry item 6). Not changed, recorded:
  the invalid `OTEL_EXPORTER_PROMETHEUS_HOST` warning keeps the text shared by
  all four languages ("the listener binds every interface"; on .NET every IPv4
  interface, as the README says); the batch-size warning keeps one `variable=`
  (or `option=`) attribute per name — Go and Node.js write one `variable=` with
  the two names joined by a comma (`specs/dotnet-otel-helper/tasks.md` C19).
- **.NET: the helper's exports are no longer counted as application HTTP
  calls (task C19 fix round 1, 2026-11-15).** Each export client sets
  `SocketsHttpHandler.MeterFactory` to a private factory
  (`Exporters/ExportClientMeterFactory.cs`) whose meters are named
  `StaffOps.OtelHelper.Internal.OtlpExportClient`, which no helper provider
  subscribes; disposed with the client. Measured before: every export POST was
  an `http.client.request.duration` point on `System.Net.Http` with the
  Collector as `server.address`, on both protocols. Tests
  `ExportClientMetricsTests` (both protocols, an application request as the
  positive control; two mutants killed). Migration guide telemetry item 31.
  The SDK's "Instrument belongs to a Meter not subscribed" notices for that
  private meter (ten `otelhelper: WARN sdk …` lines per start, measured on the
  first build of the fix) are not forwarded, like the runtime's
  `Private.InternalDiagnostics.*` meters (`SdkTextSanitizer.IsPrivateRuntimeMeterNotice`).
  Also: a Prometheus listener bind that fails with error code 5 (Windows
  access denied: HTTP.sys needs an administrator or a URL reservation for the
  default `http://+:<port>/metrics/` prefix) writes `otelhelper: ERROR the
  Prometheus listener cannot bind: access denied (on Windows the prefix needs
  an administrator or a URL reservation, netsh http add urlacl); change …, set
  an OTLP endpoint, or set OTEL_HELPER_METRICS_PORT=0; the MeterProvider build
  fails` instead of the "port in use" text (`MetricsSetup.BindFailureMessage`;
  tested with an injected `HttpListenerException(5)`, not measured on Windows;
  `dotnet/README.md` Prometheus fallback, root README gap row ".NET on
  Windows"). The five packages carry `dotnet/README.md` as their package
  readme (`PackageReadmeFile`, `dotnet/Directory.Build.targets`). The
  subpackages keep a minimum-only dependency on the core (`>= 0.3.0-rc.1`; no
  upper bound — design D-NET13 note of 2026-11-15).
- **.NET: `0.3.0-rc.2` replaces the unpublished `0.3.0-rc.1` (2026-11-15).**
  The tag `dotnet/v0.3.0-rc.1` (on `bedce89`) failed CI run 43756837495 on both
  legs in one test, `Server_Health_Requests_Get_No_Span_And_Are_Counted(target:
  "/ping#f")`: expected 200, actual 400. ASP.NET Core 8.0.34 (the runner's and
  now `mcr.microsoft.com/dotnet/sdk:8.0`) and 10.0.14 reject `#` in the
  request-target (RFC 9112); 8.0.33 accepted it. No library change: the row is
  removed and `A_Fragment_In_The_Request_Target_Gets_No_Span` accepts 200 or
  400 and asserts no server span. The five packed projects declare
  `<Version>0.3.0-rc.2</Version>`; nothing was published for rc.1, and its tag
  stays where it is.

### Breaking — telemetry output changes (dashboards/alerts)

Go (otel v1.47 / contrib v0.72) and Python (lockstep bounds) change what
reaches the backend. Review dashboards, recording rules and alerts before
upgrading.

- **.NET (task SM11 review, 2026-12-10):** `server.port` on MySqlConnector
  2.x spans is now an integer (the driver writes `net.peer.port` as text,
  which was copied as-is). The ADR-014 database failure record now carries
  the span's `db.system.name`, `error.type` and `db.response.status_code`, as
  in Go, Python and Node.js. The MySQL probe checks the OTLP type of
  `server.port` and waits for the service-graph flush before it reads the
  metric cells.
- **Go `ext/otelsql` (task SM10 follow-up, 2026-12-10; semconv-v1.45
  B84):** DB spans and `db.client.operation.duration` points carry
  `server.address` and `server.port`: new option
  `otelsql.WithServerAddress(host, port)`, else the host and port of a
  PostgreSQL URL or keyword DSN (`host=` / `port=`; `?host=` / `?port=` win in
  a URL; `hostaddr=` is not read) or a go-sql-driver/mysql `tcp(…)` /
  `unix(…)` address, else `PGHOST` / `PGPORT` for the PostgreSQL drivers
  (`PGSERVICE` skips them, as `service=` does). A TCP endpoint without a port
  gets the default (5432, 3306), as the Python, Node.js and .NET helpers
  (owner ruling 2026-12-10: SQL `server.port` is always written); a socket is
  its path without `server.port`; nothing when unknown. Userinfo and query
  values never reach an attribute; a PostgreSQL URL whose password holds an
  unencoded `/`, `?` or `#` gives no endpoint. The `db.sql.*` pool metrics
  are unchanged; the duration series gain two labels. A pgx
  `stdlib.RegisterConnConfig` key is not a DSN: pass `WithServerAddress`.
- **Python (B85):** a SERVER span whose `server.address` is `host:port`
  (contrib ASGI, port other than 80) gets the host in `server.address` and
  the port in `server.port` (int) when absent; `[::1]:8080` -> `::1`. Was
  `10.244.73.169:8080`.
- **Node.js `-sql` (B86):** the ADR-014 record of a failed pg query
  (callback, config callback, promise) carries `exception.stacktrace`,
  bounded as every record (A71), as Go, Python and .NET. pg connect records
  and the mysql2 streaming form still have none.
- **Demo (task SM10, 2026-12-10; specs/semconv-v1.45 B12):** the demo
  PRODUCER and CONSUMER spans carry `messaging.system.name=redis` (semconv
  v1.45). `messaging.system=redis` stays next to it by default and is dropped
  when `OTEL_SEMCONV_STABILITY_OPT_IN` holds `messaging` without
  `messaging/dup`. Queries: `{span.messaging.system="redis"}` ->
  `{span.messaging.system.name="redis"}` (the old query keeps working unless
  the opt-in drops the key). `verify.py demo` selects the producer by
  `messaging.system.name`, and Go `b.db_client` is an expected pass (A43
  closed by SM7). The soak gap file `sr10-gaps.json` drops the rows SM3/SM6
  (gRPC status key) and SM17 (Go HTTP server address and port) fixed.
- **One database client span per call (task SM15, 2026-12-10;
  specs/semconv-v1.45 SV12, SV-D12, B78-B83).**
  - **Connect spans only on failure:** Python SQLAlchemy `connect`, Node.js pg
    `pg.connect` / `pg-pool.connect`, and .NET Npgsql `CONNECT <db>` and
    MySqlConnector `Open` are exported only when the connect fails. A failed
    connect keeps its ERROR span, `error.type` and one log record, sampled or
    not (B78-B80). A successful Node.js `pool.query()` now has 1 span instead
    of 2-3, a .NET command 1 instead of 2. A Node.js pool connect that fails
    with its own `pg.connect`'s error is one span and one record, not two. A
    span started inside a connect that fails is its sibling (a root with no
    caller span). In .NET, an exporter added before `AddOtelHelper()` still
    sees the opens; driver and DNS exemplars recorded during a dropped open
    link to a span that is not exported (owner, 2026-12-09).
  - **Go redisotel (B81):** the handshake spans of a new connection (`HELLO`,
    `CLIENT`) belong to the command that needed the connection and are
    exported only when that command fails, at most 16 per command. Dial spans
    (`connect`) are exported as before: go-redis dials in its own goroutine and
    may hand the connection to another command (owner, 2026-12-10). The first
    command of a new connection has 2 spans instead of 4, and a successful
    call no longer has an ERROR `CLIENT` span.
  - **Node.js ioredis (B82):** the connects ioredis makes itself and its
    handshake commands (`HELLO`, `CLIENT`, `INFO`, `AUTH`, `SELECT`,
    `READONLY`) are held per client and exported only when the client's next
    command fails (the first queued command to finish decides), or at once
    for a failure that has a log record. At most 16 ended spans are kept per
    client; an unended one is never dropped. Exported, they are root traces of
    their own. An explicit `client.connect()` keeps its span.
  - **Node.js mysql2 (B83):** a `pool.query()` / `pool.execute()` whose pool
    cannot connect now has one ERROR span, one log record and one
    `db.client.operation.duration` point (`error.type=_OTHER`); before it had
    none. `PoolCluster` queries and the application's own `getConnection()`
    are not covered.
  - **Not measured:** .NET SqlClient (no SQL Server in the test setup; a
    documented gap).
- **One instrumentation scope per opt-in package, and schema URL 1.45.0
  (task SM14, 2026-12-09; specs/semconv-v1.45 SV11, SV-D11, B72-B77).**
  - **Go, Python, Node.js:** the spans and metrics of the SQL, Redis and AWS
    opt-ins are under `StaffOps.OtelHelper.Sql`, `StaffOps.OtelHelper.Redis`
    and `StaffOps.OtelHelper.AWS`, the same name in the three languages. The
    scope version is the helper version (Go `0.3.0-rc.3`, Python `0.3.0rc3`,
    Node.js `0.3.0-rc.2`), not upstream's. Queries and Collector rules on
    `otel_scope_name` or TraceQL `instrumentation:name` with the old names
    must move:
    - Go: `github.com/XSAM/otelsql` (spans and `db.sql.*`),
      `github.com/redis/go-redis/extra/redisotel` (spans, and now also the
      pool metrics, which used the global provider before), otelaws's scope.
      The helper duration gains a scope version (B73).
    - Python: `opentelemetry.instrumentation.sqlalchemy`, the raw-driver
      dbapi names, `opentelemetry.instrumentation.redis`,
      `opentelemetry.instrumentation.botocore[.<service>]`, and the helper
      meter `staffops_otel_helper.ext.sql` (B74).
    - Node.js: `@opentelemetry/instrumentation-pg`, `-mysql2`, `-redis`,
      `-ioredis`, `-aws-sdk` (B76).
  - **What the scope no longer tells apart:** SQLAlchemy from raw-driver
    spans (Python), node-redis from ioredis (Node.js), and the botocore
    per-service tracer names (Python). pg and mysql2 still differ by
    `db.system.name`, AWS services by `rpc.service`.
  - **Schema URL:** spans keep upstream's. Every instrument the helper owns
    or rewrites declares `https://opentelemetry.io/schemas/1.45.0`, so one
    metric name never has two schema URLs under one scope. Python system
    metrics now declare 1.45.0 (was 1.11.0); their scope name is unchanged
    (B75).
  - **.NET:** keeps the driver and contrib scope names (`Npgsql`,
    `MySqlConnector`, `OpenTelemetry.Instrumentation.SqlClient`,
    `OpenTelemetry.Instrumentation.StackExchangeRedis`, `AWSSDK.<Service>`).
    The helper meter `StaffOps.OtelHelper.Sql` reports the package version
    (`0.3.0-rc.5`, was `0.3.0.0`) and schema URL 1.45.0 (B77).
  - Instrumentations an application runs itself, outside the helper's
    functions, keep their upstream names.
- **Failure texts and URL paths are bounded, in all four languages (task A71,
  2026-12-09; design D1 and D15).**
  - **Failure records:** the body and `exception.message` of every failure
    record the helper writes have at most 4096 characters (Go: bytes), ending
    with `... (cut by otel-helper)`. The text is masked first and cut after,
    never inside a character or a percent escape (a `%%` at the cut is dropped
    too). Stacks are at most 12 KiB (.NET: 12288 UTF-16 units), cut in the
    middle by whole lines. Python's URL processor bounds the status
    descriptions and exception events it passes on.
  - **URL path:** the path in `url.full`, `url.path`, `http.url` and
    `http.target` has at most 2048 bytes. A longer path keeps its first whole
    segments and ends with `/REDACTED`. `http.route` and span names are
    unchanged. Each language cuts the value it exports (Go and Python decode
    `url.path`, Node.js keeps the raw text), so one request can be cut at
    different segments. `http.target` is never read as a URL. A failed URL
    redaction (A70) writes a long path as `/REDACTED`; Node.js now also closes
    `http.url`, `http.target` and `url.path` there. New parity case
    `http.server_url_path_bounded` (404 cases).
  - **Go:** a handler that panics with a failure is now counted in
    `http.server.request.duration`, with `error.type` and the route, and its
    span is named by the route. An abort or a cancellation records no point,
    as with otelhttp alone.
- **Python system and process metrics follow semantic conventions v1.45
  (task SM16, 2026-12-09; specs/semconv-v1.45 B66-B69, B71).**
  - **Renamed:** `system_network_connections` → `system_network_connection_count`;
    `system_network_packets_total` → `system_network_packet_count_total`;
    `system_network_dropped_packets_total` → `system_network_packet_dropped_total`;
    `system_disk_time_seconds_total` → `system_disk_operation_time_seconds_total`;
    `system_swap_usage_pages` → `system_paging_usage_bytes` (the values were
    always bytes; still a Prometheus gauge); `system_swap_utilization_ratio` →
    `system_paging_utilization_ratio`; `process_open_file_descriptor_count` →
    `process_unix_file_descriptor_count`.
  - **Labels:** `state` → `cpu_mode` (`irq` → `interrupt`), `system_memory_state`,
    `system_paging_state` or `network_connection_state` (lower-case:
    `established`, `listen`, …; UDP sockets have none); `cpu` →
    `cpu_logical_number`, now 0-based; `device` → `system_device_name` or
    `network_interface_name`; `direction` → `disk_io_direction` or
    `network_io_direction`; `type` → `cpu_mode` or `process_context_switch_type`;
    `protocol` → `network_transport`. The connection count drops `family` and
    `type` and adds IPv4 and IPv6 together. `cpython_gc_*` lose the `generation`
    label (`cpython_gc_generation` stays).
  - **Removed:** `process_runtime_cpython_*`. Use `process_memory_usage_bytes`
    and `process_memory_virtual_bytes`, `process_cpu_time_seconds_total`,
    `process_thread_count`, `process_context_switches_total`,
    `process_cpu_utilization_ratio` (divided by the CPU count), and
    `cpython_gc_collections_total`, the closest to the old GC count: it counts
    collections, where the old metric was the current allocation count.
  - **Filters:** `OTEL_HELPER_DISABLED_METRICS` and
    `OTEL_PYTHON_SYSTEM_METRICS_EXCLUDED_METRICS` accept the old and the new names.
  - **HTTP clients:** httpx and requests spans write `network.peer.address` and
    `network.peer.port` only when the URL host is an IP address.
  - **Fixed:** an application that instruments `SystemMetricsInstrumentor`
    itself before `setup_telemetry()` keeps its config and labels; setup used to
    reset them. A warning says its metrics keep upstream's names.
- **.NET: the thread-pool metrics are gauges (specs/semconv-v1.45 B70).** With
  System.Diagnostics.DiagnosticSource 11, which OpenTelemetry 1.21 requires,
  `dotnet_thread_pool_thread_count_total` and `dotnet_thread_pool_queue_length_total`
  become `dotnet_thread_pool_thread_count` and `dotnet_thread_pool_queue_length`.
  Stop applying `rate()` to them.
- **A server handler that panics or throws (task A68, 2026-12-09; ADR-014).**
  - **Go `NewHTTPHandler`:** the panic's text is no longer on the server
    span. The span is ERROR with `error.type` (the panic's type when no
    response was sent) and an `exception` event with the type only. The
    message and stack are in one correlated ERROR log record, sampled or not.
    The panic goes on with the same value. `http.ErrAbortHandler` and a
    cancellation are not failures.
  - **Python gRPC:** a handler that raises, or calls `abort_with_status` with
    a server-error code, now makes its SERVER span ERROR with `error.type`.
  - **Node.js gRPC:** a handler that throws now gives a SERVER span (ERROR,
    `UNKNOWN`) and one record, where there was neither. A callback error
    without a `code` makes the span ERROR.
  - **Error rates read from spans can rise.**
- **A recorded URL query has at most 2048 bytes, in all four languages (task
  A69, 2026-12-09).**
  - **What is cut:** the query in `url.full` and `url.query` (and `http.url`,
    `http.target`), between two parameters, with one last `REDACTED` for
    the rest. A fragment above 2048 bytes is `#REDACTED`. Shorter queries are
    unchanged.
  - **Why:** short values grew when they were redacted or encoded, and one
    client could make an export so large that the Collector refused it
    together with other spans.
  - **Node.js:** a 1 MB query no longer takes seconds of CPU on Node.js 24 and
    26. The query text differs from Go, Python and .NET in five cases, because
    Node.js writes it again through `URLSearchParams`; see `nodejs/HOW-TO.md`.
  - **Node.js `fetch`:** client spans carry `http.request.method_original`
    only when it differs from `http.request.method`.
- **Redis and AWS error text moves from spans to a correlated log (tasks A52,
  A53, 2026-12-08; ADR-014).** Go `ext/otelredis`, Python `[redis]` and
  `[aws]`, Node.js `-redis` and `-aws`.
  - **What moves:** the `exception` event of a failed span has
    `exception.type` only. The text and the stack are in one ERROR log record
    with the span's `trace_id` and `span_id`, sampled or not, retries
    included. Queries on `exception.message` of these spans must read the logs.
  - **What the record leaves out:** Redis arguments the server quotes,
    credentials, signatures and quoted response bodies. The text has at most
    4096 characters. Request values an AWS service quotes stay: treat the log
    as sensitive.
  - **No record for:** a missing key, a call you cancelled, an S3 `304`
    (Python), and the handshake commands go-redis and ioredis send themselves.
  - **Cluster clients:** one record if and only if your call fails, with the
    error it receives. A redirect the client follows, and further shards that
    fail, write none.
  - **`NOSCRIPT`:** a script that is not loaded yet writes one record with
    `db.response.status_code=NOSCRIPT`, although the client's script helper
    then returns the value.
  - **Failures that were hidden:** Go pipelines with a failure behind
    `redis.Nil`, and failed Go cluster pipelines, are now ERROR. ioredis
    commands rejected on a closed connection, and node-redis cluster
    pipelines, now end their spans. An ioredis Cluster span has the call's
    final result. Error ratios can rise.
  - **Python:** a Redis reply that your response callback or the decoder
    rejects leaves the span Unset; in a pipeline that stops there the span is
    ERROR and the record has no text.
  - **`redis` 4 (Node.js):** a cluster `multi()` no longer throws a
    `TypeError`; its commands are not traced.
  - **Go:** `ext/otelredis` now requires the core module.
  - **Known limits:** go-redis `ClusterClient.Watch`; `@redis/client` before
    5.1.1 (each followed redirect writes a record) and before 6.2.0 (no record
    when no node is reachable); ioredis `enableAutoPipelining` on a Cluster
    client that never connected (no record) or on a closed one (the calls of
    one pipeline share a record).
- **SQL query span names follow semconv v1.43 in all four languages (task
  A57, 2026-12-01; soak gap AG18).**
  - **The summary:** SQL query spans now carry `db.query.summary`, the
    statement's operations and tables in order, as written. Examples:
    `INSERT orders`, `SELECT orders customers`, `CREATE TABLE orders`,
    `PRAGMA`, and `CREATE USER` without the principal's name.
  - **The name:** spans are named by the summary. Without one, they are named
    after `db.namespace` (never SQLite's file path), else
    `server.address:port`, else `db.system.name`.
  - **What the parse reads:**
    - the first 65 536 characters only;
    - comments and literals never count;
    - in every dialect, a `'…'` string that contains a backslash ends what is
      read (fail closed).
  - **Caching:** Go and Python cache the summaries of statements up to 4 KiB,
    in memory only; they are never exported.
  - **An instrumentation's own summary wins.** OpenTelemetry SqlClient writes
    one in its stable semconv mode.
  - **Checks:** the rule is the same in Go `ext/otelsql`, Python `[sql]`,
    Node.js `@staffops/otel-helper-sql` and .NET (the `AddOtelHelperSql`
    drivers). It is checked by the shared vectors in
    `parity/sql-query-summary.json` (145 summaries) and by the differential
    harness `tools/sql_summary_fuzz/` (60 285 inputs, 0 differences across the
    four languages).
  - **Old names that are gone:**
    - Go `sql.conn.exec`, `sql.conn.query`, `sql.stmt.*`;
    - Python `INSERT <database>`, `ATTACH <sqlite path>`;
    - Node.js `pg.query:<WORD> <database>` and the mysql2 first word;
    - .NET Npgsql `postgresql`.

    Spans without a query text keep their names. The duration metrics are
    unchanged.
  - **Python:** contrib sqlalchemy's `db.operation.name` (first word plus
    database name) is no longer written on SQL spans (owner, 2026-12-01). The
    legacy `db.operation` of the dup mode stays.
  - **Demo fixtures:** the recorded fixtures keep the old names until they are
    re-recorded from the combined-tag images.
- **SQL `db.client.operation.duration`: the same attribute set in every
  language (task A55 and owner rulings R1, R4–R6, 2026-12-01; soak gap AG15).**
  - **The set:**
    - always: `db.system.name`, `db.namespace`, `server.address`,
      `server.port`;
    - on a failure: `error.type`, set to the database code or `_OTHER`, and
      `db.response.status_code`;
    - never: `db.operation.name` and `db.query.summary`.
  - **.NET:** the helper records the metric for Npgsql and MySqlConnector,
    sampled or not.
    - Meter `StaffOps.OtelHelper.Sql`, one per process with reference
      counting; semconv buckets.
    - Npgsql's own instrument, which had no namespace and no `error.type`, is
      dropped. MySqlConnector had no duration instrument.
    - MySqlConnector points are recorded about 0.1–0.3 s late, without an
      exemplar, so that failures tagged after the span ends are not lost.
      `ForceFlushOtelHelper` and provider disposal record what is pending.
    - Unsampled driver activities reach tracer processors as record-only
      spans. They are sanitized and never exported. Sanitizing costs about
      0.9 µs per span; the summary and rename are skipped for them. A point
      that cannot be recorded is reported once as an `otelhelper:` warning.
    - Npgsql commands excluded by `CommandFilter` or `BatchFilter` record no
      point.
    - SqlClient's instrument keeps only the keys above.
    - Exemplars on a successful Npgsql command still point at the parent span
      (A43 stays open).
  - **Go `ext/otelsql`:** one point per statement. Only the query and exec
    methods count; connect, ping, reset_session, rows and the transaction
    methods do not. `db.operation.name` (XSAM's method name) is removed, and
    `error.type` is the SQLSTATE or MySQL error number, else `_OTHER`, as on
    the span.
  - **Node.js `@staffops/otel-helper-sql`:** instrumentation-pg's first-word
    `db.operation.name` is removed.
  - **Breaking (dashboards):**
    - the .NET series move from scope `Npgsql` to `StaffOps.OtelHelper.Sql`;
    - Go's per-method series merge into one series per pool;
    - queries grouped by `db_operation_name` on this metric get an empty
      label.
  - **Demo cells:** they flip when the new images are deployed (demo DE26).

| Signal | 0.2.0 | 0.3.0 | Escape hatch |
|---|---|---|---|
| **BREAKING** Go runtime metrics | `process.runtime.go.*` (`goroutines`, `gc.count`, `gc.pause_ns`, `mem.heap_*`), `runtime.uptime` | `go.memory.used`, `go.memory.limit` (only when `GOMEMLIMIT` is set), `go.memory.allocated`, `go.memory.allocations`, `go.memory.gc.goal`, `go.goroutine.count`, `go.processor.limit`, `go.config.gogc` | `OTEL_GO_X_DEPRECATED_RUNTIME_METRICS=true` emits the old `process.runtime.go.*` / `runtime.uptime` set **in addition to** the new one (additive in contrib `runtime` v0.72) |
| **BREAKING** Go HTTP server / client metrics | `http.server.duration` / `http.client.duration` (ms; `http.method`, `http.status_code`, `net.host.name`) | `http.server.request.duration` / `http.client.request.duration` (s; `http.request.method`, `http.response.status_code`, `server.address`) | none: otelhttp v0.72 emits only the stable semconv |
| **BREAKING** Go HTTP size metrics | `http.server.request.size`, `http.server.response.size`, `http.client.request.size`, `http.client.response.size` (counters) | `http.server.request.body.size`, `http.server.response.body.size`, `http.client.request.body.size` (histograms); `http.client.response.size` has no replacement | none |
| **BREAKING** Go gRPC metrics | `rpc.server.duration` / `rpc.client.duration` (ms; `rpc.system`, `rpc.service`, `rpc.method="Method"`, `rpc.grpc.status_code` int) | `rpc.server.call.duration` / `rpc.client.call.duration` (s; `rpc.system.name`, `rpc.method="pkg.Svc/Method"`, `rpc.response.status_code`) | `OTEL_SEMCONV_STABILITY_OPT_IN=rpc/dup` (both sets) or `rpc/old` (otelgrpc v0.72); `rpc/old` is not a full restore: the status attribute is `rpc.response.status_code` (string) even then |
| **BREAKING** Go `ext/otelaws` attributes | semconv v1.21 (`rpc.system` + `rpc.service`) | semconv v1.43 (`rpc.system.name`) | none |
| **BREAKING** Go HTTP server span names | the `operation` argument of `NewHTTPHandler` | `<METHOD> <route>` from the `http.ServeMux` pattern (`GET /orders/{id}`), or `<METHOD>` without a pattern | none; `dashboards/03-traces-reliability.json` groups by span name, so those series break |
| Go gRPC health RPCs | `Check` traced and counted in `rpc.server.duration` (the server filter never matched); `Watch` and all client RPCs emitted no metrics; client-side health spans dropped | `Check` and `Watch` counted in `rpc.server.call.duration` (only `Watch` counting is new), their server spans dropped by the health sampler (A7-go); client RPCs counted in the new `rpc.client.call.duration`, except health calls (no client span, no client metric) | exclude `rpc_method=~"grpc.health.v1.Health/.*"` in SLO queries (long-lived `Watch` streams inflate tail latency) |
| **BREAKING** Go HTTP health requests | `/ping /health /healthz /ready` (exact) through `NewHTTPHandler`: no span **and no metric** | `/health /healthz /ready /readyz /live /livez /ping /metrics` (exact, case-insensitive, trailing slash and query ignored): no server span, but **counted** in `http.server.request.duration` | exclude health routes (`http_route` / probe paths) in SLI queries; `WithHealthPaths(...)` changes the list |
| Go resource `schema_url` | `https://opentelemetry.io/schemas/1.26.0` | `https://opentelemetry.io/schemas/1.43.0`, the contract literal shared with Python and Node.js (the helper builds its resource with `resource.NewWithAttributes`, no merge with `resource.Default()`) | — |
| Python resource | — | on sdk ≥ 1.45 the SDK adds `service.instance.id` (one value per process: a new label per restart where resource attributes become labels) | — |
| **BREAKING** Python Prometheus names of Gauges in unit `1` (A21) | `system_cpu_utilization` (no suffix) | `system_cpu_utilization_ratio`, as Go (OTel Prometheus compatibility spec); OTLP names unchanged | none; update the PromQL |
| **BREAKING** Python resource `schema_url`, `telemetry.sdk.*`, extra detectors (A16) | no schema URL; `telemetry.sdk.*` overridable through `OTEL_RESOURCE_ATTRIBUTES`; `OTEL_EXPERIMENTAL_RESOURCE_DETECTORS` attributes (`process.*`, `os.*`, `host.*`, …) | `https://opentelemetry.io/schemas/1.43.0`; `telemetry.sdk.*` always the SDK's; detector attributes gone (warned) | add host/process attributes in the Collector (`resourcedetection`) |
| **BREAKING** gRPC span names (A30) | Python `/pkg.Svc/Method`, Node.js `grpc.pkg.Svc/Method` | `pkg.Svc/Method` in every language (semconv `{rpc.method}`; Go unchanged) | none |
| **BREAKING** Go Redis span names (A30) | `set`, `redis.pipeline set get`, `redis.dial` | `SET`, `SET GET`, `connect` (as Python and Node.js; `db.operation.name` stays `set`) | none |
| **BREAKING** AWS attribute values (A30) | Go SNS `messaging.system=aws_sns`, Go SQS `server.address=<queue URL>`, Python SQS `messaging.system=aws.sqs`, Node.js `db.system.name=dynamodb` | `aws.sns`, the request host (+ `server.port`, every Go AWS span), `aws_sqs`, `aws.dynamodb`; DynamoDB `db.system=dynamodb` in every language unless the stable database mode | `OTEL_SEMCONV_STABILITY_OPT_IN=database` drops the legacy `db.system` only |
| **BREAKING** HTTP opt-in metrics (A30, 2026-11-06) | Go: `http.{server,client}.request.body.size`, `http.server.response.body.size`; Python: also `http.server.active_requests` and the old `*.size` names | only the two durations by default | `OTEL_HELPER_HTTP_OPT_IN_METRICS=true` (code: `WithHTTPOptInMetrics`, `http_opt_in_metrics`, `httpOptInMetrics`) |
| **BREAKING** Go AWS RPC keys (A30, 2026-11-06) | `rpc.system.name=aws-api`, `rpc.method=<Service>/<Operation>` (0.3.0 release candidates) | legacy `rpc.system`, `rpc.service`, `rpc.method=<Operation>` (as Python and Node.js); SNS `messaging.operation.name` `Publish` (was `publish_input`) | `OTEL_SEMCONV_STABILITY_OPT_IN=rpc` (current keys) or `rpc/dup` (both) |
| **BREAKING** Python AWS span names and kinds (A30, 2026-11-06/08) | SNS publish `<topic> send`; SQS spans CLIENT; portless `http://` endpoint `server.port=443` | `SNS.Publish`; SQS send PRODUCER, receive CONSUMER; `server.port=80` | none |
| **BREAKING** Node.js AWS span names (A30, 2026-11-06/08) | `<queue> send` / `<queue> receive` / `<topic> send` / `<function> Invoke` (kinds PRODUCER/CONSUMER unchanged) | `SQS.SendMessage`, `SQS.ReceiveMessage`, `SNS.Publish`, `Lambda.Invoke` | none |
| **BREAKING** Go AWS span kinds (A30, 2026-11-08) | every call CLIENT | SQS/SNS send and publish PRODUCER, SQS receive CONSUMER, others CLIENT | none |
| Trace-derived telemetry (A30, all languages) | service-graph edges, spanmetrics `span_name` / `span_kind` series, Collector `filter` / tail-sampling rules and TraceQL keyed on the old names or kinds; Go DynamoDB node `server="aws.dynamodb"`; alerts and KEDA/HPA triggers on Python `http_server_active_requests` and the body-size series | see "Trace-derived telemetry" in each language's migration item 30 and the Node.js note under Internal | update the rules; `absent()`-free alerts go silent on removed series |

Python HTTP metrics switch to the stable semconv too in 0.3.0 (R10/D12 — see
the Python section below), so both languages emit `http.server.request.duration`
in seconds. Python gRPC emits no RPC metrics (upstream
`opentelemetry-instrumentation-grpc`), so RPC latency queries apply to Go
services only.

Span-name queries: filter on `http.route` instead, or on
`name =~ "<METHOD> /…"`. The shared dashboards in `dashboards/` query only
application-defined metrics, Collector `spanmetrics` and custom span names, so
none of the renamed metric names above appear in them; the "Span Duration P95
by Operation" panel groups by `span_name` and shows the new Go HTTP span names
after the upgrade.

A30 renames more spans (see the table above): gRPC `pkg.Svc/Method` in Python
and Node.js, Go Redis `SET` / `SET GET` / `connect`, Python and Node.js AWS
`<Service>.<Operation>`. A panel or spanmetrics dimension on `span_name` shows
the new names after the upgrade, and series on the old names stop; the same
for `span_kind` on Go SQS/SNS spans and Python SQS spans (a Python SNS publish
was already PRODUCER). Collector `filter` and
tail-sampling rules, TraceQL queries and alerts on the old names or kinds stop
matching without an error. The repo's dashboards are safe: no panel uses a
renamed span or a dropped metric.

### Go — detailed changes

- **Fixed (Go): `ext/otelrabbitmq` queue-depth gauge could break the connection after an abandoned read (found by
  CI on Go 1.27, 2026-12-16).** When a collection hit its deadline, the channel was closed while a passive declare was
  still in flight; the abandoned reader then sent the next declare on that channel after `channel.close`, and RabbitMQ
  closed the whole connection (504). The reader now stops at the deadline and the channel is closed only after it
  returns, so nothing is sent after `channel.close`.
- **Fixed (Go): `ext/otelrabbitmq` maps a returned mandatory message (messaging task MX22, owner ruling
  2026-12-16).** A mandatory message the broker returns (`Basic.Return`) now ends its `PublishWithDeferredConfirm`
  send span ERROR at its confirm, with the reply code's name: `no-route` (312), `no-consumers` (313), else `_OTHER`,
  as Python and .NET. The channel's confirm tracker registers its own `NotifyReturn` listener, always drained by its
  goroutine; a return is matched by the span id and trace id of the message's `traceparent` header, so a return
  without that header keeps the confirm's result. Precedence: a channel or connection close, then the return, then
  `broker-nack`. `Publish` without confirms still ends at the write. Supersedes the 0.3.0 note that Go does not map
  `Basic.Return`.
- **Added (Go): `go/ext/otelkafka` (franz-go `kgo` v1.22.4; task MX5,
  2026-12-12; specs/messaging-instrumentation).**
  - `otelkafka.New(opts...)` returns one instrumentation per `kgo.Client`;
    `k.ClientOpts()` installs its hooks (`HookNewClient`,
    `HookProduceRecordBuffered`, `HookProduceRecordUnbuffered`). franz-go's
    `kotel` plugin is not used. Options: `WithTracerProvider`,
    `WithMeterProvider`, `WithMessageKey`, `WithLinkOnly`,
    `WithDestinationTemplate`, `WithServerAddress`.
  - One PRODUCER span `send {topic}` per produced record, from buffering to
    the promise (linger and broker acknowledgement included), with
    `messaging.destination.partition.id` and `kafka.offset` after the ack.
    `k.Process(ctx, rec, fn, opts...)` gives the CONSUMER span
    `process {topic}`. Semconv v1.45.0 keys only; `server.address` /
    `server.port` are the client's first seed broker; `messaging.client.id`
    when configured (franz-go's default `kgo` is not recorded);
    `messaging.consumer.group.name` from the client's group.
  - Propagation through the global propagator into a new header slice
    (the caller's is never written; every header the propagator owns, a stale
    `tracestate` included, is replaced); a repeated header's last value wins;
    `fn` runs with the extracted baggage. The process span is a child of the
    creation context and links to it (and to the ambient span); `LinkOnly()` /
    `WithLinkOnly()` give the semconv link-only shape; `WithLinks(...)` adds
    links.
  - Outbox: `StoreContext(ctx)` and `WithOutbox(ctx, stored)` (send span under
    the stored context, linked to the relay span; the first diagnostics line
    at once, then at most one per reason every five minutes with the count
    since the last line, owner ruling 2026-12-12). Send links:
    `WithSendLinks(ctx, links...)`.
  - Failures: a send failure is ERROR with the Kafka protocol name
    (`MESSAGE_TOO_LARGE`, also for franz-go's own size check) or the D15
    type, and writes no record. A handler error or panic is ERROR with the
    D15 type and one ERROR record in the process span's context under scope
    `StaffOps.OtelHelper.Kafka`; the panic is re-raised. `context.Canceled`
    is not a failure. No exception event.
  - Metrics: `messaging.client.operation.duration`,
    `messaging.client.sent.messages`, `messaging.client.consumed.messages`,
    `messaging.process.duration`, sampled or not, recorded with the span
    current (exemplars name the messaging span); never the partition, offset,
    key or client id.
  - A client that also has `kotel` hooks gets no helper send span (one
    diagnostics line). The Go `kafka_message` parity cases pass.
  - CI: `otelkafka` joins `GO_EXT_RELEASED`; its ≥ 90 % coverage gate is
    blocking, as `otelmongo`'s. `testing/verify.sh` builds and tests it.
- **Added (Go): `go/ext/otelrabbitmq` (github.com/rabbitmq/amqp091-go >= v1.17.0;
  task MX6, 2026-12-12; specs/messaging-instrumentation).**
  - `otelrabbitmq.Dial(url, opts...)` / `DialConfig(url, cfg, opts...)` return the
    connection and an `*Instrumentation` whose `server.address` / `server.port`
    are the URL's host and port (never its userinfo or vhost);
    `New(WithServerAddress(host, port))` for a connection made otherwise.
    Options per instrumentation: `WithTracerProvider`, `WithMeterProvider`,
    `WithConfirmTimeout` (default 30 s), `WithLinkOnly`; invalid values make
    `New` fail. Per call: `LinkOnly()`, `WithLinks(...)`,
    `WithDestinationTemplate(string)`, `WithQueue(name)` (a delivery that did
    not come through `Consume`), `WithQueueFlags(QueueFlags{Anonymous, Temporary})`.
  - Send: `inst.Publish(ctx, ch, ...)` over `PublishWithContext` and
    `inst.PublishWithDeferredConfirm(ctx, ch, ...)` over
    `PublishWithDeferredConfirmWithContext`: one PRODUCER span
    `publish {exchange}` (`amq.default` for the default exchange), semconv
    v1.45.0 keys only, the context and baggage injected with the global
    propagator into a copy of the headers. A raw `Channel.PublishWithContext`
    has no span and no propagation.
  - Deferred confirms (design MQ-D24): the span ends when the confirm
    resolves. A nack is `error.type=broker-nack`; a confirm lost to a channel
    or connection close ends the span with the close reason
    (`connection-forced`, `frame-error`, `channel-error` for an application
    close) as soon as the close is notified, with or without
    `Config.Recovery`; no confirm within the timeout is `confirm-timeout`.
  - Consume / process: `otelrabbitmq.Consume(ch, queue, ...)` records the queue
    on each delivery and wraps its `Acknowledger`; `inst.Process(ctx, d, fn,
    opts...)` is the CONSUMER span `process {queue}`, a child of the creation
    context with a link to it (and to the caller's span); `LinkOnly()` /
    `WithLinkOnly()` give the semconv link-only shape. Server-named (`amq.gen-*`)
    and `WithQueueFlags` queues set `messaging.destination.anonymous` /
    `temporary` and are left out of the name. A `Nack` / `Reject` on an active
    process span sets `otelhelper.messaging.settlement` /
    `otelhelper.messaging.requeue` and keeps its status (`multiple=true` covers
    every active span of the channel); `otelrabbitmq.Nack` / `Reject` for other
    deliveries.
  - Outbox: `StoreContext`, `WithOutbox` (send span under the stored context, a
    link to the relay span, the stored baggage injected), `WithSendLinks`. An
    invalid stored map writes its diagnostics line at once, then at most one
    line per reason every 5 minutes with the count since the last line (owner
    ruling 2026-12-12, all four languages); none with `OTEL_PROPAGATORS=none`.
  - Failures: a send failure marks the span only (lower-hyphen AMQP names,
    else the Go type); a handler error or panic is ERROR with its D15 type and
    one correlated ERROR record under scope `StaffOps.OtelHelper.RabbitMQ`;
    cancellation is not a failure; no exception event.
  - Metrics: `messaging.client.operation.duration`,
    `messaging.client.sent.messages`, `messaging.client.consumed.messages`,
    `messaging.process.duration`, sampled or not, each in its span's context
    (exemplars). Their destination is `messaging.destination.template`: the
    template, else the exchange (`amq.default`), never the composite
    destination name or the routing key (an anonymous queue gives one series
    per exchange; design MQ-D14 correction).
  - `inst.RegisterQueueDepth(conn, queues, opts...)` adds the gauge
    `otelhelper.rabbitmq.queue.messages` (ready count from a passive declare;
    `WithQueueDepthTimeout(d)`, default 2 s). The vhost appears only on this
    gauge (`otelhelper.rabbitmq.vhost.name`), never on spans or the other
    metrics. With `Config.Recovery` the gauge never closes its channel, so it
    cannot stop the application's connection recovery; a missing or refused
    queue is read last, so it does not hide the others.
  - The Go `amqp_message` parity cases pass (18). The parity and test queues
    are durable (RabbitMQ 4 deprecates transient non-exclusive queues). Limits
    recorded in the package documentation: one goroutine per channel that uses
    deferred confirms until the channel closes; a real nack followed at once by
    a close can be reported with the close reason.
- **Added (Go): `go/ext/otelmongo` (MongoDB Go driver v2 >= v2.5.0; task
  MT4, 2026-12-10; specs/mongodb-instrumentation).**
  - Wrapper types (`Client`, `Database`, `Collection`, `IndexView`,
    `SearchIndexView`, `Cursor`, `ChangeStream`, `Session`) built by
    `otelmongo.Connect(ctx, uri, opts...)`; driver client options go through
    `WithClientOptions(...)`.
  - One CLIENT span per API call, retries included, named
    `{operation} {collection}`, semconv v1.45.0 keys. `server.address` /
    `server.port` come from the connection string (no credentials, no
    query); `network.peer.*` is the last attempt's server. A retried attempt
    is a span event `otelhelper.db.attempt_failed`.
  - Cursors: a span per `getMore`, linked to the cursor-creating span, with
    `db.mongodb.cursor_id`. Transactions: commit and abort spans;
    `WithTransaction` is an INTERNAL span `transaction`.
  - Failures: ERROR with the server code in `db.response.status_code` /
    `error.type` (bulk: lowest index first). `ErrNoDocuments` and
    cancellation are not failures. One correlated ERROR record per failure
    under scope `StaffOps.OtelHelper.Mongo`; sensitive commands record no
    text.
  - `db.client.operation.duration` once per call, the operation span as
    exemplar; `WithoutMetricTarget()` drops namespace and collection. No
    query text. GridFS, `ClientEncryption` and libraries using driver types
    directly are not instrumented. The Go `mongo_command` parity cases pass.
  - Internal: `internal/exclog.WithScope` / `EmitScoped` (records under an
    instrumentation's own scope) and `internal/paritytest` (fixture helpers
    shared by the core and ext runners).
  - A client-side failure reports the cause's type in `error.type`, the
    `exception` event and the record (`context.deadlineExceededError` for a
    client deadline, the network error type for a closed connection), not
    the generic `mongo.CommandError` wrapper (semconv `db/mongodb.md` note 5;
    k8s01 run mt7a, 2026-12-11).
- **Added (Go): `WithDisabledTracers(patterns)` (specs/scope-filter, A65,
  task SFT4, 2026-12-10).**
  - Tracers whose name matches a pattern record nothing. Patterns use the
    metric-pattern glob, anchored and case-sensitive.
  - A disabled tracer returns a non-recording span with the parent's span
    context. Child spans, the injected `traceparent`, log records and
    exemplars keep the original parent; the helper's HTTP client span under a
    disabled Kiota span is recorded with the caller's span as parent.
  - Names starting with `StaffOps.OtelHelper.` are never disabled. A pattern
    that can match one is warned, and so is a pattern made only of `*`. One
    INFO line, `disabled tracers: ...`, per `Setup`.
  - No environment variable. Traces only. Without a usable pattern nothing
    changes.
  - New `SDKTracerProvider()` returns the current global's SDK provider,
    unwrapped. While a pattern is set the global is a wrapper (it forwards
    `ForceFlush` / `Shutdown`, plus `Unwrap()`), so use it instead of
    `otel.GetTracerProvider().(*sdktrace.TracerProvider)`.
  - Under a disabled tracer, ext instrumentations write no failure record.
    `WithSpan` / `RecordFailure` still write one, with the parent's ids,
    without marking the parent or the HTTP server metric's `error.type`.
  - A panicking handler under a disabled server span (otelhttp's scope
    listed) still writes its one record (owner ruling 2026-12-10). With that
    scope listed, the server metric's `error.type` is the status code, or the
    panic's type when no status was sent.
  - Migration note: a pattern on an ext module's former upstream scope name
    (`github.com/XSAM/otelsql`, `github.com/redis/go-redis/extra/redisotel`,
    contrib otelaws) does not affect that module, whose spans now carry
    `StaffOps.OtelHelper.<Package>`.
- **Go HTTP client: `error.type` on the client metric, and client span name
  `{method}` (tasks A56, A58, 2026-11-30; soak gaps AG16, AG19).**
  - **Fixed, `error.type` (A56):** `NewHTTPTransport` now records `error.type`
    on `http.client.request.duration` when the response status is 400 or more
    (or below 100). The value is the status code, the same as on the client
    span. For 4xx and 5xx this matches Python, Node.js and .NET.
  - **Transport errors** keep the Go error type (`net.OpError`).
  - **An application `error.type`** set in the client Labeler
    (`otelhttp.ContextWithClientLabeler`) wins on the metric when the request
    fails on its status code. On a transport error, otelhttp's type name wins.
  - **The application's Labeler** is copied when the request starts and is
    never modified. Attributes added to it later do not reach that request's
    metric.
  - **Changed, span name (A58):** HTTP client spans are named `{method}`
    (`POST`) instead of otelhttp's `HTTP POST`, as in the other languages. A
    non-standard method gives `HTTP`. Server span names are unchanged. Update
    queries and dashboards that match `HTTP <method>`. The demo dashboards do
    not.
  - **Return type:** `NewHTTPTransport` no longer returns an
    `*otelhttp.Transport`; the declared type is still `http.RoundTripper`. It
    implements `CloseIdleConnections` and forwards it to the wrapped transport.
  - **Documented difference:** for a status below 100 or of 600 and up, Go
    and Python write `error.type` on the client metric. Node.js and .NET do
    not.
  - **Not yet tightened:** `verify.py demo` accepts both span names until the
    new Go demo image is deployed (demo DE24).
- **gRPC spans carry no status description (task A37, ADR-014 decision 4;
  contract design D15, amendment 2026-11-19).** otelgrpc v0.72.0 wrote the
  gRPC status message as the span status description — on CLIENT spans for
  every non-OK status (the peer's text), on SERVER spans for `UNKNOWN`,
  `DEADLINE_EXCEEDED`, `UNIMPLEMENTED`, `INTERNAL`, `UNAVAILABLE` and
  `DATA_LOSS` (the handler's `status.Error` text or a plain error's
  `Error()`), which can quote request values. `GRPCServerHandler` /
  `GRPCClientHandler` (and the `GRPCServerOption` / `GRPCDialOption`
  wrappers) now hand otelgrpc a copy of `*stats.End` whose error has the
  same code and no message: status code, `error.type` (A46),
  `rpc.response.status_code` and the RPC metrics are unchanged, the caller
  still gets the full status, and an application's own `SetStatus` on the
  RPC span keeps its description (no span wrapper is put in the context).
  No log record (Go errors carry no exception object; owner decision 7);
  otelhttp is unchanged (its server sets no description, its client
  transport's description is a transport error). Tests:
  `exception_detail_test.go`.

- **A37 review round (2026-11-19).** `NewHTTPTransport` client spans now
  drop the status description too (coordinator ruling R3, a security fix):
  otelhttp v0.72.0 wrote a failed round trip's `err.Error()` there
  (`transport.go:302,378,395`), and a `*url.Error` quotes the whole URL —
  a presigned URL's credential, signature and session token reached the
  span, as A28 redacts only `url.full`. The code is kept; the request context
  keeps the SDK span. Correction to the entry above: otelhttp is no longer
  unchanged, and an application's own `SetStatus` description on a gRPC RPC
  span survives only when the RPC ends OK or with a code otelgrpc leaves
  Unset — on a failure otelgrpc's own `SetStatus` replaces it, now with an
  empty description. Tests: `urlredact_test.go` (failing dial with a
  presigned URL), `exception_detail_test.go` (application status then
  INTERNAL, a bidi stream).

- **A37 re-review (2026-11-19, review N5).** The `NewHTTPTransport`
  description drop is also defense in depth: a custom `RoundTripper`'s error
  and a body read/write error can quote the URL too. Test:
  `urlredact_test.go` (a RoundTripper whose error quotes a presigned URL).

- **SQL exception detail goes to a correlated log (task A36, ADR-014;
  design D1 row "DB error text in exception events", amendment 2026-11-18).**
  A failed `ext/otelsql` operation's `exception` event (XSAM
  `span.RecordError`) carried the driver's error text, which can quote a
  statement value or row data (`Duplicate entry 'x'`). It now keeps only
  `exception.type` (the `WithSpan` rule: an `ErrorType()` method in the
  chain, else `semconv.ErrorType`, e.g. `*pgconn.PgError`), and each
  recorded error writes one ERROR log record in the span's context (same
  `trace_id` / `span_id`, sampled or not) through the helper's log channel —
  OTLP with a logs exporter, else the stdout JSON fallback with `trace_id` /
  `span_id` after `msg` — with body and `exception.message` = `err.Error()`,
  `exception.type` and `exception.stacktrace` = `debug.Stack()` where XSAM
  records the error, without the helper's frames (starts at
  `github.com/XSAM/otelsql.recordSpanError`). Mechanism: `Open` passes XSAM
  a TracerProvider wrapper from the new internal package
  `go/internal/exclog` (shaped for reuse by `ext/otelredis`), whose hook the
  core sets in `init`; `ext/otelsql` therefore now requires the core module
  (`replace => ../..` on the branch; a release tags the core first). Logs
  can now carry the database's error text: treat the log pipeline as
  sensitive. Tests: `ext/otelsql/a36_test.go`, `exclog_test.go`,
  `internal/exclog/exclog_test.go`. Redis (A26) and AWS are not changed.

- **A36 review round (2026-11-19).** The `ext/otelsql` record now also
  carries `db.system.name` and, when the error has a code,
  `db.response.status_code` and `error.type` (computed, so an unsampled span's
  record has them too); a cancellation (`context.Canceled`, a gRPC `Canceled`
  status) keeps its type-only event and writes no record, as `WithSpan`; a
  second `RecordError` with the same error on one span (pgx `Rows.Err` then
  `Close`) is skipped. `internal/exclog` is a cross-module contract frozen
  within a major version (`contract_test.go` asserts the signatures); CI
  builds `ext/otelsql` without its `replace` against the required core tag
  (blocking on `v*`), and the release skill tags `go/vX` before
  `go/ext/otelsql/vX`. Severity stays ERROR (ADR-014 Deviation). Redis moves
  to task A52.

- **OTLP redirects refused (task A31, design D1 row "OTLP export redirects";
  2026-11-18).** The OTLP/HTTP exporters followed redirects (net/http): a
  307/308 replayed the POST, its body and the custom OTLP headers to the
  `Location` host (net/http drops its credential headers — `Authorization`,
  `Www-Authenticate`, `Cookie`, `Cookie2` — only on a redirect to a
  different domain that is not a subdomain; other headers, API keys included,
  were always forwarded), and a 301/302/303 turned it into a GET without a
  body. They now get the
  helper's `http.Client` (`WithHTTPClient`): `CheckRedirect` returns
  `http.ErrUseLastResponse`, so a `3xx` fails the export (not retried), and
  one ERROR per process, signal and status code goes to the helper's stderr
  logger — `otelhelper: the OTLP endpoint for traces answered HTTP 307 (a
  redirect); redirects are not followed, so these traces are not exported:
  configure the final endpoint URL` with `signal=traces status=307` — never
  the `Location` value. The client keeps the SDK default client's transport
  settings (proxy from the environment, dial, idle and TLS-handshake
  timeouts, HTTP/2), the helper's TLS configuration and the export timeout.
  gRPC never followed redirects; it writes no helper line yet (task A51).
  Parity case `export.http_redirect_refused_warned`: `xfail:A31` → `pass`.
  *A31 review round (2026-11-18):* the redirect-reporting `RoundTripper`
  forwards `CloseIdleConnections` to its transport, so a caller of
  `http.Client.CloseIdleConnections` still reaches the transport, and hands the exporter the `3xx` response
  with an empty body (at most 64 KiB read and discarded): redirectors often
  repeat the `Location` in the body, which the SDK copies into its export
  error.

- **Protocol span error attributes (requirement R12, design D16, tasks A38,
  A40, A44, A46; 2026-11-18; Python and Node.js follow in later tasks).**
  - `ext/otelsql`: `Open(driverName, dsn string, opts ...Option)` (variadic:
    calls compile unchanged, but `Open` is no longer assignable to a variable
    of the old function type) and `WithDBNamespace(name)`. Spans, the duration metric
    and the `db.sql.*` pool metrics carry `db.namespace` (legacy `db.name`
    with the legacy keys): the option, else the database parsed from the DSN
    (PostgreSQL URL and keyword forms, go-sql-driver/mysql, SQL Server; the
    standard library only), else `PGDATABASE` for `pgx`, `pgx/v5`,
    `postgres`, `postgresql` (not with a `service=` DSN), else none and one
    stderr line per driver name per process, naming the driver only
    (`otelhelper: db.namespace unknown for driver <name>; pass
    otelsql.WithDBNamespace`). A parsed name holding `@ : , = ( ) { }` or
    whitespace is treated as unknown (no `PGDATABASE` fallback then); URLs are
    parsed with `net/url` as pgx and go-mssqldb parse them, malformed keyword
    and ADO/ODBC strings and a MySQL DSN without `/dbname` are unknown, so no
    credential or host reaches the attribute. A MySQL `/orders` DSN, libpq's
    `%2F` socket host and an empty `?dbname=` (no name, as in pgx) are read
    as the drivers read them; multi-host IPv6 URLs, unencoded `?`/`#` in a
    password and names with whitespace get no name (documented).
    pgx's `database=` / `?database=` aliases are read. SQLite gets none and
    no line (an explicit `WithDBNamespace` still applies). A pgx
    `stdlib.RegisterConnConfig` key needs `WithDBNamespace`.
  - `ext/otelsql`: a failed span carries `db.response.status_code` =
    `error.type` = the PostgreSQL SQLSTATE (`SQLState()` method, `^[0-9A-Z]{5}$`
    with a digit) or the MySQL server error number (`MySQLError.Number` by
    reflection, 1–65535 outside 2000–2999), else `error.type=_OTHER`;
    `db.client.operation.duration` gets `db.response.status_code` (its
    `error.type` stays XSAM's Go type name, a documented gap).
    `driver.ErrSkip` no longer marks the span ERROR or the metric failed
    (`SpanOptions.DisableErrSkip`, `WithDisableSkipErrMeasurement`).
    **Dashboard/alert behavior change** for go-sql-driver/mysql with
    `interpolateParams=false`: the skipped attempt is still a near-zero
    `sql.conn.exec` / `sql.conn.query` span and one measurement before the
    prepare + `stmt.exec` retry, now counted as a success, so SQL error ratios
    drop and latency percentiles shift down. Use `interpolateParams=true` or
    filter those points. Letter-only application SQLSTATEs give `_OTHER`.
  - `NewHTTPHandler`: a 5xx or 600–999 response gets `error.type` = the status
    code on the recording server span (when absent) and on
    `http.server.request.duration` whether sampled or not; an application
    value (`RecordFailure` on the span, then the otelhttp Labeler) wins on the
    metric — a `RecordFailure` on the server span is remembered per request,
    so the metric gets the application's value on unsampled requests too,
    while a failing `WithSpan` child leaves the status code (with traces off
    the metric always gets the status code); a Labeler-only
    value reaches the metric but not the span. With
    `OTEL_HELPER_HTTP_OPT_IN_METRICS=true` the body-size histograms carry the
    same `error.type`. The status is tracked as otelhttp's `RespWriterWrapper` does
    (`httpsnoop.Wrap`; `Flusher`, `Hijacker`, `ReaderFrom` preserved).
    `github.com/felixge/httpsnoop` v1.1.0 is now a direct dependency (it was
    indirect through otelhttp).
  - `GRPCClientHandler` / `GRPCServerHandler`: a failed RPC's span gets
    `error.type` = the canonical code name (client: every non-OK code,
    `_OTHER` above 16; server: `UNKNOWN`, `DEADLINE_EXCEEDED`, `UNIMPLEMENTED`,
    `INTERNAL`, `UNAVAILABLE`, `DATA_LOSS`), written on `*stats.End` before
    otelgrpc ends the span, only when absent. The returned `stats.Handler` is
    now a helper wrapper around otelgrpc's. A filtered client health call
    made inside a gRPC handler writes nothing on the handler's server span.
    Above code 16 the span gets `_OTHER`, otelgrpc's metric `CODE(<n>)`.
  - Every write yields to an existing value (read through
    `sdktrace.ReadOnlySpan`; a non-SDK span is not written to). No message
    text reaches these attributes.
  - Demo backend passes `otelsql.WithDBNamespace(cfg.Database)` (its DSN is a
    `RegisterConnConfig` key).
  - Tests: `errortype_test.go` (HTTP status table, unsampled and health-path
    metrics, `RecordFailure`, Labeler, `Flusher`/`Hijacker`, bufconn gRPC with
    one bidi call), `ext/otelsql/d16_test.go` (DSN table, precedence,
    diagnostics line, error getter table, a fake driver for codes and
    `ErrSkip`, a real SQLite failure). The four D16 parity cases are not in
    `parity/cases.json` yet: every language's runner needs the new snapshot
    fields (`server_span_error_type`, `client_span_error_type`) and new driver
    inputs (a 5xx handler, FAILED_PRECONDITION and INTERNAL methods) first;
    they land with those runner changes at the end of the batch (design D16).

- **A30 owner rulings of 2026-11-06 (design D1 "HTTP opt-in metrics", "AWS
  RPC keys", "AWS service attribute values").** `Options.HTTPOptInMetrics` /
  `WithHTTPOptInMetrics(bool)` / `OTEL_HELPER_HTTP_OPT_IN_METRICS` (code >
  env > false; the contract boolean grammar): off, an SDK view
  (`httpOptInMetricsView`) drops the semconv opt-in HTTP metrics from every
  scope — otelhttp's body sizes in practice (otelhttp v0.72 has no
  active-requests instrument). `ext/otelaws` rewrites otelaws's span-start
  RPC keys by `OTEL_SEMCONV_STABILITY_OPT_IN` (`rpcAttributes`: legacy by
  default, `rpc` current, `rpc/dup` both with the current `rpc.method`), sets
  the kind of SQS/SNS send and publish (PRODUCER) and SQS receive (CONSUMER)
  at `Start`, and writes `messaging.operation.name` = the AWS operation on SQS
  and SNS spans (`publish_input` → `Publish`). The opt-in view is scoped to
  the contrib instrumentation scopes, so an application's own instrument of
  those names is kept. Tests: `a30_test.go`, `ext/otelaws` `TestRPCModes`,
  `TestSNSOperationName`, `TestMessagingSpanKinds`.

- **A30 instrumentation parity backlog (design D1 rows "Redis span names",
  "AWS service attribute values", "URL query redaction", "gRPC span names",
  amended or added 2026-11-05).** `ext/otelredis` renames redisotel's spans in
  `sanitizingTracer.Start` (`spanName`): the uppercased command, a pipeline's
  uppercased command names, `connect` for the dial span; `db.operation.name`
  is taken before the rename. `ext/otelaws` maps `messaging.system` `aws_sns`
  → `aws.sns`, drops otelaws's SQS queue-URL `server.address`, writes
  `server.address`/`server.port` of the finalized request on every call
  (`serverAddressMiddleware`: the URL's port, else 443/80 by scheme) and the
  legacy `db.system=dynamodb` on DynamoDB spans in the legacy-keys mode
  (`OTEL_SEMCONV_STABILITY_OPT_IN`, the `ext/otelsql` rule). The URL query
  redaction list gains `access_token`, `X-Goog-Credential` and
  `GoogleAccessId` (ten names; `RedactedQueryParams()` returns them). gRPC
  span names unchanged (already `pkg.Svc/Method`). Tests:
  `ext/otelredis` `TestSpanName`, `TestSpanNamesAndOperationName`;
  `ext/otelaws` `TestA30AttributeValues`, `TestMapAttributes`,
  `TestServerAttributes`; `urlredact_test.go`.

- **A29 fix round (2026-11-05; three reviews, no BLOCKING).** The masked
  forms now include each space-separated part of a configured header value of
  4+ characters (the token of `Bearer <token>`: an auth proxy echoing only the
  credential leaked it), the form-encoded form and the HTML-escaped JSON form
  JSON-escaped again; all forms are replaced in one pass, longest first. The
  handler receives a sanitized chain: every `errors.Unwrap` level has its own
  sanitized text, `errors.Is` checks the original, `status.FromError` gives the
  code and the sanitized text without details, and `errors.As` into the SDK's
  own error types no longer finds them. An `(empty)` body is 0 bytes; every
  flattened `body: ` is cut; `releaseOnFailure` logs a sanitized error. An
  invalid `OTEL_EXPORTER_PROMETHEUS_HOST` now warns `invalid host, not applied:
  the listener binds every interface, wider than a restriction`, and echoed
  invalid host/port values lose URL userinfo and query. `::ffff:a.b.c.d` binds
  as IPv4. Tests: `go/a29_test.go` (`TestA29SanitizedChainHidesBodiesAndValues`,
  `TestA29MaskFormsAndParts`, `TestA29FailedSetupLeavesTheHandler`,
  `TestA29SkippedEndpointPathNotWarned`, …). The "SDK errors" section of the Go
  HOW-TO moved to §17 Troubleshooting.
- **Upgrade note — A29 Prometheus variables (Go, Python and Node.js).** Grep
  your manifests for `OTEL_EXPORTER_PROMETHEUS_` before upgrading: these
  variables were ignored until now and are honored from this release.
  `OTEL_EXPORTER_PROMETHEUS_HOST=localhost` (a common copy from upstream
  examples) now binds `127.0.0.1` only and **breaks pod-to-pod scraping**; a
  stray `OTEL_EXPORTER_PROMETHEUS_PORT` (for example set for a .NET sibling)
  moves the listener away from the port your scrape config uses; and
  `OTEL_EXPORTER_PROMETHEUS_PORT=0` now disables the listener even when
  `OTEL_HELPER_METRICS_PORT` is set.
- **A29 SDK error text, gRPC endpoint paths, Prometheus variables (design D1
  rows of 2026-11-05 "SDK error text: response bodies and header values",
  "Path on a gRPC endpoint", "Prometheus exporter variables"; not yet
  independently reviewed).** `Setup` installs an OTel error handler
  (`errorhandler.go`) that replaces an OTLP/HTTP response body in SDK errors
  by `body: <response body omitted: N bytes>` and masks the values of
  `OTEL_EXPORTER_OTLP[_<SIGNAL>]_HEADERS` (4 characters or more; raw,
  decoded, JSON-escaped once and twice, `strconv.Quote` form) as
  `<redacted>`; the original error stays reachable with `errors.Unwrap`. An
  application handler set before `Setup` is wrapped and receives the
  sanitized error; without one the helper writes `otelhelper: OpenTelemetry
  SDK error` on its stderr logger (the `OTEL_RESOURCE_ATTRIBUTES` echo filter's
  `log.Print` fallback now writes there too); a handler set after `Setup`
  replaces it and gets raw errors (HOW-TO §17, "SDK errors"). `Shutdown` restores the
  handler it found and returns a sanitized error. A path on a gRPC endpoint
  (env generic, per-signal or code) is ignored with the warning `endpoint
  path is ignored by the gRPC exporter` (variable only). New
  `EnvPrometheusPort` / `EnvPrometheusHost`: `OTEL_EXPORTER_PROMETHEUS_PORT`
  beats `OTEL_HELPER_METRICS_PORT` (code still wins, `0` = no listener,
  invalid → warned, next level); `OTEL_EXPORTER_PROMETHEUS_HOST` is the
  listener's bind address (IP literal or `localhost`; an IPv4 literal binds
  `tcp4`; unset or invalid = every interface). Tests: `go/a29_test.go`.
- **BREAKING (narrow) — A28 URL query redaction (design D1 row "URL query
  redaction" of 2026-11-03; migration item 28).** `NewHTTPTransport` passes
  otelhttp a tracer provider wrapper (`urlredact.go`, resolving the global
  provider at each span start) whose spans write the values of
  `RedactedQueryParams` as `REDACTED` in `url.full`, names matched exactly,
  every other byte kept. Tests: `TestRedactQuery`,
  `TestNewHTTPTransportRedactsPresignedURL`. *Fix round (2026-11-03):* the
  provider is the request span's `TracerProvider()` when there is one (as
  otelhttp); `RedactedQueryParams()` returns a copy; a listed name without
  `=` is kept.
- **A27 fix round (2026-11-03).** `ext/otelaws`: `error.type` falls back to
  the modeled error's type name when `ErrorCode()` is not PascalCase
  (`QueueDoesNotExist`); the call context keeps the SDK span and the code
  travels in a private context value; `aws.s3.key`, `aws.s3.copy_source`
  and `aws.s3.delete` are dropped; `Instrument` is documented as once per
  config. Tests: `TestContextKeepsSDKSpan`, `TestErrorCode`, HeadObject 404
  and SQS cases in `TestErrorStatusDropsDescription`; HEAD 403/503
  (`Forbidden`, `ServiceUnavailable`) cases.
- **BREAKING (narrow) — A27 AWS error status (design D1 rows "AWS error
  status", "AWS payload attributes", "AWS RPC keys" of 2026-11-03; migration
  item 27).** `ext/otelaws` passes contrib otelaws v0.72 a tracer wrapper
  (`WithTracerProvider`): a failed call's span keeps Error with an empty
  description (otelaws wrote `err.Error()`, `aws.go:76-79`) and `error.type`
  is the AWS error code from `smithy.APIError.ErrorCode()` (an inner
  Initialize middleware) when it matches `^[A-Z][A-Za-z0-9]{1,63}$`, else
  `_OTHER` (was the Go error type). The same rule in Python and Node.js. Go
  records no DynamoDB item collection metrics and no SNS phone number (no
  change). `service/s3`, `service/dynamodb` and `smithy-go` became direct
  requirements of the `ext/otelaws` module (test and middleware). Tests:
  `TestErrorStatusDropsDescription` (httptest fake: NoSuchKey, AccessDenied,
  a ValidationException quoting the item), `TestErrorType`,
  `TestSanitizingSpanPassesOtherStatusesAndAttributes`. The RPC keys stay as
  otelaws writes them (`rpc.system.name`, `rpc.method=<Service>/<Operation>`;
  Python and Node.js write the legacy keys: a recorded parity gap).

- **BREAKING (narrow) — A26 Redis DB error status (design D1 row "DB error
  status", amended 2026-11-03; migration item 26).** `ext/otelredis` wraps
  each redisotel span so an Error status keeps its code and drops the
  description (redisotel v9.23 `recordError` sets `err.Error()`). The
  exception event keeps the text (the accepted A25 residual). New test
  `TestErrorStatusDropsDescription` (miniredis; a real Redis with
  `OTELREDIS_TEST_ADDR`/`OTELREDIS_TEST_PASSWORD`). Span names stay
  redisotel's lower-case ones (`set`); Node.js and Python use the uppercased
  command, recorded as a parity gap with a Go rename on the backlog.

- **A26 fix round (2026-11-03).** `ext/otelredis`: a failed span carries the
  reply's code (`WRONGTYPE`, `ERR`, `NOAUTH`, ...) as
  `db.response.status_code` and `error.type` (`_OTHER` without one, e.g. a
  dial error); command spans carry `db.operation.name` as provided (`set`);
  `OTEL_SEMCONV_STABILITY_OPT_IN=database` (without `/dup`) drops the legacy
  `db.system` from spans, read at each `Instrument` call (the pool metrics
  keep it: redisotel adds it to their attributes). Tests for pipelines,
  dials to a closed port, `EVAL` and the opt-in; compose `go-tests` and CI
  `go-test` run them against a real Redis (`OTELREDIS_TEST_ADDR`). On Redis
  before 8 every connection records a harmless `client` ERROR span (go-redis
  sends `CLIENT MAINT_NOTIFICATIONS`).
  *Corrected 2026-11-03 (B12 fix round):* not every connection and not
  harmless — the **first connection of each client** (Redis < 8; go-redis's
  `auto` mode then disables the feature for that client) records the ERROR
  `client` span in the trace of the request that opened it; turn it off with
  `MaintNotificationsConfig: &maintnotifications.Config{Mode:
  maintnotifications.ModeDisabled}` (`go/HOW-TO.md` §12; see Changed).

- **A26 final round (2026-11-03).** `db.response.status_code`/`error.type`
  take only known Redis reply codes (an allowlist shared with Python and
  Node.js, checked against the Redis 7.4 source); anything else, such as a
  Lua `error_reply` whose first word is data, is `_OTHER`. The span context
  keeps the SDK span (the wrapper is only the handle redisotel uses), and an
  empty `db.operation.name` is skipped.

- **BREAKING (narrow) — A25 database semconv opt-in parsing (design D1 row
  of 2026-11-03, "Database semconv opt-in").** `ext/otelsql` reads
  `OTEL_SEMCONV_STABILITY_OPT_IN` tokens with the contract trim set and ASCII
  folding, as Python and Node.js. A token with a non-breaking space
  (`database\u00a0`) is no longer trimmed into `database`, so the legacy
  `db.system` stays. Failed DB spans already had an empty status description
  (A25 ruling, no change).

- **BREAKING (narrow) — A23 stdout fallback rulings from the Node B8 work
  (design D1 rows of 2026-11-02: "Stdout fallback time zone", "Stdout
  fallback fields", "OTel log scope name"; migration item 24).** The slog
  stdout JSON fallback (`NewLogger`, `NewSlogHandler` with no logs exporter)
  no longer writes a duplicate key: a top-level attribute named `time`,
  `level` or `msg` is dropped, a top-level `logger` becomes the line's
  `logger` field (once, before the record's own attributes, the last one winning — record over
  `With`; an error under `logger` never becomes the field), and an error
  under any of these keys is renamed to `exception` like any other error,
  or dropped when an `exception` key already exists (an `exception` key
  inside an inline `slog.Group("", …)` counts, and reserved-key errors inside
  inline groups follow the same rule). Record and `With` attributes are covered, members of
  an inline `slog.Group("", …)` too (a `LogValuer` is resolved first);
  inside a `WithGroup` they nest and are kept; the OTel bridge path is
  unchanged. The reserved scan shares the one pass the `exception` rename
  makes and allocates only when something changes
  (`BenchmarkStdoutReserved`: 288 B / 4 allocs → 32 B / 2 allocs per record,
  ~2.2 µs → ~1.6 µs; plain and error records unchanged at 32 B / 2 allocs).
  Recorded, no change: `exception` holds the `Error()` text, non-JSON values
  are written as `!ERROR:json: …` text by slog, and the OTel scope is
  `otel-helper`. Tests: `TestStdoutReservedKeysDropped`, benchmarks in
  `go/bench_stdout_test.go`; parity case `logging.stdout_time_utc_under_tz`
  (324 cases) passes in Go unchanged (Go already writes UTC).

- **BREAKING (narrow) — A21 rulings from the Node B7 work (design D1 rows of
  2026-11-02: "Disabled-metric patterns", "Metrics port grammar", "Metrics
  listener").** `globMatch` replaces `path.Match` in the disabled-metrics
  View (`*` crosses `/`, `?` one rune, `[` literal, case-sensitive); code
  patterns are trimmed and blank ones skipped. `parseMetricsPort`:
  `^\+?[0-9]+$` in [0, 65535], leading zeros of any length accepted, a long
  digit string never converted; `-0` is invalid. The listener's mux pattern
  is `GET /metrics` (HEAD included; other methods 405). Tests:
  `go/a21_test.go`; the parity driver records `prometheus_metrics_port`,
  adds the Gauge `parity.utilization` and UpDownCounter `parity.inflight`
  (unit `1`) to `metrics_scrape` and runs the new kind `metrics_listener`.
  **Fix round (2026-11-02):** the listener registers `/metrics` with a
  `getOrHead` wrapper (405, `Allow: GET, HEAD`) instead of the `GET /metrics`
  pattern; `TestA21ListenerMethodsAndPaths` clears inherited `OTEL_*`
  variables and asserts `Allow`; `parity_match_test.go` is gofmt-clean.

- **BREAKING (narrow) — A20 rulings from the Node B5 review (design D1 rows of
  2026-10-30: "Propagator diagnostics", "Deprecated sample ratio", "ASCII case
  folding").** Environment enum values (sampler, exporter and propagator
  names, OTLP protocol, compression, booleans, known environments) fold ASCII
  only: `asciiLower`/`asciiUpper` replace `strings.ToLower`, `ToUpper` and
  `EqualFold`, so a non-ASCII spelling such as `PARENTBASED_TRACEİDRATIO`
  (U+0130) or `falſe` (U+017F) is now unknown and warned instead of accepted
  silently; health-path matching folds ASCII only too (`/KUBE` no longer matches `/kube`). Diagnostics only: `OTEL_PROPAGATORS` warnings name the effective
  list as `using` (`foo,baggage` → `using=baggage`) and `none` with an
  unsupported token also warns; an invalid `OTEL_HELPER_SAMPLE_RATIO` warns
  with `using=parentbased_always_on` (was `1.0`; same sampler).

- **BREAKING — A19 rulings from the Node B4c work (design D1 rows of
  2026-10-29: "Deprecated `OTEL_HELPER_DISABLED_SIGNALS`", "Exporter alias
  `logging`", "Metric export interval", "`OTEL_CONFIG_FILE`"; migration item
  21).** An `OTEL_HELPER_DISABLED_SIGNALS` entry is skipped when that
  signal's `OTEL_<SIGNAL>_EXPORTER` is set (non-blank). `normalizeExporters`
  rejects `logging` in code (`WithMetricExporters`) as an unknown exporter.
  `OTEL_METRIC_EXPORT_INTERVAL` is parsed by `parseExportInterval`
  (`^\+?[0-9]+$`, > 0, clamped at 2 147 483 647 with a warning, any number of
  digits); `WithExportInterval` is bounded to [1, 2 147 483 647].
  `OTEL_CONFIG_FILE` warns once per process naming the variable only. Seven
  new cases (288 at the time) pass in Go, Python and Node:
  `config.disabled_signals_standard_var_wins`,
  `config.disabled_signals_unknown_warns`,
  `config.code_exporter_logging_fails`,
  `metrics.interval_env_underscore_invalid`,
  `metrics.interval_env_above_max_clamped`,
  `config.code_interval_above_max_fails`, `config.config_file_warns`.
  **Fix round (observability + dev refutation, code-review; BREAKING):** the
  standard variable counts as set only with a valid entry, and
  `WithMetricExporters` beats `OTEL_HELPER_DISABLED_SIGNALS` for metrics;
  `WithDisabledSignals` entries are trimmed, lowercased and de-duplicated
  (`IsSignalEnabled` and `validate` disagreed); a repeated unknown entry
  warns once (`seen` set); `OTEL_EXPERIMENTAL_CONFIG_FILE` is warned like
  `OTEL_CONFIG_FILE` (`warnUnsupported`); `warnEnv` truncates echoed values to
  64 code points; `OTEL_SDK_DISABLED=true` logs the INFO line Python logs; the
  parity adapter reports the effective `metric_exporters` and maps
  `disabled_signals`. Seven more cases (295 in total; the last is Node
  `skip:B5-propagators`): `metrics.interval_env_long_digits_clamped`,
  `config.disabled_signals_unknown_only_standard_var_unset`,
  `config.disabled_signals_code_metric_exporters`,
  `config.experimental_config_file_warns`, `config.code_disabled_signals_trimmed`,
  `config.code_metric_exporters_none_duplicated`,
  `propagation.sdk_disabled_propagators_kept`.
- **BREAKING — A18 rulings from the Node B4b review (design D1 rows of
  2026-10-29: "TLS files", "Export deadline", "Code export timeout bound",
  "Header bytes", "Value-length limits"; migration item 20).**
  `resolveTimeout` returns the 10 s default instead of 0, so the exporter,
  `BatchSpanProcessor`, log `BatchProcessor` and `PeriodicReader` always get
  the resolved deadline; `OTEL_BSP_EXPORT_TIMEOUT`, `OTEL_BLRP_EXPORT_TIMEOUT`
  and `OTEL_METRIC_EXPORT_TIMEOUT` warn once ("not honored").
  `WithExportTimeout` outside [1, 86 400 000] ms fails `Setup`. For a TLS
  endpoint with any TLS file variable set, the helper reads the CA and the
  client pair (per-signal, then generic; unreadable or non-PEM files warned by
  variable and errno, never the path), validates the pair with
  `tls.X509KeyPair` and passes a `tls.Config` (`WithTLSCredentials` /
  `WithTLSClientConfig`); an incomplete or rejected pair warns and the signal
  uses server authentication with the resolved CA. The SDK still reads the
  files at `New()` and prints their paths in its own errors (documented
  limitation, D1 row "SDK's own log output"). Header values must be printable
  ASCII (`%C3%A9` is skipped by position; grpc-go used to fail the whole
  export). `OTEL_*_VALUE_LENGTH_LIMIT=0` warns and the next level applies
  (`WithRawSpanLimits`, log `WithAttributeValueLengthLimit`); the Go log SDK
  still reads only `OTEL_LOGRECORD_ATTRIBUTE_VALUE_LENGTH_LIMIT`. An export
  batch size above the queue size warns naming both variables and the queue
  size is passed (`WithMaxExportBatchSize` / `WithExportMaxBatchSize`).
- **BREAKING — endpoint rulings from the Node B4a review (design D1 rows of
  2026-10-29, task A17; migration item 19).** Endpoints are split by RFC 3986 (the helper's own
  parser, not `url.Parse`): a port outside 1–65535 — port `0` included — is
  invalid; leading-zero ports compare numerically (`:04318` now selects
  http/protobuf by the 4318 inference); a backslash anywhere, an empty
  authority (`http:///x`) or a schemeless value starting with `/` (`//h:4317`)
  is invalid. Every invalid value is shown as `<unparseable URL>` in warnings
  and `Setup` errors, never as a host-less rendering such as `http://:4317`.
  Non-ASCII hosts are converted to punycode (UTS #46 as WHATWG URL runs it,
  `golang.org/x/net/idna` — already in the module graph, now a direct
  requirement); a host failing IDNA is invalid. An empty fragment (`#`) is
  removed with the userinfo/query warning. An `@` in the path or query warns
  "endpoint path contains '@' — misplaced credentials?" naming the variable
  only, and diagnostics no longer print a path or query holding an `@` (they
  did: R8, `redaction.credentials_in_path_never_echoed`). **Known Go
  limitation:** the OTLP/HTTP exporters decode the endpoint path
  (`WithEndpointURL` keeps `url.URL.Path`), so `/a%2Fb` is sent as `/a/b`;
  the helper now warns once per variable ("endpoint path has percent-escapes
  the Go OTLP/HTTP exporter sends decoded", variable name only) and
  `export.http_path_escape_verbatim` is `skip:no-upstream-go-http-raw-path`.
  Refutation round (same task): hosts are lowercased; an ASCII host must be
  an RFC 3986 reg-name or an IP literal, and a host ending in a number must be
  a canonical dotted quad (`127.1`, `0x7f.0.0.1`, `2130706433`, `1.2.3.256`
  are invalid); an invalid `%` escape in an http/protobuf path is invalid in
  every language (the exporter would fall back to its default endpoint); an
  opaque value renders as `unix:` only; `%40` in a path counts as `@`. Final review round: with an `@` (or `%40`) in the path or query every
  diagnostic shows only `<scheme>://` (`<schemeless endpoint>` for a schemeless
  value) — `http://user:1234/x@host` used to show `http://user:1234`; a
  non-ASCII host with an empty label or over 253 characters after punycode is
  invalid; a dotted quad with one trailing `.` (`10.0.0.1.`) is accepted; an
  http/protobuf value with an invalid path escape renders as
  `<unparseable URL>`.
- **Fix — identity and `OTEL_RESOURCE_ATTRIBUTES` rulings (design D1 rows of
  2026-10-29, task A16).** `WithServiceName` / `WithEnvironment` now beat the
  same key in `WithResourceAttributes` in the emitted resource, not only in
  the resolved value. A blank identity value (empty or contract-trim-set only)
  in `OTEL_RESOURCE_ATTRIBUTES` or `WithResourceAttributes` counts as not
  provided — no more `service.name=""` with a `using=""` warning; a blank
  code environment falls back; a blank instance id gets a generated UUID. A
  code-only `WithResourceAttributes({"service.name": …})` resolves to that
  value without the "no service name" warning. The helper now parses
  `OTEL_RESOURCE_ATTRIBUTES` itself (no `resource.Default()`): blank items
  ignored, split at the first `=`, percent-decode then trim with the contract
  set; an item without `=`, with an empty or non-UTF-8 key is skipped, and an
  invalid escape or non-UTF-8 decode keeps the value literal (one U+FFFD per
  invalid raw byte), each with one warning naming the item **positions** only
  (R8). The SDK providers still re-parse the variable (`WithResource` merges
  `resource.Environment()`); while `Setup` builds them a scoped
  `otel.ErrorHandler` filter drops exactly the SDK's echo of malformed items
  (`resource.ErrPartialResource`, bare `url.EscapeError`) and forwards every
  other error to the previous handler, which is restored afterwards. Still a
  known gap (G7): a blank env `deployment.environment.name=` comes back as
  `""`, and a key with surrounding Unicode whitespace appears twice — parity
  cases `identity.blank_env_environment_absent` and
  `resource_attributes.unicode_space_key_verbatim` are
  `skip:no-upstream-go-resource-env-merge`. `telemetry.sdk.*` always come
  from the SDK (a code value warns once, naming the key); the schema URL
  stays semconv 1.43.0, now the contract literal shared by Go, Python and
  Node.js. An empty key in `WithResourceAttributes` fails `Setup`. The
  identity and parse warnings are written once per process. The helper's
  instance id is used even with `OTEL_GO_X_RESOURCE=true`.
- **Fix — `NewSlogHandler` level-filters records exported through the OTel
  bridge (R4, design D6 A13 ruling).** Only the stdout fallback was filtered,
  so with an OTLP logs exporter in PRD the handler exported DEBUG/INFO. Both
  paths now use the level of the environment the last `Setup` resolved
  (LOCAL=Debug, DEV/HML/unset=Info, PRD=Warn; Info before the first `Setup`),
  read per record, so a handler created before `Setup` follows it; `Setup`
  publishes the level before the new bridge. `NewLogger(env, debug)` is
  unchanged and is the workaround for a different level (Go migration item 12).
- **Fix — code options equal to the helper default no longer lose to the
  environment (design D1 edge-case rulings, A13).** `WithSampleRatio(1.0)` now
  beats `OTEL_TRACES_SAMPLER` and `OTEL_HELPER_SAMPLE_RATIO`
  (`ParentBased(TraceIDRatioBased(1))`); `WithPrometheusMetricsPort(9464)` and
  `WithoutMetricsListener()` beat `OTEL_HELPER_METRICS_PORT`;
  a non-nil empty `WithDisabledMetrics([]string{})` /
  `WithDisabledSignals([]string{})` beats `OTEL_HELPER_DISABLED_METRICS` /
  `OTEL_HELPER_DISABLED_SIGNALS`; `nil` means "not set" and the env applies
  (same as Python's `None`).
- The opt-in `ext/` module documentation is now part of the package comment
  (`go doc` shows it); it was an unattached comment in `instrumentation.go`.

Config contract, task A3 (`specs/config-contract-v0.3/`, ADR-001, ADR-003).
Behavior changes, with migration notes:

- **BREAKING — OTLP env resolution follows the spec (ADR-001, second
  correction).** Endpoint, compression, timeout, headers and the plaintext TLS
  override are helper-resolved and passed explicitly for every configured
  signal (the SDK never re-reads a raw env endpoint the helper judged
  differently); certificates and protocol defaults stay with the SDK. Now
  honored: `OTEL_EXPORTER_OTLP_<SIGNAL>_*` (endpoint verbatim,
  protocol, insecure, headers, timeout, compression), path prefixes
  (`…/otlp` → `/otlp/v1/<signal>`), `OTEL_EXPORTER_OTLP[_<SIGNAL>]_CERTIFICATE`
  / `_CLIENT_CERTIFICATE` / `_CLIENT_KEY` (G8: the helper used to pass an
  empty `tls.Config`, so a custom CA failed with `x509: certificate signed by
  unknown authority`). *Migration:* `https://host` without a port under
  http/protobuf now goes to **443** (was 4317); remove `/v1/<signal>` you may
  have added to work around the dropped prefix.
- **OTLP is configured per signal**: only `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`
  set → traces exported, metrics fall back to Prometheus, logs to stdout
  (before: nothing exported, no error).
- **Shims** (design D1.b–d): schemeless `host:port` → `https://` (`http://`
  only with `OTEL_EXPORTER_OTLP_INSECURE=true`), default port 4317/4318,
  deprecation warning for http/protobuf (before: the SDK failed to parse it
  and silently dialed `localhost:4317`); a gRPC URL without a port gets
  `:4317` plus a warning ("set an explicit port"); `INSECURE` contradicting
  the scheme → the scheme wins for that signal, warned (before: `INSECURE`
  overrode the scheme); `gzip` is the default for every signal unless env or
  code sets compression (HTTP metrics/logs were uncompressed); a TLS file
  (`OTEL_EXPORTER_OTLP[_<SIGNAL>]_CERTIFICATE`, `_CLIENT_*`) with a plaintext
  `http://` (or schemeless + `INSECURE=true`) endpoint is warned and ignored
  for that signal, both protocols — gRPC used to dial TLS and lose the signal,
  http/protobuf failed `Setup`.
- **Helper-resolved env (design D1 edge-case rulings):** every per-signal
  value falls back per-signal → generic → default with a warning. Compression
  is case-insensitive `gzip`/`none` (`deflate`, `zstd`, … warn); `*_TIMEOUT`
  is decimal milliseconds (garbage/`0`/negative/hex warn; clamped to
  [1 ms, 24 h]; was an SDK error or a ~30 s deadline); `*_HEADERS` keys must
  match `[A-Za-z0-9._-]+`, are compared case-insensitively (last wins) and not
  decoded, values are percent-decoded (an invalid escape or non-UTF-8 result
  keeps the whole value literal and warns; a decoded control character skips
  the item), malformed items are skipped and warned by position only, and the
  result goes to every signal (the log SDK dropped all headers on one bad
  item); an unparseable or empty-host per-signal endpoint falls back to the
  generic one; an unsupported scheme (`unix://`, `unix:/path`) warns and the
  signal is not exported; endpoint whitespace (e.g. a trailing newline, which
  lost all logs) is trimmed; userinfo/query in any endpoint are stripped with a
  redacted warning.
- **Effective export deadline:** the resolved timeout is also given to the
  batch span/log processors and the periodic metric reader (their own 30 s
  timeouts used to cap it). `WithCompression("none")` now wins over an env
  `gzip` on gRPC traces/metrics too (identity compressor).
- **Code values fail fast:** `WithSampleRatio` ∉ [0,1]/NaN,
  `WithPrometheusMetricsPort` ∉ [0,65535], unknown `WithDisabledSignals`
  names. New constants `CompressionGzip` / `CompressionNone`.
  *Migration:* `OTEL_EXPORTER_OTLP_INSECURE=true` with `https://` no longer
  gives plaintext — use `http://`.
- **Code endpoints** accept URLs: `WithEndpoint("http://c:4318/otlp")` appends
  `/v1/<signal>` for http/protobuf (before: `too many colons`). New
  `WithTracesEndpoint` / `WithMetricsEndpoint` / `WithLogsEndpoint` (verbatim)
  and `WithCompression("gzip"|"none")`. `WithInsecure` now applies to
  schemeless endpoints; contradicting a code URL's scheme fails `Setup`.
- **G10**: no default timeout is passed any more (`ExportTimeoutMs` default
  0 = unset), so `OTEL_EXPORTER_OTLP[_<SIGNAL>]_TIMEOUT` (ms) works;
  `WithExportTimeout` now applies to all three signals (was traces only).
- **BREAKING — identity (ADR-003).** `service.name`: code >
  `OTEL_SERVICE_NAME` > `OTEL_RESOURCE_ATTRIBUTES` > `SERVICE_NAME` > SDK
  `unknown_service:<exe>` + warning (was: `SERVICE_NAME` first, default
  `my-service`). `deployment.environment.name`: code >
  `OTEL_RESOURCE_ATTRIBUTES` > `ENVIRONMENT` > **absent** + one warning (was
  `LOCAL`); unknown values emitted verbatim (were coerced to `LOCAL`); a helper
  value never overwrites an `OTEL_RESOURCE_ATTRIBUTES` key. Unset/unknown
  environment → `DefaultLogLevel` INFO. A per-process UUID
  `service.instance.id` is added unless code or `OTEL_RESOURCE_ATTRIBUTES`
  set one. *Migration:* set `OTEL_SERVICE_NAME` and
  `OTEL_RESOURCE_ATTRIBUTES=deployment.environment.name=…`; local development
  without an environment no longer logs at DEBUG; the Collector needs a
  tail-sampling branch for spans without the attribute (design D11).
- **R8 — env never fails Setup.** Unknown/unparseable env values warn and use
  the default (`OTEL_METRICS_EXPORTER=statsd`, `OTEL_EXPORTER_OTLP_PROTOCOL`,
  `OTEL_METRIC_EXPORT_INTERVAL=0|abc`, `OTEL_SDK_DISABLED`, booleans, ratio,
  port); env `OTEL_METRICS_EXPORTER=otlp` without an endpoint warns and falls
  back (was a Setup error). The same invalid values in code fail Setup with an
  error naming the option. `http/json` from env is warned and ignored.
- **New env support:** `OTEL_{TRACES,METRICS,LOGS}_EXPORTER` = `otlp`,
  `console` (compact JSON, not parity-checked; official stdout exporters,
  regular dependencies imported only by `go/console.go`:
  `go.opentelemetry.io/otel/exporters/stdout/{stdouttrace,stdoutmetric}` v1.47.0
  and `stdoutlog` v0.23.0), `none`; `logging` = deprecated `console` (warned);
  `none,x` = none (warned). `OTEL_SDK_DISABLED=true` installs no-op
  providers. `OTEL_PROPAGATORS` (`tracecontext`, `baggage`, `none`; `b3`,
  `jaeger`, `xray`, `ottrace` are warned and skipped; with nothing supported
  left, the default `tracecontext,baggage` stays active).
- **G7**: the helper no longer calls `os.Setenv` (it forced
  `OTEL_METRICS_EXEMPLAR_FILTER=trace_based`, the SDK default anyway).
- **Diagnostics**: helper warnings (including a failed Go runtime-metrics
  start) go to a package stderr `slog` logger (never
  `slog.Default()`); helper diagnostics never print header values,
  client-key paths, or URL userinfo/query. Enforced by
  `go/diag_channel_test.go`. *Limitation:* the OTel Go SDK's own global logger
  may still echo raw env values (e.g. a malformed `OTEL_EXPORTER_OTLP_HEADERS`
  item, an unparseable endpoint) when it parses env itself; the helper cannot
  mask env (G7). See `go/HOW-TO.md` §15.

- **Lifecycle (G1, G2, design D13).** `Setup` builds every signal before
  installing anything: on error it releases what was already built in reverse
  order (span/log batch processors and their exporters, metric readers, the
  `/metrics` listener — its port is free at once; no goroutine is left), leaves
  the global providers and propagator as they were, and can be retried.
  `Shutdown` flushes logs, metrics (listener, then provider) and traces
  **concurrently** under the caller's context, errors joined; it is
  idempotent (later or concurrent calls return the first result) and resets
  the helper, so a following `Setup` builds a fresh pipeline; a `Setup` called
  while a `Shutdown` is in flight waits for it. *Caveat:* tracers, meters and
  instrumented handlers obtained **before** that new `Setup` stay bound to the
  shut-down providers (the global delegates forward once) — obtain them after.
- **BREAKING — `MetricsHandler()` status.** 503 before `Setup`, after a failed
  `Setup` and after `Shutdown`; **200 with an empty body** when Prometheus is
  deliberately off (`OTEL_SDK_DISABLED=true`, or `OTEL_METRICS_EXPORTER`
  without `prometheus`) — previously 503, which marks the target `up=0`.
- **Examples** handle `SIGTERM` (`signal.NotifyContext`) and call `Shutdown`
  with a fresh deadline: before, `docker stop` killed them unflushed, and the
  deferred call used the already-cancelled context. They now drain HTTP
  (bounded `srv.Shutdown`) and go-process workers before the flush, return
  errors instead of `log.Fatal` (which skipped it), and go-process logs via
  `NewLogger`. The helper installs no signal handlers (see `go/HOW-TO.md` §8).
  A `Setup` waiting on an in-flight `Shutdown` returns `ctx.Err()` when its
  own context ends first.
- **Sampler (A4, design D3).** The helper parses `OTEL_TRACES_SAMPLER` /
  `_ARG` itself (ADR-001 owned inputs) in one `buildSampler`: the six spec
  names, case-insensitive and trimmed. An unknown name warns naming the
  variable, and `jaeger_remote` / `parentbased_jaeger_remote` / `xray` warn
  "unsupported by this helper"; both use `parentbased_always_on`. `_ARG` and
  the deprecated `OTEL_HELPER_SAMPLE_RATIO` share the timeout grammar
  (`^[0-9]+(\.[0-9]+)?$`: no hex, sign, exponent or `_`): invalid or out of
  [0, 1] warns and uses 1.0 (the alias used to clamp silently and accept
  hex). A code ratio below 1 or the alias (only while `OTEL_TRACES_SAMPLER` is
  unset; blank counts as unset) → `ParentBased(TraceIDRatioBased(x))`.
  *Limitation:* the SDK still parses the same env when the provider is built,
  so an unknown name or invalid `_ARG` is reported once more via `otel.Handle`
  (`unsupported sampler: …` / invalid argument); the helper cannot mask env (G7).
- **Health-check exclusion in the sampler (A7-go, R7, design D5).** `Setup`
  wraps `buildSampler` so a SERVER span with no local parent (none, or a
  remote `traceparent` — a sampled probe is still dropped) is not recorded
  when its `url.path` (`http.target` fallback) is a health path, or its name /
  `rpc.method` is in the `grpc.health.v1.Health/` service (Check, Watch, List); the parent's
  tracestate is kept, and spans the handler starts follow the DROP through
  ParentBased (the default; `always_on` / `traceidratio` ignore the parent, so
  they sample those children as they would under any unsampled parent).
  Defaults: `/health /healthz /ready /readyz /live /livez /ping /metrics`,
  exact, case-insensitive, trailing slash and query ignored (`/users/ping`,
  `/healthcare`, `/health/live` stay traced). New `WithHealthPaths(paths...)`
  / `Options.HealthPaths` replaces the list (`WithHealthPaths()` = none); a
  path that is not ASCII, does not start with `/` or carries `?`, `#` or `,`
  fails `Setup`. **BREAKING:**
  `NewHTTPHandler` no longer installs an otelhttp `WithFilter`, so health
  requests now appear in `http.server.request.duration` (see the table
  above). Client side (design D6 "A5 validation rulings"): `NewHTTPTransport`
  now uses the same list and matching (was exact `/ping /health /healthz
  /ready`; `WithHealthPaths` applies too) and `GRPCClientHandler` /
  `GRPCDialOption` filter the whole `grpc.health.v1.Health/` service (Check,
  Watch, List; the server sampler matches the same way) — health client calls get
  **no client span and no client metric** (upstream filter behavior;
  **BREAKING** for `rpc.client.call.duration`, which counted them). The
  `go-api` example now wraps `/health` so probes stay in the RED metrics.
- **Per-record log handler (A5, G3, design D6).** `NewLogger` and
  `NewSlogHandler` share one handler that decides **per record** (atomic):
  while `Setup` has a logs exporter installed (OTLP and/or
  `OTEL_LOGS_EXPORTER=console`; `otlp,console` feeds both) records go through
  the OTel bridge, bound to that pipeline's `LoggerProvider`; otherwise —
  before `Setup`, with no endpoint, `OTEL_LOGS_EXPORTER=none`, or after
  `Shutdown` — they are written to stdout as JSON (`time`/`level`/`msg`, the
  0.2.0 fallback shape). Fixed: `NewSlogHandler` with no endpoint dropped every
  record (`Enabled(Info)=false`); loggers created before `Setup` stayed on
  stdout forever; loggers kept across `Shutdown` wrote to the closed provider
  (records lost) and, after a new `Setup`, kept writing to the old one.
  Stdout shape (shared with Python): one JSON line with `time` (RFC 3339,
  milliseconds, UTC `Z`; slog's default was local time), `level`
  (`DEBUG/INFO/WARN/ERROR`), `msg`, the attributes, and `exception` (the
  text of the first error-valued attribute passed with the record, which is
  renamed — not when an `exception` key already exists; rendered like slog:
  typed-nil → `<nil>`, panicking `Error()` → `!PANIC: …`). Both handlers apply the environment level on stdout (`NewSlogHandler`
  the one the last `Setup` resolved, Info before it); on the bridge
  both enforce their level in `Handle` too (for `NewSlogHandler` since the A13
  fix below; before it the `LoggerProvider` decided). Trace↔log correlation needs the `*Context` slog
  calls (`InfoContext`…).
- **Deprecations (A9, design D8).** Setting `SERVICE_NAME`, `ENVIRONMENT`,
  `OTEL_HELPER_SAMPLE_RATIO` or `OTEL_HELPER_DISABLED_SIGNALS` logs one warning
  per process on the helper's diagnostics logger, naming the variable and its
  replacement (`OTEL_SERVICE_NAME`; `deployment.environment.name` in
  `OTEL_RESOURCE_ATTRIBUTES`; `OTEL_TRACES_SAMPLER`/`_ARG`;
  `OTEL_{TRACES,METRICS,LOGS}_EXPORTER=none`) — also when the standard
  variable wins. Behavior is unchanged; removal is planned for 1.0. The
  schemeless `http/protobuf` endpoint deprecation (A3) is now also once per
  process.
- **BREAKING — removed `WithExtraInstrumentation`, `Options.HasInstrumentation`
  and the `Options.ExtraInstrumentation` field (A9, G9).** They never changed
  what the helper instruments in Go; import `ext/otelsql`, `ext/otelredis` or
  `ext/otelaws`. `OTEL_HELPER_EXTRA_INSTRUMENTATION` has no effect and warns
  once when set.
- **Debug marker on entry spans (A9, R9, ADR-006).** With
  `OTEL_HELPER_DEBUG_LEVEL=true` (or `WithDebug`) `debug=true` is set on every
  span whose parent is absent **or remote** (was: no parent only, so a service
  called by another never marked its spans). Spans with a local parent are not
  marked; inbound tracestate/baggage never sets it; tracestate is not written.
- **`ext/otelsql` (A10, G6, design D14).** Driver names map to `db.system.name`
  (semconv v1.43.0): `pgx`, `pgx/v5`, `postgres` → `postgresql`; `sqlite`,
  `sqlite3` → `sqlite`; `mysql`; `sqlserver`, `mssql` →
  `microsoft.sql_server`; anything else → `other_sql` (was the raw driver name
  in `db.system`). The legacy `db.system` key is still emitted until 1.0 with
  the semconv v1.26.0 values (`postgresql`, `sqlite`, `mysql`, `mssql`,
  `other_sql`), on spans and on the `db.sql.*` pool metrics, unless
  `OTEL_SEMCONV_STABILITY_OPT_IN` contains `database` without `database/dup`
  (then only `db.system.name`). **BREAKING:** `Open` returns
  `(db, closeDB, err)` — call `defer closeDB()` instead of `db.Close()`; it
  unregisters the pool-metrics callback (which previously kept reporting a
  closed pool) and closes the pool. `Open` also returns an error (and closes
  the database) when the pool metrics can't be registered, instead of
  dropping it. `github.com/XSAM/otelsql` v0.35.0 → v0.44.0.
- **`ext/otelredis` (A10, G6, design D14).** `Instrument` also installs pool
  metrics (`redisotel.InstrumentMetrics` with `WithSemConvCompliantMetrics`):
  `db.client.connections.*` — Prometheus `db_client_connections_usage`,
  `_max`, `_idle_max`, `_idle_min`, `_waits_total`,
  `_waits_duration_nanoseconds`, `_timeouts_total`, `_hits_total`,
  `_misses_total`, `_create_time_milliseconds_*`, `_use_time_milliseconds_*`.
  Spans gain `db.system.name=redis` and no longer carry command values
  (`db.statement`, previously the full command including values) or
  `db.connection_string`. Call once per client; when the metrics step fails
  the error is returned and tracing is already installed. go-redis and
  `redisotel` v9.7.3 → v9.23.0.
- **Ext module tests (A10).** `ext/otelsql` (in-memory `modernc.org/sqlite`),
  `ext/otelredis` (`miniredis`), `ext/otelaws` (SQS client on a stub HTTP
  transport); test-only dependencies approved by the owner:
  `modernc.org/sqlite` v1.61.0 (BSD-3-Clause), `github.com/alicebob/miniredis/v2`
  v2.40.0 (MIT), `github.com/aws/aws-sdk-go-v2/{credentials,service/sqs}`
  (Apache-2.0). `aws-sdk-go-v2` v1.47.1 → v1.47.5.
- **`OTEL_METRICS_EXEMPLAR_FILTER` parsed by the helper (task A48, design D1
  row "Metrics exporters / interval / exemplars"; 2026-11-19).** The Go SDK
  read the variable alone, with `strings.ToLower(strings.TrimSpace(...))`
  (`sdk/metric@v1.47.0/config.go:197`): an unknown value silently stayed
  `trace_based`, and a value padded with Unicode whitespace (NBSP) was
  accepted where Python and .NET reject it. The helper now parses it in option
  resolution at every `Setup`, also with metrics off — `always_on`,
  `always_off`, `trace_based`, contract (ASCII) trim, ASCII case-insensitive,
  unset or blank = `trace_based` — and always passes
  `sdkmetric.WithExemplarFilter`, which the SDK applies after its own parse.
  Any other value writes one WARNING per `Setup` on the helper's stderr logger
  (`variable=OTEL_METRICS_EXEMPLAR_FILTER`, the value cut to 64 characters,
  `using=trace_based`). New exported constant `EnvMetricsExemplarFilter`. No
  `os.Setenv` (G7). Parity case `metrics.exemplar_filter_env_invalid_warns`:
  Go `xfail:A48` → `pass`. Tests: `go/a48_a49_test.go`.

### Python — detailed changes

- **Added (Python): `[kafka]` extra (confluent-kafka `>= 2.11, < 3`; task MX7,
  2026-12-12; specs/messaging-instrumentation).**
  `staffops_otel_helper.ext.kafka` instruments confluent-kafka without
  contrib (contrib's `opentelemetry-instrumentation-confluent-kafka` is not
  used).
  - `kafka_producer(conf, ...)` / `instrument_producer(producer, conf, ...)`
    return a `KafkaProducer` proxy (every other attribute is the producer's,
    `.wrapped` is the producer; the proxy is not an `isinstance` of
    `confluent_kafka.Producer`). Each `produce()` gives one PRODUCER span
    `send {topic}` that ends when the delivery report is served by `poll()` /
    `flush()`, so a span stays open until the application polls; after an
    acknowledgement it carries `messaging.destination.partition.id` and
    `kafka.offset`. The helper passes its own per-message callback, which
    calls the application's per-message callback, else the configuration's
    `on_delivery`. `delivery.report.only.error=True`: `kafka_producer()`
    emulates it (the application's callback runs for failures only, spans and
    metrics stay complete); on a producer given to `instrument_producer()` the
    span ends when `produce()` returns and a later failed report counts as a
    success in `messaging.client.sent.messages`. A raw confluent-kafka
    producer gets no span and no propagation; `produce_batch()` is forwarded
    untraced (one diagnostics line); a call the helper cannot read (bad
    argument names, malformed headers) goes through untraced, while a readable
    call the client rejects (`TypeError`, `ValueError`, `KafkaException`,
    `BufferError`) is a failed send.
  - `kafka_consumer(conf, ...)` / `instrument_consumer(consumer, conf, ...)`
    return a `KafkaConsumer` (not an `isinstance` of `confluent_kafka.Consumer`); `with consumer.process(msg):` (or
    `process(msg, consumer)`, or the `processor(consumer)` decorator, sync or
    `async`) runs the handler as the CONSUMER span `process {topic}`, a child
    of the creation context of the headers with a link to it (and to a
    different current span); `link_only=True` gives the semconv link-only
    shape; `links=` adds links. The handler runs with the extracted baggage.
  - Semconv v1.45.0 keys only (`OTEL_SEMCONV_STABILITY_OPT_IN` is ignored by
    this package); scope `StaffOps.OtelHelper.Kafka` with the schema URL
    1.45.0. `server.address` / `server.port` are the first `bootstrap.servers`
    entry (user information and a `proto://` prefix dropped, port 9092 when
    absent); `messaging.client.id` and `messaging.consumer.group.name` from
    `client.id` / `group.id`. `kafka.message.key` only with
    `record_message_key=True` (first 256 code points of a UTF-8 key, spans
    only). `destination_template=` (a function of the topic) replaces the
    topic in span names and on metrics.
  - Propagation: the global propagator writes into a copy of the headers
    (the caller's list or dict is never changed; existing `traceparent`,
    `tracestate`, `baggage` are replaced); a repeated header's last value
    wins.
  - Outbox: `store_context()` and `with outbox(stored):` (send span under the
    stored context, linked to the relay span; an invalid map writes one line
    at once, then at most one per reason every five minutes with the count
    since the last line, never the map's values). Send links:
    `with send_links(*links):`.
  - Failures: a failed delivery report or a raising `produce()` is ERROR with
    the Kafka protocol name (`MESSAGE_TOO_LARGE`, the names Go uses), the
    librdkafka name of a local error (`_MSG_TIMED_OUT`, `_QUEUE_FULL` for
    `BufferError`) or the D15 type, and writes no record. A handler exception
    is ERROR with its D15 type and one ERROR record in the process span's
    context on `staffops_otel_helper.failure.kafka`, exported as
    `StaffOps.OtelHelper.Kafka`. A cancellation (`asyncio.CancelledError`,
    `KeyboardInterrupt`) is not a failure.
  - Metrics, sampled or not, with the span current:
    `messaging.client.operation.duration` and `messaging.client.sent.messages`
    per send, `messaging.client.consumed.messages` and
    `messaging.process.duration` per process span; never the partition,
    offset, key or client id.
  - Not part of `[all]`. confluent-kafka outside `>= 2.11, < 3`, a
    `confluent_kafka.aio` client (`AIOProducer` refuses headers), or contrib's
    confluent-kafka instrumentation already active, leaves the client
    unwrapped with one diagnostics line. `outbox()` / `send_links()` scope
    objects cannot be entered twice at once (`RuntimeError`). Floor 2.11: the first release whose
    librdkafka runs a group consumer on Apache Kafka 4.x (no JoinGroup v0).
- **Added (Python): `[rabbitmq]` extra (task MX8, 2026-12-12;
  specs/messaging-instrumentation).**
  `staffops_otel_helper.ext.rabbitmq.instrument_rabbitmq(*, link_only=False,
  tracer_provider=None, meter_provider=None)` traces pika 1.3-1.5
  (`BlockingConnection`, `SelectConnection` and the other adapters) and
  aio-pika 9.4-10.2, without contrib. The extra installs pika only; aio-pika is
  the application's own dependency, its version checked at instrument time.
  - Send: one PRODUCER span `publish {exchange}` (`amq.default` for the default
    exchange) per `basic_publish` / `Exchange.publish`, under scope
    `StaffOps.OtelHelper.RabbitMQ`, schema 1.45.0. `traceparent`, `tracestate`
    and `baggage` are injected into a copy of the headers (the application's
    map and message are untouched). The span ends when the call returns: on a
    pika blocking channel in confirm mode, and on an aio-pika channel with
    publisher confirms, that includes the confirm, and a broker nack ends it
    ERROR with `error.type=broker-nack`. A pika `SelectConnection` confirm is
    not mapped. A returned mandatory message (`Basic.Return`, pika `UnroutableError`, aiormq `PublishError`)
    is `error.type=no-route`. A failed send marks the span only (no record).
  - Process: an automatic CONSUMER span `process {queue}` around every
    `basic_consume` / `Queue.consume` callback; `process(...)` (`with` /
    `async with`) and `@processor` (functions and methods: a leading `self` is skipped) for the `consume()` generator, `basic_get`
    and `queue.iterator()`. Child of the producer's context and linked to it
    (`link_only=True`: linked only). A handler exception ends it ERROR with the
    D15 type and writes one ERROR record (`staffops_otel_helper.failure.rabbitmq`,
    exported as `StaffOps.OtelHelper.RabbitMQ`); a cancellation does not.
  - Settlement: pika `basic_nack` / `basic_reject` and aio-pika `nack()` /
    `reject()` set `otelhelper.messaging.settlement` and
    `otelhelper.messaging.requeue` on the delivery's active process span; the
    status is unchanged. The helper never settles a delivery.
  - Server-named (`amq.gen-*`), exclusive and auto-delete queues (seen by the
    patched declare, or given) set `messaging.destination.anonymous` /
    `temporary` and leave the queue out of the span name and destination.
  - `messaging.message.id` and `messaging.message.conversation_id` are on the
    spans by default: an application that puts business identifiers in
    `message_id` / `correlation_id` exports them.
  - Outbox: `store_context()`, `with outbox(stored):` (send span child of the
    stored context, a link to the relay's span; an invalid map writes one line
    per reason at once ("first occurrence"), then at most one per 5 minutes
    with the count since the last line), `with
    send_links(...)`, `with send_template(...)`.
  - Metrics: `messaging.client.operation.duration`,
    `messaging.client.sent.messages`, `messaging.client.consumed.messages`,
    `messaging.process.duration`, sampled or not, with the span as exemplar,
    destination `messaging.destination.template` (never the routing key).
  - `register_queue_depth(parameters, queues, *, timeout=2.0)`: the observable
    gauge `otelhelper.rabbitmq.queue.messages` (ready count, passive declare)
    on a pika connection of its own, owned by a dedicated thread; one line per
    queue and failure-kind change. pika's own log records of that thread are
    dropped (they quote the virtual host).
  - Not part of `[all]`. A client outside its tested minors is not patched (one
    diagnostics line). The helper's spans are off while contrib's
    `PikaInstrumentor` / `AioPikaInstrumentor` is active (one diagnostics line).
    `OTEL_SEMCONV_STABILITY_OPT_IN` changes nothing here.
  - Core: `_scope.RABBITMQ` and the record logger
    `staffops_otel_helper.failure.rabbitmq` in `_scope.RECORD_LOGGERS`.
  - Parity: the 18 `amqp_message` cases pass in Python with pika's
    `BlockingConnection`, and again with aio-pika (`PARITY_AMQP_CLIENT`).
- **Added (Python): `[mongo]` extra (task MT5, 2026-12-10;
  specs/mongodb-instrumentation).**
  `staffops_otel_helper.ext.mongo.instrument_mongo(*, metric_target=True,
  tracer_provider=None, meter_provider=None)` traces pymongo 4.17-4.20, the
  sync and the asyncio client, without contrib.
  - One CLIENT span per API call, retries included, under scope
    `StaffOps.OtelHelper.Mongo`. Each caller-driven `getMore` is its own span
    with `db.mongodb.cursor_id` and a link to the cursor-creating span.
    `killCursors` and `endSessions` get no span. Retried attempts are
    `otelhelper.db.attempt_failed` events.
  - `server.address` is the client's configured address (host names
    lower-cased, as pymongo stores them). `db.operation.name` is the command
    the call sends. `db.operation.batch.size` for a `bulk_write` of two or
    more requests, never for `insert_many`.
  - Failures: ERROR with no description; `db.response.status_code` and
    `error.type` carry the server code (bulk: lowest-index write error
    first), else the qualified class name. The text goes to one ERROR record
    exported under the package scope.
  - `db.client.operation.duration` with the operation span as exemplar.
  - Not part of `[all]`; pymongo outside 4.17-4.20 is not patched (one
    diagnostics line). Core: records on `staffops_otel_helper.failure.mongo`
    are exported as `StaffOps.OtelHelper.Mongo`, over OTLP and in the stdout
    fallback's `logger` field.
  - Migration from contrib `opentelemetry-instrumentation-pymongo`: spans
    are per call, not per command; scope and names differ.
- **Added (Python): `TelemetryOptions.disabled_tracers` (specs/scope-filter,
  A65, task SFT5, 2026-12-10).**
  - Tracers whose name matches a pattern record nothing, also module-level
    tracers obtained before `setup_telemetry()`. Patterns use the
    metric-pattern glob, anchored and case-sensitive (brackets are literal).
  - A disabled tracer returns a new non-recording span with the parent's span
    context. Child spans, the injected `traceparent`, log records and
    exemplars keep the original parent; the helper's httpx client span under
    a disabled Kiota span has the caller's span as parent.
  - Names starting with `StaffOps.OtelHelper.` are never disabled. A pattern
    that can match one is warned, and so is a pattern made only of `*`. One
    INFO line, `disabled tracers: ...`, per setup that installs the helper's
    TracerProvider. The "global TracerProvider was already installed" warning
    and the re-setup warning name the option when it is set.
  - No environment variable; `OTEL_PYTHON_TRACER_CONFIGURATOR` is warned once
    per process as not honored. Traces only. A value that is not a list of
    strings raises `ValueError`. Without a usable pattern nothing changes.
  - A disabled FastAPI / ASGI or gRPC server scope still writes the one
    correlated record of a failed call (owner ruling 2026-12-10), with the
    inbound caller's ids. `traced(tracer=...)` and `record_failure()` on a
    disabled span still write one record with the parent's ids, without
    marking the parent.
  - Only the first setup's list applies (traces stay off after a re-setup).
  - Migration note: a pattern on an opt-in's former upstream scope name
    (`opentelemetry.instrumentation.sqlalchemy`, `.redis`, `.botocore*`) does
    not affect the opt-in, whose spans now carry
    `StaffOps.OtelHelper.<Package>`.
- **SQL duration metric, and ASGI receive/send spans (tasks A54, A59,
  2026-12-01; soak gap AG14).**
  - **Added, the SQL duration metric (A54):** `[sql]` records
    `db.client.operation.duration`.
    - Unit, buckets and scope: seconds, the semconv buckets 0.001–10, scope
      `staffops_otel_helper.ext.sql`.
    - It covers every cursor execution of an engine traced through
      `instrument_sql()`, sampled or not. Each insertmanyvalues page counts
      once, as contrib's spans do.
    - Attributes:
      - `db.system.name`;
      - `db.namespace` (not for SQLite);
      - `server.address` and `server.port`;
      - the legacy `db.system` and `db.name` in dup mode;
      - on a failure, `error.type` and `db.response.status_code`, the same
        values as on the span.
    - It writes no `db.operation.name` and no `db.query.summary` (owner,
      2026-12-01). Go and Node.js stop writing `db.operation.name` on this
      metric in the A55 batch.
    - When the statement span is sampled, it is the exemplar.
  - **Changed, ASGI spans (A59):** FastAPI no longer emits contrib ASGI's
    INTERNAL `<route> http receive` and `<route> http send` spans
    (`exclude_spans`).
    - To keep them, use `TelemetryOptions(asgi_event_spans=True)` or
      `instrument_fastapi(app, asgi_event_spans=True)`. This is a code option
      only; there is no env var.
    - Server spans, their status and `http.server.request.duration` are
      unchanged.
    - Side effect: a response with HTTP trailers ends its server span at the
      last body message. That already happened for unsampled requests.
  - **Demo:** the Python `b.db_client` demo cell flips from n/a to pass when
    the new images are deployed (demo DE25).
  - **Tests:** the test-only dependency `aiosqlite>=0.20,<1` is added to the
    `[dev]` extra, so the async-engine test runs in CI. On Python 3.13 with the
    lower bounds it is skipped, because SQLAlchemy 2.0.31 installs no
    `greenlet` there.
  - **Known limit:** an application `handle_error` listener on the `Engine`
    class that raises, registered before `instrument_sql()`, hides the failure
    from the metric, the span and the A36 record.
- **HTTP, gRPC and framework exception detail goes to a correlated log
  (task A37, ADR-014 decision 4; contract design D15, amendment
  2026-11-19).** The helper's TracerProvider is now
  `_exception_detail.HelperTracerProvider` (an SDK `TracerProvider`
  subclass) whose tracers for the FastAPI / ASGI, requests, httpx and gRPC
  instrumentations patch their spans. Every such span keeps status ERROR
  without a description and an `exception` event with `exception.type` only,
  at most one per exception object (the gRPC aio server recorded each
  `AbortError` twice, with message and stack). **Server spans** (FastAPI /
  ASGI SERVER, gRPC SERVER, sync and aio) write one ERROR record per span on
  the `staffops_otel_helper.failure` logger, in the span's context, sampled
  or not, none for a cancellation: body and `exception.message` = the first
  recorded exception's `str()` (a gRPC abort, which says only `Locally
  aborted.`, gives the dropped `<code>:<details>` description instead),
  `exception.type`, `exception.stacktrace` (the traceback without the
  helper's frames), `error.type` (the span's, e.g. `500`, else the
  exception's type) and the span's `http.*` / `rpc.*` attributes. A recording
  span writes it at `end()`; an unsampled one when `trace.use_span` sees the
  exception escaping it (contrib records nothing on unsampled spans).
  **Client spans** (requests, httpx, gRPC client, the other ASGI spans):
  type-only event, no description, no record. A foreign global
  TracerProvider gets none of this. Logs can now carry request-derived error
  text: treat the log pipeline as sensitive. `uvicorn.error` still writes its
  own uncorrelated ERROR record with the traceback (documented, HOW-TO).
  Tests: `tests/test_a37_exception_detail.py` (also pins contrib's own 500
  path: the FastAPI description is overwritten there, the root README row
  is corrected).

- **A37 review round (2026-11-19).** A server record is written only for a
  **failed** server span (ruling R1): HTTP — the span was set ERROR (5xx) or
  an exception escaped it; an exception the application recorded and
  answered with 2xx / 4xx writes none. gRPC — the code set after start is
  `UNKNOWN`, `DEADLINE_EXCEEDED`, `UNIMPLEMENTED`, `INTERNAL`, `UNAVAILABLE`
  or `DATA_LOSS`, or the handler's exception escaped without a code; aio and
  sync `NOT_FOUND` aborts write none. The record's `error.type` no longer
  depends on sampling (ruling R2): HTTP the response status, `500` when an
  exception escaped (also as `http.response.status_code` on an unsampled
  record); gRPC the D16 code name, `UNKNOWN` without a code — the entry above
  said "the span's, else the exception's type". Late `http.*` / `rpc.*`
  attributes are now tracked (never the start placeholder
  `rpc.grpc.status_code=0`), and record attributes keep their integer types.
  The `use_span` hook is self-tested when the provider is built: one
  warning per process names the effect when it does not arm; a swallowed
  internal error is one warning per process naming only its type. Tests:
  `tests/test_a37_exception_detail.py`.

- **A37 re-review (2026-11-19).** An unsampled FastAPI / ASGI span whose
  application records an exception and answers 5xx itself now writes its
  record, as a sampled one does (review N1): the helper wraps contrib asgi's
  `set_status_code`, which `otel_send` calls for both. Without a known
  status only an escaping exception makes an HTTP span failed (review L3).
  The record's HTTP `error.type` is the 5xx status when known, else the
  span's `error.type`, else the exception's type (review N6) — the entry
  above said `500` when an exception escaped; an exception escaping after a
  200 started keeps `http.response.status_code=200` (review N2).
  `_ExceptionDetailTracer.__getattr__` no longer recurses before init.

- **SQL exception detail goes to a correlated log (task A36, ADR-014;
  design D1 row "DB error text in exception events", amendment 2026-11-18).**
  A failed SQLAlchemy span (`[sql]`, both `instrument_sql()` and the `SQL`
  flag path) now writes one ERROR record on the `staffops_otel_helper.failure`
  logger (the `traced` channel: stdout JSON without a logs exporter, OTLP
  with one) in the span's context, sampled or not: body and
  `exception.message` = `str()` of the captured exception, `exception.type` =
  its qualified class name (or `__otel_error_type__`), `exception.stacktrace`
  = `traceback.format_exception`; without a captured exception, the dropped
  status description alone. The `connect` span's `exception` event, which
  carried the error text and the traceback, keeps only `exception.type` (the
  same qualified value; contrib events elsewhere use the bare class name);
  statement spans still get no event. Shared emitter
  `_failure.emit_exception_record` (usable by `ext.redis`). Logs can now
  carry the database's error text (e.g. a path or a duplicate value): treat
  the log pipeline as sensitive. Tests: `tests/test_a36_db_exception.py`.
  Redis (A26) and botocore (A27) are not changed.

- **A36 review round (2026-11-19).** Unsampled SQLAlchemy spans now write
  their record too: contrib sets no status on them, so the helper registers
  its own `handle_error` listener on `sqlalchemy.engine.Engine` (it reads
  contrib's `execution_context._otel_span`, contrib 0.63b0–0.66b2) and
  catches around the `connect` span; one record per span, sampled or not;
  none for a cancellation. The record carries `db.system.name`,
  `db.response.status_code` and `error.type`, and its
  `exception.stacktrace` puts the running frames (your call) above the
  traceback, without helper and OpenTelemetry frames, cut in the middle
  above 12 KiB. Severity stays ERROR (ADR-014 Deviation). Redis moves to task
  A52, botocore to A53.

- **A36 re-review round (2026-11-19).** A fetch that fails after its
  statement span ended successfully (`stream_results`, `yield_per`) no longer
  writes a record against that Unset span: a late arm needs the exception
  active at `end()` (or one in its `__context__` chain). The stack starts at
  the callers of the handling frame (no `_handle_dbapi_exception` above
  `_exec_single_context`). The record's `db.system.name` uses semconv values
  (`mssql` → `microsoft.sql_server`, `oracle` → `oracle.db`), and an
  unsampled `connect` record has it too. The `handle_error` listener is
  installed under a lock and stays registered (a no-op) after uninstrument.

- **OTLP redirects refused (task A31, design D1 row "OTLP export redirects";
  2026-11-18).** With `opentelemetry-exporter-otlp-proto-http` 1.42 the
  OTLP/HTTP exporters followed redirects: a 307/308 replayed the POST, its
  body and the custom OTLP headers to the `Location` host (requests drops only
  `Authorization` and `Cookie` when the host changes, so other headers, API
  keys included, were forwarded), and a 301/302/303 turned it into a GET
  without a body (1.45 already does not follow, silently). The helper now
  passes its own `requests.Session` (`session=`) that never follows a
  redirect — a credential-provider session
  (`OTEL_PYTHON_EXPORTER_OTLP_HTTP[_<SIGNAL>]_CREDENTIAL_PROVIDER`) is loaded
  by the SDK's loader and refused the same way — so a `3xx` export is
  dropped (not retried), and one ERROR per process, signal and status code goes to
  `staffops_otel_helper.export`: `otelhelper: the OTLP endpoint for traces
  answered HTTP 307 (a redirect); redirects are not followed, so these traces
  are not exported: configure the final endpoint URL signal=traces
  status=307`. The `Location` value is never logged. gRPC never followed
  redirects; it writes no helper line yet (task A51). Parity case
  `export.http_redirect_refused_warned`: `xfail:A31` → `pass`.
  *A31 review round (2026-11-18, design amendment (10), superseding (9)):*
  left alone, the exporter (1.42 and 1.45) reported a `3xx` export to the
  processor as successful, and the SDK self-metrics
  (`OTEL_PYTHON_SDK_INTERNAL_METRICS_ENABLED`) counted the lost batch as
  exported. The helper's response hook now closes the response unread and
  raises a `requests.exceptions.RequestException` subclass (not a connection
  error or timeout) naming only the signal and status: both bounds return
  FAILURE without a retry and write their own export error for every refused
  batch (`Failed to export … batch code: None, reason: OTLP export answered
  HTTP 307, a redirect; not followed (signal=traces status=307)`; the logs
  exporter's errors pass through the SDK `DuplicateFilter`, one per message
  template per 20-second window). A
  credential-provider loader that returns no session gets a plain refusing
  session; if the SDK's private loader is missing, one WARNING names the
  variable and that provider's session keeps the SDK's redirect handling.

- **`OTEL_METRICS_EXEMPLAR_FILTER` honored (task A33, design D1 row "Metrics
  exporters / interval / exemplars"; 2026-11-18).** The helper used to pass
  `TraceBasedExemplarFilter()` whatever the variable said. It now parses the
  variable in option resolution, at every setup, also with metrics off —
  `always_on`, `always_off`, `trace_based`, contract trim, ASCII
  case-insensitive, unset or empty = `trace_based` — and passes the matching
  filter to the `MeterProvider`. Any other value writes one WARNING per setup
  on `staffops_otel_helper.config` naming the variable and the value (cut to
  64 characters) and uses `trace_based`; the SDK never parses the variable
  itself, so the `ValueError` the Python SDK (1.42–1.45) raises on an unknown
  value cannot reach startup. Parity case
  `metrics.exemplar_filter_env_always_off` flips from `xfail:A33` to pass;
  Go and .NET already pass, Node.js stays `skip:no-upstream-node-exemplar-filter`.
  New case `metrics.exemplar_filter_env_invalid_warns` (394 cases): Python and
  .NET pass; Go is `xfail:A48` — its SDK keeps `trace_based` for an unknown
  value without a warning (task A48).

- **Protocol span error attributes (requirement R12, design D16, tasks A44,
  A46 Python part; 2026-11-18).** Only when the span ends with status ERROR
  and has no `error.type`; values already on the span are never overwritten
  and message text never reaches an attribute.
  - SQLAlchemy (`[sql]`, `instrument_sql()` and the default `SQL` path): a
    failed statement or `connect` span carries `db.response.status_code` =
    `error.type` = the PostgreSQL SQLSTATE (`pgcode`, then `sqlstate`, then
    `diag.sqlstate`, on the exception then its `__cause__`; accepted as
    `^[0-9A-Z]{5}$` with a digit, so `EPIPE` is rejected) or the MySQL /
    MariaDB server error number (`args[0]`, an `int` 1–65535 outside the
    client range 2000–2999), chosen by the span's `db.system.name` /
    `db.system`; else `error.type=_OTHER`. The exception is taken from
    `sys.exc_info()` in the wrapped `set_status(ERROR)` when its `str()`
    equals contrib's description, or from `record_exception` on `connect`
    (`_db_status.sql_error_code`). SQLite spans get `_OTHER` and keep
    contrib's file path in `db.namespace` / `db.name` and the span name
    (documented residual).
  - gRPC (the four contrib instrumentors, sync and aio): a TracerProvider
    wrapper (`_grpc_status`) writes `error.type` = the canonical name of
    contrib's `rpc.grpc.status_code` (a table built from `grpc.StatusCode`)
    on CLIENT spans for every non-OK code and on SERVER spans for the six
    server codes contrib marks ERROR; code 0 or none on an ERROR span (a
    failure that is not an `RpcError`) and a code above 16 give `_OTHER`.
    contrib 0.63b0–0.66b2 ignores `instrument(tracer_provider=...)` for sync
    channels (it reads the channel call's kwargs), so the helper binds an
    instance `wrapper_fn` on `GrpcInstrumentorClient` built from contrib's
    public `client_interceptor` / `intercept_channel`; another contrib layout
    warns once and leaves sync client spans without `error.type`.
  - Known gap, documented: a server handler that raises leaves the SERVER
    span Unset (code 0) while the peer receives `UNKNOWN`.
  - Tests: `tests/test_d16_error_type.py`.
  - Review round 1 (2026-11-18): an `OSError` candidate (the exception or its
    `__cause__`) is skipped, so aiomysql's `OperationalError(2013)` raised from
    `ConnectionResetError(104)` gives `_OTHER`, never `104`; a
    `db.response.status_code` already on the span without an `error.type` gives
    `error.type` = that value (semconv SHOULD); the sync-client `wrapper_fn` is
    unbound when `instrument()` is refused or raises and always in
    `uninstrument()`; a seam test pins contrib's `wrapper_fn` source;
    `with_call` and stream-unary are tested. Documented: a `grpc.aio` unary-response
    call (unary-unary, stream-unary) whose failure is not an `AioRpcError` (a
    cancel included) exports no CLIENT span (upstream contrib); aio
    streaming-response calls get `_OTHER` as sync calls do.

- **A30 owner rulings of 2026-11-06 (design D1 "HTTP opt-in metrics", "AWS
  RPC keys", "AWS service attribute values").** `TelemetryOptions.http_opt_in_metrics`
  / `OTEL_HELPER_HTTP_OPT_IN_METRICS` (`resolved.http_opt_in_metrics`): off,
  SDK views drop `metrics.HTTP_OPT_IN_METRICS` (active requests and body
  sizes, both HTTP semconv generations) from the contrib instrumentation
  scopes the helper installs, so an application's own instrument is kept. The botocore wrapper
  (`_aws_status.aws_call_span`) names every AWS call span
  `<Service>.<Operation>` (Bedrock GenAI spans excepted), with kind PRODUCER
  on SQS/SNS send and publish, CONSUMER on SQS receive and CLIENT otherwise,
  adds `messaging.operation.name` on SQS and SNS spans, and maps the RPC keys by `rpc_mode()`
  (legacy / `rpc` / `rpc/dup`); contrib's `get_server_attributes` is pointed
  at `server_attributes` (port 80 for a portless `http://` endpoint). Tests:
  `tests/test_a30.py`.

- **A30 instrumentation parity backlog (design D1 rows "gRPC span names",
  "Redis `db.operation.name`", "AWS service attribute values", "URL query
  redaction", 2026-11-05).** `GrpcSpanNameProcessor` (on the helper's
  TracerProvider) renames contrib grpc spans named `/<rpc.service>/<rpc.method>`
  to `<rpc.service>/<rpc.method>` at start; the health sampler still decides
  on the original name. The Redis tracer wrapper writes `db.operation.name`
  (the command as contrib names the span; `FT.SEARCH`/`FT.CREATE`) when a
  command span ends, none on pipeline spans. The botocore wrapper maps
  `messaging.system` `aws.sqs` → `aws_sqs` and adds
  `db.system.name=aws.dynamodb` to DynamoDB spans, dropping contrib's legacy
  `db.system` in the stable database mode (`_semconv.legacy_db_keys_enabled`).
  `REDACTED_QUERY_PARAMS` gains `access_token`, `X-Goog-Credential` and
  `GoogleAccessId`. Tests: `tests/test_a30.py`, `tests/test_a28_url_redaction.py`.

- **A29 fix round (2026-11-05).** The exporter-log filter masks each
  space-separated part of 4+ characters of a configured header value (the
  token of `Bearer <token>`), the HTML-escaped JSON form (and it JSON-escaped
  again) and the form-encoded form, in one pass, longest first; the
  `ensure_ascii` form is dropped. The bind-failure hint names what set the port
  (`prometheus_metrics_port`, `OTEL_EXPORTER_PROMETHEUS_PORT` or
  `OTEL_HELPER_METRICS_PORT`) and `OTEL_EXPORTER_PROMETHEUS_HOST` when one was
  set; the startup line names the host; the listener binds without a reverse
  DNS lookup. `::ffff:a.b.c.d` binds as IPv4 (`::ffff:0.0.0.0` is no longer
  "every interface"). Invalid host warnings use the shared fail-open text and
  never echo URL userinfo or query. The upgrade note on the Prometheus
  variables is in the Go section above and applies here.
- **A29 SDK error text, gRPC endpoint paths, Prometheus variables (design D1
  rows of 2026-11-05; not yet independently reviewed).** The OTLP exporters
  never log a response body, but they log server text: the HTTP reason phrase
  and, in `opentelemetry-exporter-otlp-proto-grpc` 1.45, the gRPC status
  details. `setup_telemetry()` adds a filter (`_sdk_log_mask.py`, once per
  process) to the SDK OTLP exporter loggers that masks the configured
  `OTEL_EXPORTER_OTLP[_<SIGNAL>]_HEADERS` values (4 characters or more; raw,
  decoded, JSON-escaped once and twice, `repr` form) in the message and the
  exception text (a masked traceback is folded into the message, `exc_info`
  cleared). A path on a gRPC endpoint is ignored with the warning
  `[OtelHelper] <variable>: endpoint path is ignored by the gRPC exporter.`
  `OTEL_EXPORTER_PROMETHEUS_PORT` beats `OTEL_HELPER_METRICS_PORT` (code
  `prometheus_metrics_port` still wins); `OTEL_EXPORTER_PROMETHEUS_HOST` sets
  the listener's bind address, read back as the new
  `ResolvedOptions.prometheus_metrics_host` (`""` = every interface). Tests:
  `tests/test_a29.py`.
- **BREAKING (narrow) — A28 URL query redaction (design D1 row "URL query
  redaction" of 2026-11-03; migration item 28).** A
  `UrlQueryRedactionProcessor` (`_url_redaction.py`), first on the helper's
  TracerProvider, writes the values of `REDACTED_QUERY_PARAMS` as `REDACTED`
  in `url.full`, `http.url`, `http.target` and `url.query` at span start
  (contrib util-http redacts only four names in client URLs; ASGI writes
  `url.query` as received). Tests: `tests/test_a28_url_redaction.py`. The
  list is a superset of contrib's default. *Fix round (2026-11-03):* the
  processor also patches the live span, so attributes written after start
  (ASGI rewrites `url.query`), the status description and exception events
  (a failed `requests` call) are redacted; tests go through requests, httpx
  and FastAPI.
- **A27 fix round (2026-11-03).** `error.type` falls back to
  `Error.QueryErrorCode`, the modeled exception class
  (`QueueDoesNotExist`) and, for an all-digit code, the HTTP reason
  phrase from a fixed table of Go's `http.StatusText` values (`NotFound`,
  `Forbidden`, `ServiceUnavailable`), as Go and Node; contrib's Bedrock `error.type` writes
  are dropped (every value comes from `aws_error_type()`); the 3.10 lower
  leg runs on `botocore==1.34.0`. aiobotocore is not covered.
- **BREAKING (narrow) — A27 AWS error status (design D1 rows "AWS error
  status", "AWS payload attributes" of 2026-11-03; migration item 27).**
  `instrument_aws()` and the deprecated `AWS` flag of `setup_telemetry()`
  bind contrib botocore to a new TracerProvider wrapper
  (`staffops_otel_helper/_aws_status.py`, a subclass of the `_db_status` one):
  a failed call keeps ERROR without description (contrib sets
  `str(error)`), `error.type` is the AWS error code
  (`ClientError.response["Error"]["Code"]`) when it matches
  `^[A-Z][A-Za-z0-9]{1,63}$`, else `_OTHER` (a transport error without an
  AWS code: its class name when that matches), and
  `aws.dynamodb.item_collection_metrics` is never recorded. The SNS phone
  number was already redacted by contrib (`phone_number:**`). botocore
  instrumented elsewhere without the wrapper is kept and warned once.
  `instrument_aws()` called twice is a no-op that returns True. Tests:
  `tests/test_a27_aws.py` (in-process fake: S3, DynamoDB, SNS). Test-only dev
  dependency `botocore>=1.34,<2` (Apache-2.0).

- **A25: `instrument_sql(engine)` after `setup_telemetry()` (2026-11-03).** An
  engine created before `setup_telemetry()` was never traced, and
  `instrument_sql(engine)` still returned True. It now attaches the wrapped
  per-engine tracer, built the same way contrib's `instrument(engine=...)`
  builds it (`EngineTracer`, 0.63b0 and 0.66b2). An engine already traced is
  left alone. If the contrib layout is not the expected one, it warns and
  returns False.

- **A25 second fix round (2026-11-03).** The default `SQL` path of
  `setup_telemetry()`, the deprecated `OTEL_HELPER_EXTRA_INSTRUMENTATION`
  default, now instruments SQLAlchemy through the same status wrapper as
  `instrument_sql()`. Before this round it still wrote the database error
  text as the status description, and a later `instrument_sql()` did nothing.
  If other code instrumented SQLAlchemy first, `instrument_sql()` keeps that
  instrumentation and warns once; re-instrumenting would drop the listeners
  of engines already created. An empty or whitespace-only
  `OTEL_SEMCONV_STABILITY_OPT_IN` is treated as unset (`http,database/dup`).
  Every token is ASCII-folded, so `HTTP` and `HTTP/DUP` now select stable and
  dup HTTP. In dup mode the full new and full legacy attribute sets are
  emitted. The normalized value is written back to `os.environ`, so child
  processes inherit it.

- **BREAKING (narrow) — A26 Redis DB error status (design D1 row "DB error
  status", amended 2026-11-03; migration item 26).** `instrument_redis()` and
  the `REDIS` flag of `setup_telemetry()` bind contrib redis to the same
  TracerProvider wrapper as `ext.sql` (moved to `staffops_otel_helper._db_status`):
  a failed command keeps status ERROR without its description. A second
  `instrument_redis()` call returns True; a Redis instrumented elsewhere
  without the wrapper is kept and warned once. New test-only dev dependency
  `redis>=5.0,<9`; tests `tests/test_a26_redis.py` (an in-process RESP fake,
  and a real Redis with `REDIS_TEST_URL`).

- **BREAKING (narrow) — A26 fix round (2026-11-03).** A failed Redis span
  carries the reply's code as `db.response.status_code` and `error.type`
  (`_OTHER` when redis-py stripped it, e.g. `ERR`, `NOAUTH`). A Redis
  pipeline error's `exception` event no longer carries the failing command's
  arguments: redis-py writes `Command # N (<command and args>) of pipeline
  caused error: …`, now recorded as `Command # N (LPUSH ? ?) …` in
  `exception.message` and in a rebuilt `exception.stacktrace` (sync and
  asyncio). The wrapped mark is cleared on `uninstrument()`, and the
  `SQL`/`REDIS` flags of `setup_telemetry()` warn once when other code
  instrumented SQLAlchemy or Redis without the helper's wrapper. The
  test-only `redis>=5.0,<9` dependency is owner-approved; `ci/lower.txt`
  pins `redis==5.0.0`; compose `python-tests` and CI `python-test` run the
  real-Redis cases.

- **A26 final round (2026-11-03).** The Redis reply code comes from the
  exception's `status_code` (redis-py 8.x), an allowlisted leading code, or
  the redis-py exception class; on redis-py < 8 a plain `ResponseError` is
  `ERR` (redis-py strips it). Unknown codes, including a Lua `error_reply`'s
  first word, are `_OTHER` (redis-py 8.x) or `ERR` (older). The Redis wrapper
  never raises into the instrumented call: on an internal error it records a
  minimal sanitized event. Chained exceptions' messages are sanitized in the
  stacktrace too, and any text with `of pipeline` loses what is between `(`
  and `) of pipeline`.

- **BREAKING (narrow) — A25 DB error status and database semconv opt-in
  (design D1 rows of 2026-11-03: "DB error status", "Database semconv
  opt-in").** `instrument_sql()` binds contrib sqlalchemy to a TracerProvider
  wrapper. A failed statement's span (and a failed `connect`) keeps status
  ERROR **without its description**, which was the database error text
  (`str(exc)`). `OTEL_SEMCONV_STABILITY_OPT_IN` is normalized before contrib
  reads it: the value is ASCII-folded, and an empty or database-less value
  gets `database/dup` appended. So `http` (or an empty value) now emits both
  `db.system.name` and `db.system`, not `db.system` only, and `DATABASE`
  means `database`. The rule is now the same in Go and Node.js.

- **A24 explicit instance id in a worker (design D1 row of 2026-11-02,
  "Explicit instance id in a worker").** The warning for a
  `service.instance.id` set in code or `OTEL_RESOURCE_ATTRIBUTES` in a worker
  forked after the helper was imported is now a conditional, with the
  same wording as Node.js except the worker kind (`forked`/`cluster`):
  `service.instance.id is set explicitly in a
  forked worker: unless each worker sets a different value, every worker
  reports the same id; leave it unset so each process gets its own` (it
  stated the collision as a fact and named the two sources). Log searches on
  the old text need updating. The value is still kept.
- **BREAKING — A23 stdout fallback rulings from the Node B8 work (design D1
  rows of 2026-11-02; migration item 24).** The stdout JSON fallback
  (`_console.JSONFormatter`): `time` in UTC with `Z` whatever the process
  zone (`_rfc3339_ms`; it wrote local time with its offset when `TZ` was not
  UTC); **compact separators** `(",", ":")` as Go and Node.js
  (`{"time":"…","level":"INFO",…}` instead of `{"time": "…", "level": …}`;
  the example output in `python/example/README.md` relied on the old
  spacing and is updated); valid JSON for every value — the fast path is
  `json.dumps(…, default=_text, allow_nan=False)` (a raising `__str__`
  gives `[unprintable <type>]`), and only when it raises are the failing
  fields retried one by one and sanitized: non-finite floats as `"nan"` / `"inf"` / `"-inf"` (`json.dumps`
  wrote bare `NaN` / `Infinity`), a cycle as `"[Circular]"` (the record used
  to be dropped with a logging error on stderr), dict keys json cannot
  encode (tuples, objects, NaN/inf) as `str(key)`, and a value the
  sanitizer cannot walk (too deep, a dict subclass whose `items()` raises)
  as its text — no extra can cost the record. New parity case `logging.stdout_time_utc_under_tz`
  (`TZ=America/Sao_Paulo`; it fails on the old code) and tests in
  `tests/test_logging_a5.py` (time zone, reserved extras, non-finite floats,
  cycles, tuple keys, depth 900 still encoded as before, deeper as text).
  Recorded, no change: extras named `time`, `level` or `logger` are skipped;
  `exception` keeps the traceback (with `exc_info` it replaces an
  `exception` extra); the OTel scope is the logger name.

- **BREAKING — A21 rulings from the Node B7 work (design D1 rows of
  2026-11-02).** The helper's Prometheus reader rewrites the unit of Gauges in
  `1` to `ratio` in `_receive_metrics` before the upstream exporter
  translates them (its `_mapping.py` maps `1` to no suffix), so they scrape
  with `_ratio` as in Go. The standalone listener is a helper-owned
  `ThreadingHTTPServer` (`IPV6_V6ONLY` off, IPv4 fallback when IPv6 is
  unavailable; a busy port still raises) serving `generate_latest` of the
  dedicated registry on `GET`/`HEAD /metrics` only (404 elsewhere, 405 for
  other methods, requests not logged), replacing `start_http_server`.
  Disabled-metric Views escape `[` (`[[]`) and are not created for patterns
  with an upper-case letter (the SDK lower-cases names and View patterns);
  code items are trimmed. The port grammar (`^\+?[0-9]+$`, at most five
  significant digits converted) replaces `int()`. Tests: `tests/test_a21.py`.
  **Fix round (2026-11-02):** the reader adapter also merges colliding label
  names (data points and resource, sorted values joined by `;`); the listener handler
  routes every method through one check (`__getattr__` for `do_*`), reads
  the path with `urlsplit`, has `timeout = 10`, answers 500 when
  `generate_latest` raises and logs it, and its servers log `handle_error`
  on the helper logger; the listener is stopped when a foreign MeterProvider
  wins; an upper-case pattern warns once (variable named, pattern not
  echoed).

- **A20 rulings from the Node B5 review (design D1 rows of 2026-10-30).**
  `OTEL_HELPER_SAMPLE_RATIO` that is not a plain decimal in [0, 1] (`2`,
  `nan`) is warned `sample ratio is not a number in [0, 1];
  using=parentbased_always_on` and ignored instead of clamped (the sampler is
  the same: not breaking). `OTEL_PROPAGATORS`: every token is scanned (no
  early return at `none`), one warning per skipped token — `propagator not
  supported by the Python helper, ignored` for `b3`/`b3multi`/`jaeger`/`xray`/
  `ottrace`, else `unknown propagator, ignored` — with `variable`, `value` and
  `using` (the effective list), and `none` with other values warns `"none"
  combined with other propagators; propagation disabled`; the combined
  "unsupported propagator(s)" line is gone. Env enum values fold ASCII only
  (`ascii_lower`/`ascii_upper`: `str.lower()` maps U+212A to `k`,
  `str.upper()` U+0131 to `I`), also for health-path matching and the
  `OTEL_SEMCONV_STABILITY_OPT_IN` token check.

- **BREAKING — A19 rulings from the Node B4c work (design D1 rows of
  2026-10-29; migration item 22).** `OTEL_METRIC_EXPORT_INTERVAL` is checked
  against `^\+?[0-9]+$` before `int()` (no `_`, no non-ASCII digits) and
  clamped at 2 147 483 647 with a warning; `export_interval_ms` above it
  raises `ValueError`. Unknown `OTEL_HELPER_DISABLED_SIGNALS` entries warn
  once. `OTEL_CONFIG_FILE` warns once per process naming the variable only.
  The standard variable already won over `OTEL_HELPER_DISABLED_SIGNALS`, and
  a code `logging` metric exporter already failed. Same seven new cases.
  **Fix round (BREAKING):** `_resolve_export_interval` accepts any number of
  digits (the unreleased A19 draft raised above 4300 digits in `int()`): the
  `+` and leading zeros are dropped and more than 10 significant digits
  clamp, as in Go. The
  standard variable counts as set only with a valid entry, and
  `metric_exporters` wins for metrics; code `metric_exporters` and
  `disabled_signals` are de-duplicated after normalization (`["none",
  "none"]` disables metrics instead of raising); `OTEL_EXPERIMENTAL_CONFIG_FILE`
  warns like `OTEL_CONFIG_FILE`; `_warn_once` truncates echoed string values
  to 64 code points; the parity driver reports the effective
  `metric_exporters` and maps `disabled_signals`. Same seven fix-round cases.
- **BREAKING — A18 rulings from the Node B4b review (design D1 rows of
  2026-10-29; migration item 21).** Every OTLP signal gets an explicit
  `timeout` (10 s by default), which is also the `export_timeout_millis` of
  its `PeriodicExportingMetricReader` (`OTEL_METRIC_EXPORT_TIMEOUT` is no
  longer honored; the three timeout variables warn). The batch processors get
  the same value for consistency, but the 1.4x SDK ignores it. An export batch
  size above the queue size warns naming both variables and the queue size is
  passed as `max_export_batch_size` (the SDK raised `ValueError`). `export_timeout_ms` above
  86 400 000 raises `ValueError`. New module `_tls`: the helper resolves and
  validates the TLS files (`ssl` `load_verify_locations` / `load_cert_chain`
  with a non-prompting password callback) and passes gRPC channel credentials
  or the HTTP file paths, with the TLS variables masked during exporter
  construction. Header values must be printable ASCII; `-bin` keys are sent
  as `bytes`. A value-length limit of `0` warns and the next level applies
  (`SpanLimits`; `LogRecordLimits` where `LoggerProvider` accepts
  `log_record_limits` — 1.45 does, 1.42 does not: documented limitation).
- **BREAKING — endpoint rulings from the Node B4a review (design D1 rows of
  2026-10-29, task A17; migration item 20): zone ids, non-canonical IPv4 and
  non-reg-name hosts, port 0, invalid path escapes.** Endpoints are split by RFC 3986 instead of
  `urlsplit`: a backslash anywhere (also in userinfo, where it used to leak
  the password into diagnostics — `redaction.password_with_backslash`), an
  empty host (`http://:4317`, `http:///x`, `//h:4317`), port `0`, a space, a
  percent-encoded byte or an **IPv6 zone id** in the host make the value
  invalid — zone ids used to work over gRPC; they now fall back (env) or
  raise (code). Invalid values are always shown as `<unparseable URL>`. A
  control character beats an opaque scheme (`unix:/x\x7f` is invalid, not
  "unsupported"). Non-ASCII hosts are punycoded with UTS #46 non-transitional
  processing via the `idna` package; a host failing it is invalid. An empty `?` or `#` is removed with the
  userinfo/query warning; an `@` in the path or query warns "endpoint path
  contains '@' — misplaced credentials?" naming the variable only. An
  unparseable `OTEL_EXPORTER_OTLP[_<SIGNAL>]_INSECURE` now warns even when no
  endpoint is configured. An empty code `otlp_protocol` or `compression`
  (`""`) is "not set" instead of raising `ValueError`. Valid path escapes are
  kept verbatim on the wire (`/a%2Fb`); an invalid one (`/%zz`) in an
  http/protobuf path is invalid (warn and fall back / raise) — `requests`
  would otherwise double-encode every escape of the URL. Refutation round
  (same task): a port of any length is parsed (leading zeros stripped; more
  than 4300 digits used to raise `ValueError` out of the resolver); IDN hosts
  use UTS #46 non-transitional with IDNA 2008 validation (`straße.de` →
  `xn--strae-oqa.de`, ZWJ/ZWNJ invalid; emoji and some `_` / long labels Go and
  Node accept are invalid — README gaps); an ASCII host must be an RFC 3986
  reg-name or an IP literal, and a host ending in a number a canonical dotted
  quad (`127.1`, `1.2.3.256` invalid); an opaque value renders as `unix:` only;
  `%40` in a path counts as `@`. Final review round: with an `@` (or `%40`) in the path or query every
  diagnostic shows only `<scheme>://` (`<schemeless endpoint>` for a schemeless
  value) — `http://user:1234/x@host` used to show `http://user:1234`; a
  non-ASCII host with an empty label or over 253 characters after punycode is
  invalid; a dotted quad with one trailing `.` (`10.0.0.1.`) is accepted; an
  http/protobuf value with an invalid path escape renders as
  `<unparseable URL>`.
- **New core dependency `idna>=3.7,<4`** (BSD-3-Clause; 3.7 fixes
  CVE-2024-3651) for UTS #46 host conversion (design D1 IDN row, A17). It was
  already installed through `requests`; it is now declared. Lower CI leg pins
  `idna==3.7`.
- **BREAKING — identity and resource rulings (design D1 rows of 2026-10-29,
  task A16; migration item 19).** `service_name=` / `environment=` beat the
  same key in `resource_attributes` in the emitted resource, not only in the
  resolved value. A blank `service.name`, `deployment.environment.name` or
  `service.instance.id` (empty or contract-trim-set only) in
  `OTEL_RESOURCE_ATTRIBUTES` or `resource_attributes` counts as not provided:
  the next precedence level applies (SDK default + warning; absent + ADR-003
  warning; SDK/helper-generated id). The helper parses
  `OTEL_RESOURCE_ATTRIBUTES` itself (`parse_resource_attributes`, no
  `OTELResourceDetector`): blank items ignored, split at the first `=`,
  percent-decode then trim with the contract set; an item without `=`, with
  an empty or non-UTF-8 key is skipped and an invalid `%` escape or non-UTF-8
  decode keeps the value literal, each with one warning per process naming
  item **positions** only. The SDK's own warning, which printed the raw item
  when `opentelemetry.sdk._logs` called `Resource.create()` at import, is
  dropped by a process-local `logging.Filter` on `opentelemetry.sdk.resources`
  during the helper's import and setup (only that record; the environment is
  never touched). The resource is built without `Resource.create()`:
  `telemetry.sdk.*` always come from the SDK (a code value warns once, naming
  the key), the schema URL is semconv 1.43.0 (the contract literal), the
  default service name is `unknown_service:<interpreter>` on every SDK
  version, and `OTEL_EXPERIMENTAL_RESOURCE_DETECTORS` is ignored with a
  once-per-process warning. On SDK ≥ 1.45 the helper restores its resource
  after the SDK's fork refresh, so detector attributes are not re-added and an
  explicit (code/env) `service.instance.id` survives the fork — the SDK used
  to replace it; a generated id still becomes the SDK's fresh per-process id
  (precedence: code > env > SDK detector on ≥ 1.45 > helper UUID). New
  `ValueError`s: an empty or non-string key in `resource_attributes`, and a
  non-string identity value (`service.name`, `deployment.environment.name`,
  `service.instance.id`). The "no service name" and ADR-003 warnings are now
  once per process (were once per options object).
- **Breaking — package renamed to `staffops-otel-helper` / `staffops_otel_helper`
  (ADR-011, from `0.3.0rc3`; `0.3.0rc2` was still `otel-helper`).** The
  distribution, the import package and the helper loggers carry the owner
  prefix, so a third party cannot squat the install name. The wheel also ships
  a deprecated `otel_helper` compatibility module (0.3.x only, removed in 1.0):
  one `DeprecationWarning` attributed to the importing line plus the same
  notice logged once on `staffops_otel_helper.compat` (design D8), re-exports
  of the public API, submodule imports (`otel_helper.ext.sql`,
  `otel_helper.metrics`, …) aliased to the same module objects so the helper
  keeps one copy of its state (safe under concurrent first imports), and `.pyi`
  stubs so type checkers resolve the old submodule paths. Logger names are not
  aliased. Design D6/D8/D14 amended 2026-10-29; CI, examples, e2e and docs use
  the new names (migration guide above).
- **Packaging:** the wheel and sdist now carry `LICENSE` (Apache-2.0 §4a), and
  the sdist excludes local coverage, cache and build leftovers.
- **Fix — the missing-extra `ImportError` no longer says `pip install
  otel-helper[<extra>]`.** The package is not on PyPI and the name was not
  registered there, so installing it by name could fetch an unrelated package.
  `staffops_otel_helper.ext.{aws,redis,sql}` now say "Install the staffops-otel-helper wheel
  with the [<extra>] extra (not on PyPI; see CONSUMING.md)"; `python/README.md`
  and `python/HOW-TO.md` install the wheel or a hash-pinned URL instead of the
  bare name (design D14, corrected 2026-10-28).

- **Fix — code options equal to the helper default no longer lose to the
  environment (design D1 edge-case rulings, A13).** `sample_ratio=1.0` beats
  `OTEL_TRACES_SAMPLER` and `OTEL_HELPER_SAMPLE_RATIO`;
  `prometheus_metrics_port=9464` beats `OTEL_HELPER_METRICS_PORT`;
  `disabled_metrics=[]` / `disabled_signals=[]` beat their env lists;
  `debug_level=False` beats `OTEL_HELPER_DEBUG_LEVEL=true`;
  `extra_instrumentation="SQL"` beats `OTEL_HELPER_EXTRA_INSTRUMENTATION`;
  `minimum_log_level=logging.NOTSET` is honored. **API change:** these
  fields (plus `export_interval_ms` and `metric_exporters`) default to `None`
  and only ever hold the code value; the effective values are on the new
  read-only `options.resolved` (`ResolvedOptions`, in `staffops_otel_helper.config`).
  So a value assigned after construction counts as code,
  `dataclasses.replace()` of a resolved object and a second
  `setup_telemetry()` with the same object (after `shutdown_telemetry()`)
  re-read the environment for everything code left unset, and an
  `OTEL_HELPER_SAMPLE_RATIO` value does not stick. Code types:
  `disabled_signals`/`disabled_metrics` accept lists or tuples of strings,
  `debug_level` bools or ints; other types raise `ValueError` (migration item 3).
- **Fix — `metrics_app()` can be served on the exact path.** It returns an ASGI
  callable-class instance, so `app.add_route("/metrics", metrics_app())` /
  `Route("/metrics", metrics_app())` answer `GET /metrics` with 200 (before,
  `add_route` raised `TypeError`). `app.mount("/metrics", …)` still works but
  redirects `/metrics` → `/metrics/` (307); use the route form. Served on its
  own, it completes the ASGI `lifespan` handshake and ignores non-HTTP scopes.
- **Fix — `staffops_otel_helper.ext.*` import errors name the right cause.** "library
  'X' is not installed" only for a `ModuleNotFoundError` of that extra's
  library (`botocore`, `redis`, `sqlalchemy`); "instrumentation not installed"
  only when the contrib instrumentor module (`opentelemetry.instrumentation.<lib>`)
  or one of its parent packages is missing; anything else (version skew,
  another missing `opentelemetry.*` module such as
  `opentelemetry.semconv._incubating.attributes`, a missing transitive
  dependency, no module name) reads `failed to import the <SQL|Redis|AWS>
  instrumentation: <error>`.

Config contract, task A3 (`specs/config-contract-v0.3/`, ADR-001, ADR-003,
design D1/D4/D12). Behavior changes, with migration notes:

- **BREAKING — stable HTTP semantic conventions (R10/D12).** `setup_telemetry()`
  and the `staffops_otel_helper.ext.*` entry points default `OTEL_SEMCONV_STABILITY_OPT_IN`
  to `http,database/dup` (A10 validation: was `http`) before any instrumentor runs: `http.server.duration` (ms, `http.method`,
  `http.target`) becomes `http.server.request.duration` (s, `http.request.method`,
  `http.route`, `url.scheme`), same for the client. A user value always wins;
  `http/dup` emits both generations. A value without `http`, or an
  instrumentation initialized before the helper, logs one warning. This
  matches the Go HTTP row above.
- **BREAKING — OTLP env vars are left to the SDK (ADR-001).** An absolute
  `http(s)://` env endpoint is no longer rewritten: the path prefix is kept
  (`.../otlp` → `/otlp/v1/<signal>`), an HTTP URL without a port uses 443/80
  instead of 4317, IPv6 literals work, and `OTEL_EXPORTER_OTLP_<SIGNAL>_ENDPOINT`
  / `_PROTOCOL` / `_HEADERS` / `_COMPRESSION` / `_TIMEOUT` are honored.
  "OTLP configured" is per signal: only a traces endpoint → traces exported,
  metrics fall back to Prometheus, logs stay local (no silent `localhost:4317`).
- **Helper-owned shims** (each warned where the input is suspicious):
  schemeless `host[:port]` → `https://` (`http://` only with
  `OTEL_EXPORTER_OTLP_INSECURE=true`), default port 4317/4318, deprecated for
  http/protobuf; a gRPC URL without a port → 4317 + "set an explicit port";
  `INSECURE` contradicting the scheme → the scheme wins for that signal;
  `CERTIFICATE` with a plaintext endpoint → warning; URL userinfo/query are
  stripped from gRPC targets.
- **BREAKING — `OTEL_EXPORTER_OTLP[_<SIGNAL>]_TIMEOUT` is milliseconds** (spec;
  the Python SDK reads seconds — D1.e). `10` now means 10 ms (warned as "looks
  like seconds"); use `10000`. `TelemetryOptions.export_timeout_ms` defaults to
  `None` (SDK default 10 s) instead of always passing 10 000.
- **gzip by default** when neither code (`TelemetryOptions.compression`, new)
  nor `OTEL_EXPORTER_OTLP[_<SIGNAL>]_COMPRESSION` sets it (D1.d). Env values are
  case-insensitive `gzip`/`none` (`none` no longer crashes the gRPC exporter);
  anything else, including `deflate`, warns and uses gzip.
- **Edge-case rulings** (design "D1 edge-case rulings"): boolean env values
  other than `true` (case-insensitive) are false with a warning
  (`INSECURE=yes` was ignored before); `OTEL_SDK_DISABLED=true` installs only
  propagators (no providers, exporters, `/metrics` listener or log handlers);
  `OTEL_EXPORTER_OTLP[_<SIGNAL>]_HEADERS` are parsed by the helper (malformed
  items skipped, warned by position only); URL userinfo/query/fragment are
  stripped from every endpoint (put credentials in `*_HEADERS`) — this also
  fixes `.../otlp?x=1` losing every HTTP signal; an invalid per-signal endpoint
  or timeout falls back to the generic one; `unix://`/`ftp://` endpoints leave
  the signal unconfigured; whitespace-only `OTEL_SERVICE_NAME`/`SERVICE_NAME` is
  unset; forking after setup on sdk 1.42–1.44 (`--preload`) warns. Header
  keys must match `[A-Za-z0-9._-]+` (case-insensitive, last wins; values
  percent-decoded, invalid escapes kept and warned); env timeouts are decimal
  milliseconds only (`^[0-9]+(\.[0-9]+)?$`: `1e3`, `.5`, `+5` warn and fall back)
  clamped to [1 ms, 24 h]; unparseable endpoints — including a control
  character inside the URL — are shown as `<unparseable URL>` and fall back;
  endpoint env values are trimmed; an invalid `%` escape or non-UTF-8 header
  value is kept whole and literal, a decoded control character skips the item;
  IPv6 zone ids warn over http/protobuf (urllib3 can't resolve them).
- **Code values fail fast**, naming the option: wrong types, `sample_ratio`
  outside [0, 1] or NaN, `prometheus_metrics_port` outside [0, 65535],
  unknown `disabled_signals`, `insecure` contradicting the code URL's scheme.
- **BREAKING — service name (R5).** `OTEL_SERVICE_NAME` and
  `OTEL_RESOURCE_ATTRIBUTES` now beat `SERVICE_NAME`; with none set the helper
  sets nothing (SDK `unknown_service*`) and warns; the `my-service` default is
  gone (`TelemetryOptions.service_name` defaults to `None`).
- **BREAKING — environment (R4, ADR-003).** Unset → `deployment.environment.name`
  absent + one warning, log level INFO (was `LOCAL`/DEBUG); unknown values are
  emitted verbatim (were `LOCAL`); `OTEL_RESOURCE_ATTRIBUTES` beats `ENVIRONMENT`
  and is never overwritten. `TelemetryOptions.environment` defaults to `None`
  and also accepts a string.
- **`service.instance.id` (D4).** When neither code nor `OTEL_RESOURCE_ATTRIBUTES`
  nor the SDK (≥ 1.45) provides one, the helper adds a per-process UUID (sdk
  1.42–1.44). An explicit id in a worker forked after import warns (never
  rewritten). Call `setup_telemetry()` only in each worker (gunicorn
  `post_fork`), not in the preloaded module — a second call in a worker is a
  no-op; a worker forked after setup ran in the parent warns on its next
  helper call.
- **Env parsing never raises (R8).** Unknown/unparseable env values warn and
  fall back: `OTEL_METRICS_EXPORTER` (unknown, `none,x` → none, `otlp` without a
  metrics endpoint → legacy inference), `OTEL_METRIC_EXPORT_INTERVAL` ≤ 0 or
  garbage, `OTEL_EXPORTER_OTLP_PROTOCOL`, `_INSECURE`, `_TIMEOUT`,
  `_COMPRESSION`, `OTEL_SDK_DISABLED`, `OTEL_HELPER_*` numbers/booleans. Invalid
  values passed in code still raise `ValueError` naming the field.
- **`OTEL_{TRACES,METRICS,LOGS}_EXPORTER`**: `none`, `console` (new),
  deprecated `logging` (→ `console` + warning) and lists; they beat the
  deprecated `OTEL_HELPER_DISABLED_SIGNALS` for their signal.
- **`OTEL_PROPAGATORS` is honored** for `tracecontext`, `baggage` and `none`;
  any other value (`b3`, `jaeger`, `xray`, …) is warned and skipped (W3C default
  when nothing supported is left) instead of the API's `ValueError`; casing and
  empty tokens are normalized. This needs `staffops_otel_helper` imported before any
  other OpenTelemetry module.
- **New options**: `traces_endpoint` / `metrics_endpoint` / `logs_endpoint`
  (used verbatim), `compression`. A generic `otel_endpoint` set in code always
  gets `/v1/<signal>` appended for http/protobuf: a code value already ending in
  `/v1/traces` now becomes `/v1/traces/v1/traces` — pass it as
  `traces_endpoint` instead. `resolve_insecure()` was removed (TLS follows the
  scheme).
- **`TelemetryOptions` after setup**: `service_name` is `None` when nothing
  configures one, and `environment` is `None` when unset or a plain `str` for
  values outside LOCAL/DEV/HML/PRD — code reading `options.environment.value`
  must handle both.
- **Examples**: `python-api` / `python-backend` pin grpcio 1.76 and
  `protobuf>=6.33.5,<7`, and drop the redundant contrib `0.63b1` pins. The old
  `protobuf==5.27.0` pin crashed at start with `VersionError`: the unpinned
  `googleapis-common-protos` (1.76.0, a dependency of the OTLP exporters, whose
  `google/rpc/*_pb2.py` the gRPC exporter imports) is generated with protobuf
  6.33.5 (opentelemetry-proto itself is 5.26.1 gencode).
- **Diagnostics** go only to the `staffops_otel_helper.*` loggers and never print
  `*_HEADERS`, `*_CLIENT_KEY` or URL userinfo/query values; a source-scan test
  enforces the channel.

Sampler, task A4 (R6, design D3, ADR-002):

- **BREAKING — the sampler is ParentBased.** Default is `parentbased_always_on`:
  a child of a remote `traceparent` with `sampled=0` is no longer recorded
  (was: always sampled). `sample_ratio < 1.0` in code and the deprecated
  `OTEL_HELPER_SAMPLE_RATIO` (used only while `OTEL_TRACES_SAMPLER` is unset)
  now build `ParentBased(TraceIdRatioBased(x))` instead of a bare ratio sampler.
  Migration: prefer `OTEL_TRACES_SAMPLER=parentbased_traceidratio` +
  `OTEL_TRACES_SAMPLER_ARG`.
- `OTEL_TRACES_SAMPLER` / `_ARG` are parsed by the helper (spec names,
  case-insensitive, whitespace trimmed). An unknown name logs one warning on
  `staffops_otel_helper.tracing` and uses the default; an invalid or out-of-range `_ARG`
  warns and uses 1.0 (SDK 1.42 raised `ValueError` at setup for e.g. `_ARG=2`).
  The spec names the helper does not implement (`jaeger_remote`,
  `parentbased_jaeger_remote`, `xray`) warn "unsupported by this helper".
- `_ARG` and `OTEL_HELPER_SAMPLE_RATIO` accept plain decimals only
  (`^[0-9]+(\.[0-9]+)?$`, as the timeouts): `2.5e-1`, `0.2_5`, `+0.5`, `.5` and
  full-width digits now warn and use 1.0 (were accepted by `float()`).

Packaging and Prometheus, task A8 (P14, P17):

- **BREAKING — `/metrics` uses a dedicated `CollectorRegistry`.** The standalone
  listener and `metrics_app()` serve only OTel-produced series: no `process_*`,
  `python_gc_*`, `python_info`, and no metrics the application registered on
  `prometheus_client.REGISTRY` (serve those yourself if you need them). The OTel
  series no longer appear on the global `REGISTRY`. A failed listener bind now
  unregisters the reader.
- The package ships `py.typed` and no longer imports `opentelemetry.*._internal`
  (`TraceBasedExemplarFilter` comes from `opentelemetry.sdk.metrics`); a test
  enforces both.

Lifecycle, task A6 (P12; mirrors Go G1/G2):

- **BREAKING — a second `setup_telemetry()` returns the first resolved options**
  (was: the options passed to it, unresolved), ignoring its argument.
- **Setup is all-or-nothing.** Every signal is built before anything global is
  installed. If building fails (exporter error, `/metrics` port in use, an
  instrumentation error), what was built is shut down and the instrumentors it
  turned on are uninstrumented, the previous propagator and log levels stay, no
  handler is attached, and a later call can retry. Before, a busy port left a
  global TracerProvider installed and the helper half set up.
- **New `shutdown_telemetry(timeout_ms=30000)`**: flushes and shuts down the
  trace, metric and log providers concurrently under one deadline, uninstruments
  what setup instrumented, removes and closes the helper's log handler (restoring
  the log levels it changed) and stops the standalone `/metrics` listener.
  Thread-safe: the first call does the work, and every later or concurrent call
  repeats its result — `None`, or the same `RuntimeError` (joining every error or
  timeout) — until the next successful setup. It is registered with `atexit`
  (errors logged there) and replaces the SDK's per-provider exit hooks.
  **Python skips `atexit` on an unhandled SIGTERM** (`docker stop`, Kubernetes):
  handle SIGTERM in the app or call it from the server's shutdown hook (HOW-TO
  "Shutdown and SIGTERM"; `example/python-process` shows it). The helper
  installs no signal handler.
- **Limitation, Python only:** the OpenTelemetry Python API sets the global
  Tracer/MeterProvider once per process, so a setup after `shutdown_telemetry()`
  re-enables logs and propagators but not traces/metrics (a warning says so, and
  `options.is_signal_enabled("traces"/"metrics")` returns False). Go rebuilds all
  three.
- **BREAKING — mounted `metrics_app()` status codes** (same table as Go's
  `MetricsHandler`): **503** before setup, after a failed setup and after
  shutdown; **200 with an empty body** when Prometheus is off by configuration
  (`OTEL_SDK_DISABLED=true`, metrics disabled, or `OTEL_METRICS_EXPORTER` without
  `prometheus`); the OTel series otherwise. 0.2.0 always answered 200 and served
  the global registry (`process_*`/`python_*` even with no helper metrics), so a
  target scraped before setup or after shutdown now reports `up=0` and can fire
  TargetDown-style alerts — scrape only while the app is serving.
- `reset_telemetry()` (testing) now calls `shutdown_telemetry()`.

Logging, task A5 (P10, P16, design D6):

- **BREAKING — no OTel log handler without a logs exporter.** 0.2.0 always put
  the SDK `LoggingHandler` on root, so with no endpoint (or
  `OTEL_LOGS_EXPORTER=none`) records went nowhere and `logging.basicConfig()`
  did nothing. Now: logs exporter active → the
  `opentelemetry-instrumentation-logging` handler (the SDK one is deprecated) on
  root and on uvicorn's non-propagating `uvicorn`/`uvicorn.error`/`uvicorn.access`
  loggers, each record exported once, kept across `basicConfig`/`dictConfig`/
  `fileConfig` (which otherwise skip or drop it); no exporter → no OTel handler,
  and while the app configures no root handler its records go to stdout as
  single-line JSON (`time`, `level` DEBUG/INFO/WARN/ERROR, `msg`, `logger`, extra
  attributes, `exception`; same shape as Go) at the environment level — a
  console fallback installed as `logging.lastResort`, so a later
  `basicConfig()` simply takes over. `OTEL_LOGS_EXPORTER=otlp,console` → both.
- Helper diagnostics (`staffops_otel_helper.*`, INFO+; that logger is set to INFO when
  left NOTSET) and SDK diagnostics (`opentelemetry.*`, WARNING+) always reach
  stderr, also with a logs exporter active (until the app configures a root
  handler; re-enabled after `dictConfig(disable_existing_loggers=True)`). `opentelemetry.*` records are never exported through OTLP (no
  export-failure feedback loop); `staffops_otel_helper.*` records are also exported.
- A second OpenTelemetry `LoggingHandler` on root (`opentelemetry-instrument`,
  `LoggingInstrumentor().instrument()`) is removed with a warning, so records
  are exported once; set `OTEL_PYTHON_LOG_AUTO_INSTRUMENTATION=false`. It is
  removed before the helper installs its providers.
- **BREAKING — root level.** Set to the environment level (R4: unset/unknown →
  INFO) only when root has no handlers and is at the stdlib default WARNING;
  quieted framework loggers (`urllib3`, `grpc`, …) only when they are NOTSET.
  Shutdown restores what it changed.
- **BREAKING —** `code.file.path`/`code.function.name`/`code.line.number` are no longer added
  by default (0.2.0 always did); set `OTEL_PYTHON_LOG_CODE_ATTRIBUTES=true`
  (upstream variable). Matches Go.
- `set_logger_provider()` is called (once per process), so code using the OTel
  Logs API (`opentelemetry._logs`) exports too.

Health exclusion and instrumentation, task A7-py (R7, P11, P13, design D5):

- **BREAKING — health requests stay in HTTP server metrics.** FastAPI no longer
  gets `excluded_urls`; a sampler wrapping the helper sampler drops SERVER spans
  (no parent or remote parent) whose `url.path`/`http.target` is one of
  `/health /healthz /ready /readyz /live /livez /ping /metrics` (exact,
  case-insensitive, trailing slash/query ignored; 0.2.0: `/ping /health /healthz
  /ready` as regexes, so `/users/ping` was not traced). Children follow under a
  parent-based sampler (not with an explicit `always_on`/`traceidratio`).
  `TelemetryOptions(health_paths=[...])` replaces the HTTP list (`[]` = none).
  User `OTEL_PYTHON_FASTAPI_EXCLUDED_URLS`/`OTEL_PYTHON_EXCLUDED_URLS` keep their
  upstream meaning (span and metric dropped). **Migration:** probes now count in
  `http_server_request_duration_seconds`; SLI/latency queries should exclude
  health routes (`http_route!~"/health|/healthz|/ready.*|/live.*|/ping|/metrics"`).
- **BREAKING — client-side health exclusion is exact.** httpx/requests calls to
  the same health list (incl. `health_paths`) drop the client span and metric
  (upstream `excluded_urls`, anchored patterns merged with the user's
  `OTEL_PYTHON_*_EXCLUDED_URLS`); 0.2.0 matched `/ping` etc. as substrings
  (`/users/ping` dropped) and wrote `OTEL_PYTHON_HTTPX/REQUESTS_EXCLUDED_URLS`
  into the environment — the helper no longer mutates env.
- gRPC servers and clients (sync and aio): the whole `grpc.health.v1.Health`
  service is not traced (native filter). `health_paths` must be ASCII without
  `?`, `#` or `,`. `OTEL_PYTHON_GRPC_EXCLUDED_SERVICES` is folded into
  that filter (upstream would OR it with any filter and re-enable the excluded
  services). Spans a health servicer starts become roots (no server span).
- Removed `otel_helper.tracing.HEALTH_PATHS` / `otel_helper.instrumentation.HEALTH_PATHS`;
  use `staffops_otel_helper.DEFAULT_HEALTH_PATHS`.
- Sync `grpc.server()` / `grpc.insecure_channel()` / `grpc.secure_channel()` are
  instrumented like `grpc.aio` (spans + propagation).
- New `instrument_fastapi(app)` for apps whose `FastAPI` class was imported
  before `setup_telemetry()` (idempotent).

Deprecations and debug marker, task A9 (R8, R9, D8, ADR-006):

- **Deprecated (removed in 1.0), warned once per process** on the `staffops_otel_helper`
  logger, naming the replacement and never the value. Each warns whenever it is
  set, also when a standard variable or a code value wins; behavior is unchanged:
  `SERVICE_NAME` → `OTEL_SERVICE_NAME`; `ENVIRONMENT` →
  `OTEL_RESOURCE_ATTRIBUTES=deployment.environment.name=<value>`;
  `OTEL_HELPER_SAMPLE_RATIO` → `OTEL_TRACES_SAMPLER=parentbased_traceidratio` +
  `OTEL_TRACES_SAMPLER_ARG`; `OTEL_HELPER_DISABLED_SIGNALS` →
  `OTEL_{TRACES,METRICS,LOGS}_EXPORTER=none`; `OTEL_HELPER_EXTRA_INSTRUMENTATION`
  → the explicit `staffops_otel_helper.ext.{sql,redis,aws}.instrument_*()` calls. An empty
  `OTEL_HELPER_EXTRA_INSTRUMENTATION` warns in Python (it still turns the `SQL`
  default off) but not in Go (no effect there): intentional. Schemeless
  http/protobuf endpoints (warned since A3) now warn once per process with Go's
  wording ("schemeless endpoint is deprecated for http/protobuf and will be
  removed in 1.0").
- The implicit `SQL` default is kept (SQLAlchemy is still instrumented globally
  when the `[sql]` extra and SQLAlchemy are installed), but it now logs one
  warning, as do debug-mode-enabled extension instrumentors. **Migration:** call
  `staffops_otel_helper.ext.sql.instrument_sql()` (or `instrument_redis()` / `instrument_aws()`)
  **before** `setup_telemetry()`. Setup then finds the instrumentor active and
  logs nothing.
- **Debug marker on entry spans:** with debug mode on, `debug=true` is set on
  spans with no parent **or a remote parent** (0.2.0: parentless spans only, so
  a service called by an instrumented client never marked its server spans).
  Spans with a local parent are not marked. Debug mode comes from local config
  only (`OTEL_HELPER_DEBUG_LEVEL` / `debug_level`): inbound tracestate or baggage
  never sets the marker, and the helper writes no tracestate.

Unsupported instrumentation versions, task A10 (P18):

- Re-validated 2026-10-28 on contrib 0.63b0 and 0.66b1: with SQLAlchemy 2.1.x
  (2.1.6), `SQLAlchemyInstrumentor` (`sqlalchemy >= 1.0.0, < 2.1.0`) instruments
  nothing. Upstream logs one ERROR record that does not name the helper and,
  on 0.63b0, does not say that nothing was instrumented. SQLAlchemy 2.0.55 works.
  The redis (`redis >= 2.6`) and botocore (`botocore~=1.0`) instrumentors accept
  redis 8.1.0 and botocore 1.43.120 on both legs.
- When an instrumentor (auto-instrumented by `setup_telemetry()`, or through
  `staffops_otel_helper.ext`) refuses an **installed** library version, the helper now
  logs one warning per process naming the instrumentor, the contrib version, the
  installed version and the supported range. A library that is not installed
  stays silent.
- `staffops_otel_helper.ext.instrument_sql()` / `instrument_redis()` / `instrument_aws()`
  now return `True` when the instrumentor is active and `False` when it refused
  (0.2.0: `None`).
- **Pin SQLAlchemy `<2.1` until a contrib release supports 2.1** (none within
  the current `<0.67b0` cap).
- **Database semconv (R10):** the default opt-in now includes `database/dup`,
  so SQLAlchemy spans carry `db.system.name` **and** `db.system` (0.2.0:
  `db.system` only), matching Go's `ext/otelsql`. Verified on contrib 0.63b0 and
  0.66b1 with SQLAlchemy 2.0.55. A user value wins (`database` → new keys only).
  **Known gap:** contrib copies the dialect name unmapped (SQL Server → `mssql`;
  Go → `microsoft.sql_server`).

### Changed

- **Node.js: `@staffops/otel-helper-kafka` (new opt-in package, task MX9,
  2026-12-12; specs/messaging-instrumentation).** `kafkaInstrumentation()` for
  `kafkajs` 2.0-2.2 (tests and parity on 2.2.4; the install check in CI also
  patches 2.0.0 and 2.1.0), the package's own `InstrumentationBase` (contrib
  `instrumentation-kafkajs` is not used). Scope `StaffOps.OtelHelper.Kafka`,
  schema URL 1.45.0, semantic conventions v1.45 keys only.
  - One PRODUCER span per `producer.send()` / `sendBatch()` (transactions
    included), ended when the promise settles: `send {topic}`,
    `server.address` / `server.port` = the first configured broker (the
    `Kafka` class is replaced by a subclass that records `brokers` and
    `clientId`), `messaging.client.id`, partition and offset after the ack,
    `kafka.message.tombstone`. A call of several messages is one span with
    `messaging.batch.message_count` (Go, Python and .NET: one span per
    record); several topics give `send` without a destination.
  - One CONSUMER span per message given to an `eachMessage` handler
    (automatic) or to `withProcessSpan(payload, fn, { consumer, linkOnly, links })`
    (`eachBatch` handlers), from the handler's start until it settles: child
    of the creation context and linked to it (link-only option), the ambient
    span linked when different; `messaging.consumer.group.name`, partition,
    offset; the handler runs with the extracted baggage. A wrapper inside the
    automatic span of the same message reuses it. The automatic span starts
    from the root context: a span or baggage active where `consumer.run()` was
    called is not linked, not a parent and not seen by the handler.
    `withProcessSpan()` throws a `TypeError` for a payload that is not an object.
  - Headers: the global propagator writes into a copy of each message and of
    its headers (owned keys replaced, others kept); a repeated header is read
    by its last value.
  - `storeContext()`, `withOutbox(stored, fn)` (send span a child of the stored
    context, relay link, stored baggage; an invalid map writes one line per
    reason at once, then at most one every five minutes with a count) and
    `withSendLinks(links, fn)`.
  - Failures: a send ends ERROR with `error.type` = the Kafka protocol name of
    the kafkajs protocol error found through `.cause` (`MESSAGE_TOO_LARGE`; the
    franz-go `kerr` names, as Go and Python), else the D15 type; no record. A
    handler failure ends ERROR with its D15 type and writes one ERROR record
    (message, type, stack, messaging keys) in the span's context; an
    `AbortError` stays Unset.
  - The four messaging metrics (`messaging.client.operation.duration`,
    `messaging.client.sent.messages`, `messaging.client.consumed.messages`,
    `messaging.process.duration`), sampled or not, never with partition,
    offset, key or header values; no exemplars in Node.js.
  - Options: `recordMessageKey` (`kafka.message.key`, 256 code points, spans
    only), `linkOnly`, `destinationTemplate(topic)`. Invalid values throw.
  - `setup()` refuses contrib `instrumentation-kafkajs` next to the package; a
    kafkajs method wrapped by another instrumentation is left alone with one
    diagnostics line; another kafkajs version gets one line and no patch; a
    context that suppresses tracing passes through untraced. Create the
    instrumentation (or call `setup()`) before requiring `kafkajs`.
  - The 16 `kafka_message` parity cases pass for Node.js; the package's broker
    tests run against the CI Kafka service.
- **Node.js: `@staffops/otel-helper-rabbitmq` (new opt-in package, task MX10,
  2026-12-12; specs/messaging-instrumentation).** `rabbitmqInstrumentation()`
  for `amqplib` 2.2.1-2.4 (promise and callback APIs; the floor is 2.2.1
  because before it `waitForConfirms()` resolved as a success after a close
  once every publish had a callback, which the package always gives), through the package's
  own `InstrumentationBase`; contrib `instrumentation-amqplib` is not used and
  `setup()` refuses it next to the package. Scope
  `StaffOps.OtelHelper.RabbitMQ`, schema URL 1.45.0, semconv v1.45 keys only.
  - PRODUCER `publish {exchange | amq.default | template}` for every
    `publish` / `sendToQueue`; a confirm channel's span ends at the broker's
    confirm (nack `broker-nack`, a confirm lost to a close the close reason:
    `not-found`, `connection-forced`, `channel-error`). No confirm timeout in
    Node.js: the span stays open until the ack, nack or close. Injection into a copy
    of `options.headers`. `server.address` / `server.port` are the host and
    port given to `connect()`.
  - CONSUMER `process {queue}` around every `consume` callback, ended when it
    returns, throws or its promise settles; child of the creation context and
    linked to it (`linkOnly` option). `withProcessSpan()` for `get()` results
    and handed-on deliveries. Anonymous / temporary queues (`assertQueue('')`,
    `exclusive`, `autoDelete`) give plain `process`.
  - Handler failures end ERROR with the D15 `error.type` and one record in the
    span's context; `AbortError` stays Unset. `nack` / `reject` / `nackAll`
    set `otelhelper.messaging.settlement` / `requeue`, never the status.
  - The four messaging metrics (template else exchange; no exemplars),
    `storeContext()` / `withOutbox()`, `withSendLinks()`,
    `withSendTemplate()`, and `registerQueueDepth()` (the gauge
    `otelhelper.rabbitmq.queue.messages` via `checkQueue`). In Node.js the
    gauge's last value stays exported after a queue stops being read (the
    SDK's cumulative temporality; Go drops it).
  - Another amqplib version gets one diagnostics line and nothing is patched.
    A publish under `suppressTracing()` is not traced. Known difference: a
    `Basic.Return` (312 `no-route`) is not mapped in Node.js, as in Go
    (Python maps it). `withProcessSpan()` returns a native `Promise` for a
    thenable result.
  - Parity: the 18 Node.js `amqp_message` cases are `pass`. Tests run on
    amqplib 2.4.4; the install test checks the patch points on 2.2.1.
- **Node.js: `@staffops/otel-helper-rabbitmq` maps a returned mandatory message (messaging task MX22, owner
  ruling 2026-12-16).** On confirm channels, a mandatory publish the broker returns ends its send span ERROR with
  `no-route` (312), `no-consumers` (313), else `_OTHER`, as the other languages. One `'return'` listener is added per
  confirm channel that publishes a mandatory message (the application's own listeners still get every return); the
  return is matched by the `traceparent` span id. A plain channel's send still ends at the write. Supersedes the
  earlier note that `Basic.Return` is not mapped in Node.js.
- **Node.js: `@staffops/otel-helper-mongo` (new opt-in package, task MT6,
  2026-12-10; specs/mongodb-instrumentation).** `mongoInstrumentation()` for
  the `mongodb` driver 7.0-7.10.
  - One CLIENT span per API call, retries included; one span per bulk,
    client bulk and retried commit; `getMore` sibling spans with
    `db.mongodb.cursor_id` and a link; no spans for `killCursors` /
    `endSessions`. Scope `StaffOps.OtelHelper.Mongo`.
  - `server.address` is the configured address (host names lower-cased),
    `network.peer.*` the last attempt's server. Retried attempts become
    `otelhelper.db.attempt_failed` events, read from the driver's
    `Connection.prototype.command`; the client's `monitorCommands` setting is
    left as the application set it (owner ruling 2026-12-10).
  - Failures end ERROR with the server code in `db.response.status_code` /
    `error.type` (lowest-index write error first) and one record with server
    text only (none for sensitive commands); cancellation and swallowed
    aborts stay Unset.
  - `db.client.operation.duration` (no exemplars) and the `metricTarget`
    option. Another driver version gets one diagnostics line and nothing is
    patched. Require `mongodb` after `mongoInstrumentation()`.
  - Core: `internal/db` gains `framedStack` / `emitScopedFailureRecord`,
    `internal/contrib` gains `MONGO_SCOPE`.
  - `network.peer.*` (spans and attempt events) is the server as the driver's
    topology names it (member host and port), never the socket's IP, as in
    the other languages (owner ruling 2026-12-11, k8s01 run mt7a).
  - Migration from contrib `instrumentation-mongodb`: spans per call, not per
    command; scope and names differ; `setup()` refuses both together.
- **Node.js: `setup({ disabledTracers })` (specs/scope-filter, A65, task
  SFT6, 2026-12-10).**
  - A list of tracer-name patterns (the `disabledMetrics` glob,
    case-sensitive, code only). A tracer whose name matches records and
    exports nothing; its spans carry the parent's span context, so spans
    started under them, an injected `traceparent` and log records keep the
    original parent. Kiota example: `disabledTracers: ['@microsoft/kiota-*']`.
  - `StaffOps.OtelHelper.*` scopes are never disabled (warned). Traces only.
    It has no effect while the global TracerProvider is not the helper's
    (warned). One INFO line `disabled tracers: ...` per setup.
  - Explicit failure APIs keep writing their record with the parent's ids. A
    server failure under a listed HTTP, express or gRPC scope keeps its one
    record (owner rulings 2026-12-10).
  - Unlike Python, a setup after `shutdown()` applies its own list.
  - Kiota for Node.js uses three tracer names: `@microsoft/kiota-abstractions`,
    `@microsoft/kiota-http-fetchlibrary`, `@microsoft/kiota-authentication-azure`.
  - Listing the http or gRPC server scope also stops health requests from
    being filtered for spans started under them (they become roots).
  - Migration: a pattern on an opt-in package's former upstream scope name
    (`@opentelemetry/instrumentation-pg`, `-mysql2`, `-redis`, `-ioredis`,
    `-aws-sdk`) has no effect on that package.
- **Node.js: HTTP, gRPC and framework exception detail goes to a correlated
  log (task A37, ADR-014 decision 4; contract design D15, amendment
  2026-11-19).** `bindProviders` hands instrumentation-http, -undici,
  -express and -grpc a forwarding TracerProvider (core
  `internal/exception-detail`) whose spans — recording or not — keep status
  ERROR without a description, an `exception` event with `exception.type`
  only (at most one per error object), and never get `grpc.error_message`.
  **Server spans** (http SERVER, every express span, grpc SERVER) write one
  ERROR record per span on the helper's log channel (logger `otel-helper`:
  OTLP, else a stdout JSON line with `trace_id` / `span_id`) at `end()`,
  sampled or not: the first recorded error's `message`, `withSpan` type rule
  and `stack`; without an error object (instrumentation-grpc) the dropped
  description or `grpc.error_message` as body, `grpc.error_name` as type, no
  stack; plus `error.type` and the span's `http.*` / `rpc.*` attributes;
  none for a cancellation (`AbortError`, gRPC `CANCELLED`). **Client spans**
  (http CLIENT, undici, grpc CLIENT): type-only event, no description, no
  record. A Node.js gRPC server error with `NOT_FOUND` (Unset span) writes a
  record too: its text was on the span before. Logs can now carry
  request-derived error text: treat the log pipeline as sensitive. Tests:
  core `test/exception-detail.test.cjs`.

- **Node.js: A37 review round (2026-11-19).** A server record is written
  only for a **failed** server span (ruling R1): http SERVER and express —
  the span was set ERROR, and express skips an error carrying an integer
  `status` / `statusCode` in 400–499 (`http-errors` style 404s); grpc
  SERVER — the code is one of the six server-error codes, or the handler
  failed without a code. Correction to the entry above: a gRPC `NOT_FOUND`
  answer **no longer** writes a record. `error.type` on the record no longer
  depends on sampling (ruling R2): HTTP the response status, `500` when none
  is known; gRPC the D16 code name, `UNKNOWN` without a code; numeric
  attributes keep their type (`emitFailureRecord` accepts numbers and
  booleans). A swallowed internal error is reported once per process on the
  diagnostics channel, by type only; `seen` / `failure` are cleared at
  `end()`; a cancellation also suppresses a description-only record. Tests:
  core `test/exception-detail.test.cjs`.

- **Node.js: A37 re-review (2026-11-19, review N6).** The record's HTTP
  `error.type` is the 5xx status when known, else the span's `error.type`
  (an http SERVER listener failure: the error's `name`), else the error's
  type — the entry above said `500` when none is known.

- **Node.js: SQL exception detail goes to a correlated log (task A36,
  ADR-014; design D1 row "DB error text in exception events", amendment
  2026-11-18).** `@staffops/otel-helper-sql`: pg's `exception` event (a
  sanitized `PostgreSQL error of type '<name>' occurred (code: <code>)`
  message, no type) now carries only `exception.type` = that name (pg's
  `DatabaseError.name`, `error` for a server error); mysql2 still records
  none. At a failed span's first `setStatus(ERROR)` one ERROR record goes to
  the helper's log channel (logger `otel-helper`: OTLP, else a stdout JSON
  line with `trace_id` / `span_id`) in the span's context, sampled or not:
  mysql2 callback/promise/`execute` — the held error's `message`, `withSpan`
  type rule (`Error`) and `stack`; pg and the mysql2 streaming form — the
  status message (`err.message`) without a stack trace (instrumentation-pg
  0.77 hands the span no error object). Core `internal/db` gains the options
  `exceptionRecords`, `exceptionType` and `pendingError` (off for `-redis`
  and `-aws`, which are unchanged); core `internal/failure` exports
  `exceptionRecord`. Logs can now carry the database's error text: treat the
  log pipeline as sensitive. Tests: core `test/db.test.cjs` (A36 cases),
  `-sql` `test/db.test.cjs` against PostgreSQL 17 and MySQL 8.4,
  `test/sql.test.cjs` seams.

- **Node.js: A36 review round (2026-11-19).** The `-sql` record carries
  `db.system.name`, `db.response.status_code` and `error.type` (from the
  span-start attributes and the computed code, so also for an unsampled
  span); pg's `exception.type` `error` (pg-protocol's message name) is
  reported as `DatabaseError`; mysql2 stacks hold no application frame
  (documented). Severity stays ERROR (ADR-014 Deviation). Redis moves to task
  A52, `-aws` to A53.

- **Node.js: OTLP redirects reported (task A31, design D1 row "OTLP export
  redirects"; 2026-11-18).** The OTLP/HTTP transport never followed a `3xx`
  (plain `http`/`https`), but the failed export wrote no helper line. The
  helper now wraps each OTLP/HTTP exporter's `export` and, when the result is
  an `OTLPExporterError` with a `3xx` code, writes one ERROR per process,
  signal and status code on the diagnostics sink: `otelhelper: the OTLP
  endpoint for traces answered HTTP 307 (a redirect); redirects are not
  followed, so these traces are not exported: configure the final endpoint
  URL signal=traces status=307`, never the `Location` value. gRPC writes no
  helper line yet (task A51). Parity case `export.http_redirect_refused_warned`:
  `xfail:A31` → `pass`.
  *A31 review round (2026-11-18, design amendment (11)):* the raw `3xx`
  response body, where redirectors often repeat the `Location`, no longer
  reaches callers: the wrapper replaces the export error's `data` with
  `<response body omitted: N characters>` before the processor,
  `shutdown()`'s `AggregateError` or a logger sees it.
- **Parity: gRPC redirect case (task A51, 2026-11-18).** fakeotlp answers a
  gRPC request carrying `x-parity-grpc-redirect: <3xx>` with that HTTP/2
  `:status` and a token-carrying `Location`. New case
  `export.grpc_redirect_status_warned` (395 cases): .NET `pass`; Go, Python and
  Node.js `xfail:A51` (they fail the export but write no helper line).

- **Go, Python, Node.js: one failure rule for application spans (task A45,
  [ADR-016](https://github.com/StaffOps/otel-libs/blob/main/specs/decisions/ADR-016-application-span-failure-status.md),
  requirement R11, design D15; .NET follows later, it is parked).** Owner
  decision 2026-11-17.
  - **New functions:**
    - Go: `otelhelper.WithSpan(ctx, tracer, name, fn, opts...)` and
      `otelhelper.RecordFailure(ctx, err)`.
    - Python: `staffops_otel_helper.traced(name, *, tracer=None, root=False, ...)`,
      a context manager and a decorator for plain and `async def` functions,
      and `record_failure(exc, *, span=None)`.
    - Node.js: `withSpan(name, fn, options)` and `recordFailure(err, span?)`.
  - **On a failure** (an exception, a returned Go error or a Go panic):
    - the span gets status ERROR without a description, and `error.type`;
      no `exception` event is added;
    - one ERROR log record goes in the span's context (same `trace_id` /
      `span_id`), with the message as body and `exception.type`,
      `exception.message` and `exception.stacktrace` (ADR-014). Node.js also
      sets the event name `exception`;
    - every helper span that marks the failure writes its own record in
      its own span context: a failure crossing 3 helper spans gives 3
      records (owner ruling 2026-11-17; a deliberate deviation from the
      semconv advice to record once).
  - **Success, cancellation and Ok:** success leaves the status Unset, and
    the helper never sets Ok. A cancellation (Go `context.Canceled`, Python
    `CancelledError`, Node.js `AbortError`, gRPC `CANCELLED`) stays Unset
    with no record. Timeouts are failures, including a Node.js `AbortError`
    whose `cause` is a `TimeoutError` (Node core APIs given
    `AbortSignal.timeout()`). Node.js `recordFailure(undefined | null)` and
    a non-boolean `root` throw `TypeError`.
  - **`error.type` override per error:** Go `ErrorType() string`, Python
    `__otel_error_type__`, Node.js `Symbol.for('otel.error_type')`. Use it to
    get one value across languages; the defaults are native to each
    language.
  - **Behavior change: Python `start_root_span` and Node.js `startRootSpan`
    follow the same rule.**
    - A failed root span no longer carries the exception message, the stack
      or the `"<name>: <message>"` description; the detail is in the
      correlated log record.
    - Python rejects `record_exception=` and `set_status_on_exception=` with
      `TypeError`.
    - Go `StartRootSpan` is unchanged; use `WithSpan` with
      `trace.WithNewRoot()` for the rule.
  - **Stdout fallback lines carry `trace_id` and `span_id`** right after
    `logger` (Go: after `msg` when there is no logger) for records written
    in a valid span context (contract A23 amendment). An attribute with
    either name is then dropped. The parity case
    `logging.stdout_span_context` now passes in Go, Python and Node.js.
  - **Python:** failure records use the logger
    `staffops_otel_helper.failure`. It is routed as application logs (stdout
    fallback or OTLP, never stderr).
    - Its level does not follow the `staffops_otel_helper` diagnostics
      level: while it has none of its own, the helper sets it to DEBUG at
      the first record. A level set on the failure logger itself applies.
    - Before `setup_telemetry()` its records go to stderr as plain text.
    - A `BaseExceptionGroup` is a cancellation only when all its leaves are.
    - `traced()` raises `TypeError` for a non-`str` name.
    - One `traced(...)` object can be shared by concurrent asyncio tasks and
      threads.
  - **Go:**
    - `WithSpan` ends its span after recovering a panic, so the SDK's `End`
      does not add an exception event with the panic message and stack.
    - `error.type` is the first non-empty `ErrorType()` along the `Unwrap`
      chain, else `semconv.ErrorType` (v1.43.0).
    - A panic with `http.ErrAbortHandler` is a cancellation.
    - A nil tracer uses `GetTracer()`.
    - On stdout the record carries `"logger":"otel-helper"`.
    - slog `With` attributes come before the stdout `trace_id`/`span_id`.
  - Docs: the README and HOW-TO of each language list every documented
    behavior and limit. These include counting failures across layers,
    handled failures, Ok set earlier, reused objects, groups, Go type-name
    buckets, and Go stacks taken at the marking point.
  - Go and Python: the record's `exception.stacktrace` starts at the
    application's frame (2026-11-17, from the demo scorecard after DE12a).
    - Go: the leading helper frames are skipped (`runtime/debug.Stack` and
      the marking path; before, 4 for `RecordFailure` and 5 for `WithSpan`).
      For a returned error the first frame is the caller of `WithSpan` or
      `RecordFailure`. For a panic the stack starts at the runtime
      `panic(...)` frame, then the panic site, in every layer of nested
      `WithSpan` (the inner layers' re-panic frames are skipped too). The
      `goroutine N [running]:` header stays. `debug.Stack` already keeps at
      most 100 frames, but long paths can still make it large: above 12 KiB
      the helper cuts it in the middle, keeping the innermost and outermost
      frames around one `...N frames elided by otel-helper...` line. This
      keeps the record under Loki's 64 KiB structured-metadata limit, and
      keeps the stdout line under containerd's 16 KiB line split.
    - Python: the traceback no longer starts with the helper's scope frame
      (and, for a decorated function, its wrapper). It runs from the frame
      that holds the `with traced(...)` block, or the decorated function, to
      the raise site. The frames are matched by module name. The propagating
      exception's own traceback is not changed.
  - Node.js docs: `exception.stacktrace` is `err.stack`, which V8 cuts at
    `Error.stackTraceLimit` (10 frames by default). Measured: an error created
    synchronously in a `withSpan` callback spends 8 of the 10 on the helper
    and OpenTelemetry frames, leaving the error site and its direct caller.
    An error created after an `await` holds the error site and the callers
    that `await` the `withSpan` result (as `async` frames); a caller that
    chains `.then()` without `await` is missing. Raise the limit with
    `NODE_OPTIONS=--stack-trace-limit=50` (README and HOW-TO §16).

- **Node.js: protocol span error attributes (requirement R12, design D16,
  tasks A44, A46 Node.js part; 2026-11-18; not released).** Only when the span
  ends with status ERROR and has no `error.type`; values already on the span
  are never overwritten and message text never reaches an attribute.
  - `@staffops/otel-helper-sql`: a failed pg span (query, `connect`, callback
    or promise) carries `db.response.status_code` = `error.type` = the
    SQLSTATE read from instrumentation-pg's sanitized exception message
    (`... (code: 23505)`; accepted as `^[0-9A-Z]{5}$` with a digit, so
    `EPIPE`, `ECONNREFUSED` and upstream's `UNKNOWN` give `_OTHER`). A failed
    mysql2 callback, promise or `execute` span carries the server error number
    (`1062`; an integer `errno` 1–65535 outside the client range 2000–2999 with
    a string `sqlState`; a Node system error never counts), read through an
    override of instrumentation-mysql2's private `_patchCallbackQuery` on the
    instance the package builds. Pool queries are covered too. Without that method: `_OTHER` and one WARN
    line, once per process. The mysql2 streaming form (`query(sql)` without a
    callback) stays `_OTHER` (documented). Previously every failed SQL span
    had `error.type=_OTHER`.
  - Core `internal/db`: `dbTracerProvider` gains the `exceptionStatusCode` and
    `pendingStatusCode` hooks (internal entry, not public API); a
    `db.response.status_code` already on a failed `-sql` span is copied into a
    missing `error.type` (`String(value)`, as Python; flag
    `copyPresetStatusCode`, not set by `-redis` or `-aws`).
  - Core gRPC: the status processor that normalizes SERVER spans also writes
    `error.type` = the canonical status code name on CLIENT spans for every
    non-OK code and on SERVER spans that stay ERROR (the six server codes);
    a SERVER span still ERROR without an integer code (a server-stream or
    bidi handler error without one) gives `UNKNOWN`, what grpc-js sends and
    what Go writes; a streaming client error without a code, or a code above
    16, gives `_OTHER`. The
    name table is static (`@grpc/grpc-js` is never required). Previously
    Node.js gRPC spans had no `error.type`.
  - Known gaps, documented: callback-form calls (unary and client-streaming)
    whose handler or client callback fails without a code leave that span
    Unset (instrumentation-grpc 0.300 sets no status); the client still
    receives `UNKNOWN` from the server, and grpc-js client errors always carry
    a code, so the client gap is reached only by a local or interceptor
    error. Server-stream and bidi handler errors without a code are SERVER
    ERROR + `UNKNOWN`.
  - Tests: `otel-helper/test/db.test.cjs`, `instrumentation.test.cjs` (fake
    spans and a real in-process grpc-js server), `otel-helper-sql/test/sql.test.cjs`
    (code tables, the two seam tests, the real instrumentations on stub
    drivers), `wire.test.cjs` (real pg and mysql2 against an in-process
    PostgreSQL wire stub and mysql2's own `createServer()`, every CI run),
    `otel-helper-redis/test/redis.test.cjs` (A26 unchanged) and `db.test.cjs` (real PostgreSQL and MySQL; run on the test
    cluster). The two seams are on the Node.js SDK-bump checklist of the
    `release` skill.

- **Node.js: a process that ends on its own now flushes its telemetry (Phase
  B, B12 fix round, 2026-11-03; not released).** The first successful
  `setup()` of the main thread registers one `process.once('beforeExit')`
  listener that calls `shutdown()` when the app has not. The natural exit then
  **waits for the flush**: up to the export timeout per signal
  (`OTEL_EXPORTER_OTLP_TIMEOUT`, 10 s by default) when the Collector is
  unreachable, bounded by the 30 s `shutdown()` deadline; call
  `await shutdown(5000)` yourself to bound it (the listener then does
  nothing). There is no opt-out. `process.exit()` and signals skip it:
  `await shutdown()` before `process.exit()` and keep the SIGTERM handler.
  Telemetry your own `beforeExit` listener emits may be dropped; a worker
  thread is not flushed when it ends (design D-JS10, `nodejs/HOW-TO.md` §4).
- **Go docs: the `CLIENT MAINT_NOTIFICATIONS` ERROR span.** On Redis < 8 it is
  recorded on the **first connection of each client**, in the trace of the
  request that opened it — not harmless; `go/HOW-TO.md` §12 shows the
  `ModeDisabled` fix.

- **BREAKING — Go: dependency floor raised to Go 1.26 (0.3.0 task A2, ADR-005).**
  `go.mod` is `go 1.26.0`; otel / sdk / trace / metric / log / sdk/log and the
  OTLP trace + metric exporters v1.47.0 (logs API now stable), OTLP log
  exporters v0.23.0, `exporters/prometheus` v0.69.0, contrib `otelhttp` /
  `otelgrpc` / `runtime` v0.72.0, `otelslog` v0.21.0, gRPC v1.83.2,
  `golang.org/x/net` v0.62.0 (GO-2026-6611/-6612/-6617/-6860/-6866); `ext/otelredis` go-redis v9.7.3 (GO-2025-3540). The `ext/*` modules
  (contrib `otelaws` v0.72.0) and examples follow. CI tests Go 1.26.x and
  1.27.x and runs `govulncheck`.
- **Go: `NewHTTPHandler`'s `operation` argument is ignored** (kept for source
  compatibility): spans are named after the route (table above).
- **Python: lockstep dependency bounds (design D9.a).** api / sdk / OTLP
  exporters `>=1.42,<1.46`; every contrib package (core and the `aws` /
  `redis` / `sql` extras) `>=0.63b0,<0.67b0`. Contrib betas pin
  semconv/instrumentation exactly, which couples them to one SDK minor, so
  unbounded ranges pulled in untested SDKs. New core dependency
  `opentelemetry-instrumentation-logging` (same bounds; Apache-2.0), the log
  handler since A5.
- **Go examples:** Dockerfiles build with context `go/` (the old per-example
  context could not see the `replace ../../` helper source) and run as
  uid 65534.

### Removed

- **BREAKING — Go: `UnaryServerInterceptor`, `StreamServerInterceptor`,
  `UnaryClientInterceptor`, `StreamClientInterceptor`** (otelgrpc removed
  interceptors in v0.61.0). Use the stats-handler API:
  `grpc.NewServer(otelhelper.GRPCServerOption())`,
  `grpc.NewClient(target, otelhelper.GRPCDialOption())`; `GRPCServerHandler()`
  / `GRPCClientHandler()` return the `stats.Handler` itself.
- **The per-language example apps (api, backend, process) are removed
  (demo task DE12, 2026-11-30).** The four-language demo replaces them:
  `go/demo`, `python/demo`, `nodejs/demo` and `dotnet/demo`, checked on k8s01
  by `verify.py demo`. That check requires the HTTP → gRPC → PostgreSQL trace
  and both service-graph edges in every language. The removed examples
  checked only one Go edge. The last tree with the examples is
  `soak/kshut-20261126c`; to read a removed file, run
  `git show soak/kshut-20261126c:<path>`. This includes the .NET Istio
  gRPC scheme rewrite, `dotnet/example/envoyfilter-grpc-scheme-rewrite-dev.yaml`.
  - **Kept:** the custom-signals examples and the example README/EXAMPLES
    files.
  - **Removed:** `testing/k8s/build-examples.sh` and
    `testing/k8s/examples/examples.sh`, and `verify.py examples`.
  - **Python e2e:** runs `testing/k8s/images/python-smoke.py` (one span,
    one metric, one log record), like the Go, Node.js and .NET smoke
    programs.
  - **.NET Prometheus scrape check:** uses `dotnet-smoke` with `SMOKE_HOLD=1`.
  - **CI:**
    - the Go example modules leave the build, vet and govulncheck loops;
    - `example-images` builds only the .NET and Node.js custom-signals
      `Dockerfile.demo`;
    - `build-lib` now installs the Python wheel in a clean venv and runs the
      smoke program, which the removed example images used to do.
  - **Node.js:** `nodejs/ci/version.mjs check` also checks the four
    `@staffops/*` pins of `nodejs/demo`. `set` and `examples` do not rewrite
    `demo/`.
  - **.NET:** the solution loses the three example projects.
  - **Python:** the sdist no longer carries `example/python-*`.
  - Committing this moves the default demo tag. Until the demo images are
    rebuilt, pass `TAG=7080d19` to `demo.sh`.

### Fixed

- **Go, Python, Node.js: an OTLP/gRPC redirect writes the helper's line (task
  A51, 2026-12-09).** An export answered with an HTTP/2 `3xx` now writes the
  redirect ERROR (`… redirects are not followed … signal=<signal>
  status=<code>`), once per process, signal and status, as .NET does. The export
  fails as before and the `Location` is never printed. **Go:** the response body
  grpc-go appends to a non-gRPC status (`\ndata: "…"`, up to 1 KiB, where
  redirectors repeat the `Location` with its user info and token) is now
  replaced by `<response body omitted: N bytes>` in SDK errors, for any non-gRPC
  answer. Parity case `export.grpc_redirect_status_warned` passes in all four
  languages.
- **All languages: contained helper failures are loud (task A70, 2026-12-09;
  principle 8).** A failure of the helper's own code that it contains and that
  costs telemetry now writes one WARNING per process, site and exception type,
  naming what is missing and the type only, at most 128 pairs per process.
  - **Go:** keys on the full type name; the handler-panic and failure-record
    lines are keyed by type and carry `error_type` instead of the error text.
  - **Node.js:** the logging emit and flush lines carry `error_type` and no
    longer the error's text.
  - **.NET:** a failed SDK diagnostic forward is reported (WARN); a stdout JSON
    logger that turns itself off is reported at ERROR, through the process sink
    when the container's is gone.
  - **Python, Node.js: a failed URL redaction fails closed.** The query is
    written as `REDACTED` (`url.full` keeps scheme, host, port and path), and
    free text whose redaction failed becomes `REDACTED`.
- **Python: a row value rejected by an asyncmy 0.3.0 converter stays out of
  telemetry (2026-12-09).** asyncmy 0.3.0, released that day, converts rows in
  new compiled parsers, which the row-value rule did not know, so a value that
  a converter rejected was written into the failure record. They are now
  covered; asyncmy 0.2.x is unchanged.
- **Python: URL redaction in error texts takes linear time (2026-12-08).** A
  status description, exception message or stacktrace with many `?` and no
  `=` took quadratic time in `redact_text` (60 kB: more than 10 seconds). The
  output is the same.
- **Node.js: disabled traces are a no-op tracer (task A35, contract design D1
  row "Propagation with traces off", 2026-11-18).** With
  `OTEL_HELPER_DISABLED_SIGNALS=traces` (or `setup({ disabledSignals:
  ['traces'] })`) a root span still got a valid, sampled context and its
  `traceparent` was injected downstream. The helper's global TracerProvider
  now has no SDK delegate while traces are disabled (Go installs a no-op
  provider, Python leaves the API default): a root carries no trace context (only `baggage`
  is injected), an inbound context is passed on unchanged (same
  `traceparent` and `tracestate`), no span reaches a span processor, and the
  helper's span-id lookup for log records (`spanIds`, used for the stdout
  `trace_id`/`span_id`) finds ids only under an inbound context, where they
  point at the caller's span. `OTEL_TRACES_EXPORTER=none` is unchanged:
  the SDK provider stays without an exporter, roots are sampled by the
  resolved sampler and their context is injected. A foreign TracerProvider is
  kept (and `traces` listed in `inactiveSignals`) as before; under
  `replaceGlobals` it is replaced by the no-op forwarder. A later `setup()`
  with traces enabled gives the forwarder its SDK provider back. Parity case
  `propagation.traces_disabled_root_no_traceparent`: Node.js `xfail:A35` →
  `pass`.
- **Node.js: an opt-in factory with OTLP over gRPC no longer turns off the
  core http, express and gRPC spans (task A39, found by the demo, 2026-11-16).**
  With `redisInstrumentation()`, `sqlInstrumentation()` (or any
  instrumentation built before `setup()`) in `setup({ instrumentations })` and
  a signal exported over gRPC, the `node:http`, express and `@grpc/grpc-js`
  instrumentations recorded nothing: the factory's instrumentation installs
  `@opentelemetry/instrumentation`'s shared require-in-the-middle hook, which
  caches every module it loads, and the gRPC exporters loaded `@grpc/grpc-js`
  (and the `http` it requires) before the core instrumentations had registered
  their hooks, so those modules were never patched. `setup()` now builds the
  core instrumentations before the exporters (they are still enabled after the
  providers are registered), so a failed instrumentation build is now reported
  before the exporters are built. Over `http/protobuf`, and without a factory,
  spans were already recorded. Still unpatched for the same reason, and not
  reported: a module the app itself loads between building an instrumentation
  and calling `setup()`, `require('@staffops/otel-helper')` included — require
  the helper first and build the factory inside the `setup()` call, as the
  HOW-TO shows (Node design D-JS1, amendment of 2026-11-16). When this leaves
  `node:http` uninstrumented, the first `setup()` now says so once on stderr
  (`otelhelper: node:http is not instrumented: it was loaded after an
  instrumentation was built and before setup(), …`); express and grpc-js
  loaded in that window keep only the "loaded before setup()" line. The
  structural fix is task A41. A `setup()` retried after a failed one no longer
  reports `@grpc/grpc-js` as "loaded before setup()" when the failed attempt's
  gRPC exporters loaded it.

- **Node.js: an opt-in factory called before express or grpc-js are loaded
  no longer leaves them uninstrumented (task A41, Node design D-JS1,
  amendment of 2026-11-19).** The first call of `sqlInstrumentation()`,
  `redisInstrumentation()` or `awsInstrumentation()` now builds the core
  instrumentations (http, fetch, express, gRPC), disabled, before its own, so
  express and `@grpc/grpc-js` loaded between the factory call and `setup()`
  are patched by `setup()`; `node:http` is loaded by that first call before
  any require hook exists, so it is patched too: the factory can be called
  anywhere before `setup()`, even before `require('@staffops/otel-helper')`.
  Requiring an opt-in package builds nothing and stays light (the core's
  setup module is loaded on the first factory call), nor does a factory under
  another `@opentelemetry/api` version's registry or in an inactive copy of
  the helper; under `OTEL_SDK_DISABLED=true` they are built but never
  enabled. The factory tries the build once, silently; if it fails,
  `setup()` builds again and reports. Still unfixable by the helper: an
  instrumentation the app constructs itself before the helper's exist. For
  that order the first `setup()` now reports each module it really left
  unpatched, once per process (one copy per package): `node:http`,
  `node:https`, express or `@grpc/grpc-js` — `otelhelper: <module> is not
  instrumented: it was loaded after another instrumentation was built and
  before the helper's own, so <what is lost> — require @staffops/otel-helper
  first and build your own instrumentations inside the setup() call
  (setup({ instrumentations: [new MyInstrumentation()] })), before the app
  loads module=<module>`. This line replaces the A39 `node:http is not
  instrumented: it was loaded after an instrumentation was built and before
  setup(), …` text, and express and grpc-js get it instead of the "loaded
  before setup()" line, which promised a patch that never happened. A copy
  without a `package.json` version is not mistaken for an unpatched one; when
  the detection cannot run, one debug line says `unpatched-module detection
  unavailable`. The "loaded before setup()" set is now taken when the first
  instrumenting `setup()` starts, not when the core instrumentations are
  built.

- **Python: `OTEL_PROPAGATORS=none` failed every server request (task A34,
  owner decision 2026-11-10 to fix ahead of the queue).** The helper installed
  an empty `CompositePropagator`, whose `extract()` returns the `context`
  argument, `None` when the caller passes none. The ASGI (FastAPI)
  instrumentation attached that `None` and the SDK then raised
  `AttributeError: 'NoneType' object has no attribute 'get'`, so every request
  answered 500, with or without headers, also with `OTEL_TRACES_EXPORTER=none`
  and with traces disabled through `OTEL_HELPER_DISABLED_SIGNALS=traces`
  (measured on the unfixed code). `OTEL_SDK_DISABLED=true` installs no
  instrumentation and is believed unaffected (not measured). The helper's
  propagator (`HelperCompositePropagator`) now always returns a `Context` from
  `extract()`: the passed one, or a fresh empty `Context` when none is given.
  Under `none` a server starts a new trace, inbound `traceparent` and `baggage`
  are ignored, and nothing is injected. Callers that pass `extract(carrier)`
  as a span parent (Celery/Kafka consumers, gRPC servers, custom code) now
  start a new root under `none` instead of continuing the current context.
  `tracecontext`-only, `baggage`-only and lists with skipped tokens were not
  affected. WSGI servers attach the extracted context the same way and are
  covered by the same fix (inferred; no WSGI test, Flask is not a test
  dependency). **Affected release: `0.3.0rc3`** (earlier release candidates
  not checked). Workaround on `0.3.0rc3`: leave `OTEL_PROPAGATORS` unset or set
  `tracecontext` / `baggage` instead of `none`. Tests:
  `tests/test_a34_propagators_none.py`; the test suite's global textmap is now
  reset around each test. Parity case
  `propagation.none_server_ignores_inbound_traceparent` passes for Python.
- **Python: a client key without a client certificate (or the reverse, or an
  unreadable one) aborted the process** in grpc's C core
  (`grpc_tls_certificate_distributor.cc` CHECK, SIGABRT). The helper now
  validates the pair first; an incomplete or rejected pair warns and the
  signal uses server authentication (task A18).
- **Python: an export batch size above the queue size failed setup**
  (`OTEL_BSP_MAX_EXPORT_BATCH_SIZE` > `OTEL_BSP_MAX_QUEUE_SIZE`, or the
  `OTEL_BLRP_*` pair: the SDK raised `ValueError`). The helper now warns
  naming both variables and passes the queue size (task A18).
- **Python: `-bin` gRPC header keys and non-ASCII header values failed every
  export**; the former are now sent as bytes, the latter skipped with a
  warning (A18).
- **Security — Go: OTLP/gRPC logs ignored `OTEL_EXPORTER_OTLP_CERTIFICATE`
  under `OTEL_EXPORTER_OTLP_INSECURE=true` and were sent in plaintext**
  (otlploggrpc v0.7.0). v0.23.0 uses TLS with the env CA, as traces and
  metrics already did.
- **Go: IPv6 literal collector endpoints.** `http://[::1]:4318` became
  `::1:4318`, which the v1.47 OTLP/HTTP exporters reject at setup and OTLP/gRPC
  could not dial; the host is now re-bracketed (`[::1]:4318`).
- **Go: `StartRootSpan` with traces disabled injected the inbound context**
  (task A49, design D1 row "Propagation with traces off", 2026-11-19). The Go
  no-op tracer ignores `trace.WithNewRoot()` and returns the parent span of
  `ctx`, so with `OTEL_HELPER_DISABLED_SIGNALS=traces` a worker root started
  from a consumed message's context sent that message's `traceparent` and
  `tracestate` on, where Python and Node.js roots carry no context.
  `StartRootSpan`, and `WithSpan` with `trace.WithNewRoot()`, now clear the
  span context of `ctx` before starting the span (baggage is kept); with an SDK
  provider nothing changes. A plain child still passes an inbound context on
  unchanged. Tests: `go/a48_a49_test.go`.

### Examples and documentation

- **New custom-signals examples:** `go/example/go-custom-signals` and
  `python/example/python-custom-signals` create the same telemetry side by
  side — a batch root span with one child span per order, a named error type
  recorded on the failing span, the four metric instruments (`order.processed`,
  `order.duration`, `order.active`, `order.queue.depth`) with `order.type` /
  `error.type` / `queue.name` attributes, and logs correlated with the active
  span. Both run against a Collector or, with no endpoint, on the stdout
  fallback; their READMEs record the output.
- **New `go/TESTS.md`** (and its MkDocs page): how to run the Go suite, the
  parity fixture and coverage in Docker.
- **go-api:** `uptime_seconds` was always 0 and now reports the process
  uptime; the outbound client span is parented to the `detect.status` span;
  failed spans call `SetStatus(codes.Error, …)` after `RecordError`.
- **Go examples' shutdown budget:** go-api, go-backend and go-process drain
  for at most 4 s and flush for at most 5 s, inside `docker stop`'s default
  10 s grace period (go-api used to allow 10 s + 5 s).
- **go-process:** sets the environment with
  `OTEL_RESOURCE_ATTRIBUTES=deployment.environment.name=…` instead of the
  deprecated `ENVIRONMENT`.
- **python-api:** instruments the app with `instrument_fastapi(app)` (the
  `FastAPI` class is imported before setup) and flushes telemetry (≤ 5 s) in
  the lifespan shutdown.
- **python-backend:** flushes telemetry on SIGTERM and SIGINT (handlers
  registered before `server.start()`; grace 4 s + flush 5 s, inside
  `docker stop`'s 10 s, was 5 s + 10 s), and its histograms use second-based
  bucket boundaries.
- **python-process:** stops on SIGTERM/SIGINT through
  `loop.add_signal_handler` and an `asyncio.Event` instead of `sys.exit` from a
  signal handler, so the workers finish and telemetry is flushed.
- **Example READMEs:** the legacy metric names of the api/backend/process apps
  (`*_total`, `*_ms`, no unit, `process.*`) are marked as kept for the shared
  dashboards, not as a model; build/run commands work from the repo root in
  bash and zsh.
- **Node.js examples run the published helper (task B14, 2026-11-05).**
  `node-api`, `node-backend`, `node-process` and `node-custom-signals` now
  depend on `@staffops/otel-helper` `0.3.0-rc.1` (exact, from npmjs), and
  their lockfiles lock the helper's dependency tree with the registry's
  integrity hashes, so `npm ci` installs the same bytes every time. The
  default `Dockerfile` build installs that; `--build-arg
  HELPER_SOURCE=workspace` builds the core from the local tree and installs
  it over the published one (a commit under development). The CI images
  (`Dockerfile.demo`) keep installing the commit's own tarball, now over the
  locked install. The workspace build creates its `/tarballs` directory
  first: `npm pack --pack-destination` of npm 11 does not, and that build
  failed. `ci/version.mjs set` leaves the examples' pin alone (a version that
  is not published cannot be locked); the new `ci/version.mjs examples
  <version>` moves it after the publish, and `check` rejects a range, a
  drifted lockfile, a missing integrity or any package locked from another
  registry than npmjs. GitHub Packages
  returns `dist.integrity` for `0.3.0-rc.1`, identical to npmjs, so a re-run
  of `publish-nodejs-ghp` skips the packages it already published.

### Internal

- **k8s01 MongoDB probe (MongoDB tasks MT7 / MT9e, 2026-12-11).**
  `testing/k8s/mongo/probe.sh` (a one-member and a three-member replica set,
  one leg at a time, at most two pods), probe Jobs in Go
  (`go/ext/otelmongo/mongotest`, never tagged), Python, Node.js and .NET,
  `testing/k8s/build-mongoprobe.sh` and `verify.py mongo` (design MG-D8:
  span shape and scope, one span per call, attempt events, service-graph
  edges, histogram and exemplars, Loki records and Loki → Tempo). CI builds
  the Go and .NET probes.
- **CI: Go release gate (MongoDB task MT10, 2026-12-11).** On a `go/v*` or
  `go/ext/<module>/v*` tag, `go-test` checks the tag (SemVer, a listed module,
  the `go.mod` path, an ext module's core require equal to its tag version),
  gates the tagged module's coverage at 90 % and its core compatibility; every
  released ext module (`GO_EXT_RELEASED`) now writes a coverage profile
  (blocking for `otelmongo`, a warning for the others). The release skill
  gains the Go release gate rule.
- **MySQL probe on Kubernetes (specs/semconv-v1.45 SM11, 2026-12-10).**
  `testing/k8s/mysql/probe.sh` deploys one MySQL 8.4.11 (pinned by digest,
  data on emptyDir, generated passwords in a file-mounted Secret) and one
  probe Job per client in `dev-otel-libs`. Each Job runs five statements:
  CREATE TABLE, a parameterized INSERT and SELECT, a duplicate-key INSERT
  (1062) and a parameterized syntax error (1064). Clients: Go
  go-sql-driver/mysql through `ext/otelsql` without `interpolateParams`,
  Python PyMySQL, mysqlclient and SQLAlchemy with `pool_pre_ping`, Node.js
  mysql2, .NET MySqlConnector 2.6.2 and 3.0.0. `testing/k8s/build-mysqlprobe.sh`
  builds the images one at a time with a disk guard. `verify.py mysql --run
  <id>` checks span attributes and scope, one DB span per call, failure
  status and codes, correlated ERROR records, one histogram point per
  statement, exemplars and the service-graph database edge, against
  `testing/k8s/mysql/expected.json`.
- Parity: new fixture kind `mongo_command` (specs/mongodb-instrumentation
  MG-D8, tasks MT0/MT3, 2026-12-10): 35 cases, 435 -> 470, strict
  `xfail:MT4`/`MT5`/`MT6`/`MT9c` until each package lands (placeholder drivers
  answer a setup error naming the task). Four validators with schema tests;
  `PARITY_MONGO_URI` / `PARITY_REQUIRE_MONGO` gate; serial runs (one
  `failCommand` failpoint); seven accepted-difference skips (D-NET15,
  D-JS14). The Go core runner validates and skips the kind. CI starts a
  single-member MongoDB 8.0 replica set (`enableTestCommands`) through the
  composite action `.github/actions/mongo` in the Go, Python, Node.js and
  .NET jobs. `tools/trace_matrix.py` checks the `MG` prefix.
- Parity: new fixture kinds `kafka_message` and `amqp_message`
  (specs/messaging-instrumentation MQ-D21, tasks MX0/MX4, 2026-12-12): 34
  cases (16 Kafka, 18 RabbitMQ), 470 -> 504, strict `xfail:MX5`/`MX7`/`MX9`/
  `MX11` (Kafka: Go, Python, Node.js, .NET) and `xfail:MX6`/`MX8`/`MX10`/`MX12`
  (RabbitMQ) until each package lands (placeholder drivers answer a setup
  error naming the task). Go statuses are not evaluated until MX5/MX6 add the
  ext runners (`paritytest.RunBrokerCases`); the Go core runner validates and
  skips both kinds. **From here every language's parity release gate fails
  until its MX package lands: no release tag before then.** Four validators
  with the same schema rows; `PARITY_KAFKA_BOOTSTRAP` / `PARITY_REQUIRE_KAFKA`
  and `PARITY_RABBITMQ_URI` / `PARITY_REQUIRE_RABBITMQ` gates; serial runs.
  CI adds `apache/kafka:4.4.0` (single-node KRaft, 512 MiB heap) and
  `rabbitmq:4.4.1-alpine` service containers to the Go, Python (every leg),
  Node.js and .NET jobs, and a host-side reachability step in the Go job.
  `tools/trace_matrix.py` checks the `MQ` prefix. MX3: the .NET
  OpenTelemetry 1.21.0 line (semconv SM2) is on the branch.
- **k8s01 messaging probe (messaging task MX15, 2026-12-14).**
  `testing/k8s/messaging/probe.sh` runs a single-node Kafka (KRaft, 4.4.0) and a
  RabbitMQ (4.4.1-alpine), both pinned by digest with data on emptyDir. Kafka is
  bootstrapped through a Service whose name differs from its advertised
  listener. RabbitMQ has a throwaway user, vhost and generated password, all
  carrying the MQ18 sentinel.
  Probes run one Job (one pod) at a time, so at most three pods exist:
  - a language leg per language and system, with producer, producer-off
    (`always_off`), consumer and link-only containers, each with its own
    service name;
  - a cross-language ring per system (Go → .NET → Python → Node.js → Go).
  The Go probes are the test-only modules `go/ext/otelkafka/kafkatest` and
  `go/ext/otelrabbitmq/rabbitmqtest` (never tagged); the Python, Node.js and
  .NET probes live under `testing/k8s/messaging/<lang>/`. Also added:
  `testing/k8s/build-messagingprobe.sh`, and `verify.py messaging` with its
  cells against `testing/k8s/messaging/expected.json` (design MQ-D22):
  - send, process, link-only and delayed-consume span shapes;
  - `server.address` = the bootstrap/connection host;
  - acks 0 without an offset;
  - the RPC reply destination;
  - `channel-error` on a closed channel;
  - Loki records by `messaging_system_name` + `error_type`, with a positive
    control and an unsampled (`always_off` producer) control;
  - the four metrics: counts, the 14 bucket bounds, bounded labels;
  - exemplars;
  - service-graph edges per pair;
  - span metrics;
  - the queue-depth gauge against `rabbitmqctl messages_ready`;
  - MQ18 sentinel scans of Tempo, Loki and Prometheus;
  - the ring.
  The gateway's timing settings are recorded. CI builds the Go and .NET probes.
- **Messaging release plumbing (messaging task MX16, 2026-12-16).** The release skill names the new packages: Go
  `ext/otelkafka` and `ext/otelrabbitmq` (tags, core require bump, `check-core.sh`, the always-on coverage gate), the
  eight NuGet and nine npm packages, and the four test-only modules (`mysqltest` and the three probes) to tidy and never tag. It records the pending
  owner step: the npmjs bootstrap of `@staffops/otel-helper-mongo`, `-kafka` and `-rabbitmq` (MT13), without which the
  first `nodejs/v*` publish of those names fails. `nodejs/ci/version.mjs` messages count the tarballs from its package
  list instead of saying "seven". `testing/verify.sh` builds and tests `ext/otelmongo/mongotest`,
  `ext/otelkafka/kafkatest` and `ext/otelrabbitmq/rabbitmqtest`, as CI does.
- **Parity: `amqp.mandatory_return_no_route` (messaging MX22).** A mandatory publish with confirms to the
  never-bound exchange `parity.unbound` (scenario `returned_message`) ends ERROR `no-route` in Go, Python (pika and
  aio-pika with `on_return_raises=True`), Node.js and .NET; 512 cases.
- **Demo backing services for the messaging and MongoDB legs (messaging MX18, 2026-12-16).** `testing/k8s/demo/demo.sh`
  adds `demo-kafka` (apache/kafka 4.4.0, KRaft, one plaintext listener `demo-kafka:9092`, heap 384 MiB, no automatic
  topic creation, short retention), `demo-rabbitmq` (rabbitmq 4.4.1-alpine, user and password from a `rabbitmq.conf`
  in the new Secret `demo-rabbitmq-auth`, mounted 0440; idle schedulers do not busy-wait) and `demo-mongo` (mongo
  8.0.40, single-member replica set `demo` behind a headless Service, initiated by an `rs-init` container; Ready only
  as a writable primary), all pinned by digest, `Recreate`, `emptyDir`. `apply` reuses the backing services only when
  all five of one run and their Secrets exist (else partial state); `apply --all` runs one K-D2 pre-flight for the
  apps plus the services it creates and asks for the owner instead of suggesting a rotation; `DEMO_ENV_FILE` also
  refuses `DEMO_KAFKA_*`, `DEMO_RABBITMQ_*`, `DEMO_MONGO_*`. Backing requests 225 m / 1152 Mi in 5 pods. Measured on
  k8s01 (idle; recorded in MQ-D25 item 9 and MG-D10). Upgrade: `demo.sh delete --all` before the next `apply`.
- **`verify.py demo` checks the messaging and MongoDB legs (messaging MX20, code part, 2026-12-16; the k8s01 run
  is still open).** `b.db_client` and the new `b.mongo_client` select `db_system_name`; new `m.kafka.*` and
  `m.rabbitmq.*` cells: send and process spans with exactly one link and the outbox shape, the nacked process
  span, the four MQ-D14 metrics (error share reported, not gated), exemplars (Node.js n/a), the dead-letter gauge
  (10 after 18 min, else 0–10). One incomplete hop in five examined `ok` traces is tolerated; a wrong span shape
  fails. `e.edges` needs 2.4 messaging edges per `ok` order and 0.8 linked traces per order on each hop;
  `e.edge.db` needs both the PostgreSQL and the MongoDB node; the `ok` trace has 20 items; five backing pods.
  Fixtures `tempo-<lang>-ok-leg.json` are built from the spec until the first recorded run replaces them.
- **Soak tools for the messaging and MongoDB demo legs (messaging MX21, code part, 2026-12-16; the K-cal dry run on
  k8s01 is still open).** Hourly K8a hop check per language (Redis, Kafka, RabbitMQ, MongoDB) from the gateway span
  metrics: every judged hour sends and processes, sends without error equal processes within 2 min at each end; a
  backing-service restart suspends the equality until the hop recovers, within 10 min (a finding in K8a, invalid in
  K-cal, K8b and K-shut); a gateway restart makes the window INVALID. Per-hop coverage gate and drain check; K-cal
  drain per hop with the K8b rate capped by the slowest hop; backing-pod restarts read by the guard across windows;
  `norm_span_name` also normalizes `demo.<lang>.`; `--hops redis,postgres` for runs before the leg.
- **Demo apps get the Kafka, RabbitMQ and MongoDB legs (messaging MX19, MongoDB MT11; code part, 2026-12-16; the
  k8s01 run, the recovery measurement and the MongoDB dashboard panels are still open).** In Go, Python, Node.js and
  .NET the api sends each `ok` order to Kafka and, through the outbox (`demo.outbox.relay`), to RabbitMQ (mandatory
  publish with confirms, returns caught) under one 2 s bound; a failed hop is one WARN "order event not published"
  with the same `error.type` as the helper's send span, and the order is still answered 201. The worker processes
  both, commits each Kafka message, nacks every tenth RabbitMQ message into the dead-letter queue and registers its
  depth gauge. The backend upserts and reads each `ok` order in MongoDB, best effort under 1 s. Both processes
  declare their topology (durable) at start, after a reconnect and after a missing topic or queue; the api is ready
  after its first declaration. Shutdown closes the broker clients with per-call timeouts (channels before
  connections) inside the 15 s pod grace. `demo.sh` passes the broker settings and the RabbitMQ password file to the
  apps and turns off service-link variables on the app pods. Lock files regenerated (Python, Node.js, .NET).
- **Demo dashboards: a MongoDB row (MongoDB MT11, 2026-12-17).** `dashboards/demo/04-db-errors.json` gains operations,
  p95 with exemplars, failures by `error_type`, backend→database edges, error records and a TraceQL table for
  `db_system_name="mongodb"`. Six PostgreSQL panels (`00-start`, `04-db-errors`, `05-exemplars`) were mixing
  MongoDB series and records: they now filter `db_system_name="postgresql"`; the overview's DB p95 is split by
  system. Checked against live k8s01 series; import into Grafana stays the owner's step (DE9).
- **`verify.py demo` closed on k8s01 (messaging MX20, 2026-12-17).** Run mx18c (images `ac417bc`): NA 8 / PASS 92,
  observability score 9.5. The ok-trace fixtures are re-recorded from that run and replace the synthetic ones. Check
  `c` judges only label sets that grew in the window (an SDK series born in a backing-service outage is reported,
  not failed), so a K8a window stays valid after a backing restart.
- **Soak calibration fixes after a failed K-cal (messaging MX21, 2026-12-18).** Run `kcal-mx21-20261217` on k8s01
  qualified no service: an idle demo worker's copy series expires after 30 min, and `soak.py cal` read each cell
  only about 32 min back, so the last `unhandled`/`s00` cell found the worker absent with every sibling at 0. A
  planned service with no series in a cell's read is now checked again from phase A's start; that read only
  tells "present at 0" from absent (the count keeps the cell's own baseline). k6 dropped 6 iterations at
  5 req/s while growing VUs: pre-allocation is now `min(maxVUs, ceil(rate × (2 × p99 + 1)))`, the k6 memory
  request follows it, and the K8b run and K-shut refuse before any write when MemAvailable cannot hold it.
- **Soak calibration re-runs a cell after one blind read (messaging MX21, 2026-12-19).** Run
  `kcal-mx21-20261218b` aborted after 31 min: the VPS that drives the soak stalled for about 3 min under memory
  pressure, a guard read and the copy-gate read timed out, and phase A threw away the whole calibration. A blind
  read still stops the load; a cell that went invalid only through a blind read (with the load known to be gone)
  is now re-run once from scratch after an extra quiesce, at most 3 cells per calibration. Breaches, gaps, k6
  failures, a failed k6 stop and Prometheus error answers still abort at once. `soak-cal.json` keeps the
  discarded attempt; the dry run shows the worst case with re-runs.
- **Demo `demo-mongo` recovers after a node reboot (MG-D10, 2026-12-21).** After the unplanned k8s01 reboot of
  2026-12-18 the pod kept its `emptyDir` data with a new IP, `rs.status()` failed with `InvalidReplicaSetConfig`, and
  `rs-init` crash-looped on `rs.initiate` ("already initialized") until the pod was deleted. `rs-init` now acts on the
  error code: 94 initiates (23 retried), 93 force-reconfigures the one-member set to `demo-mongo:27017`, anything else
  fails the attempt. Not yet reproduced on k8s01.
- **Messaging review fixes, four languages (task MX14, 2026-12-14; two independent observability
  reviews of the Kafka and RabbitMQ packages).** Go and .NET:
  - *Changed (all languages, owner ruling 2026-12-14):*
    - RabbitMQ: a publish to the default exchange now uses the routing key (the target queue) as its destination template.
      The span is named `publish {routing key}` and the routing key is `messaging.destination.template` on the span and
      the two send metrics. A routing key starting with `amq.gen-` or `amq.rabbitmq.reply-to`, and an empty one, keep
      `amq.default`. An application template still wins. Dashboards that grouped default-exchange publishes under
      `amq.default` now see one series per target queue.
  - *Fixed:*
    - Go `ext/otelrabbitmq`, .NET `StaffOps.OtelHelper.RabbitMQ`: the process span of an RPC reply (default exchange,
      routing key = an anonymous or temporary queue) lost `messaging.destination.name`. It now names the routing key
      (`amq.gen-…`), as semconv requires. The routing key is dropped only when it equals the queue part that is emitted.
    - Go `ext/otelrabbitmq`: `Consume(ch, "")` marks its deliveries anonymous (`messaging.destination.anonymous=true`), as
      Python and Node.js do.
    - Go `ext/otelrabbitmq`: `WithDestinationTemplate("")` is an invalid value. `Publish`, `PublishWithDeferredConfirm`,
      `Process` and `Consume` return an error and do nothing else (R8). Before, the empty template was ignored.
    - Go `ext/otelrabbitmq`: the four messaging instruments carry the semconv v1.45 descriptions.
    - Go `ext/otelkafka`: `kafka.offset` is no longer set when the client produces with `acks=0` (`kgo.NoAck`), whose
      offsets franz-go makes up, or when the offset is negative. The partition stays.
    - Go `ext/otelkafka`, `ext/otelmongo`, `ext/otelrabbitmq`: a cancellation is now judged by the core's rule: every leaf
      of the error is `context.Canceled` or a gRPC Canceled status. `errors.Join(ctx.Err(), err)` is now a failure.
      Before, Kafka and MongoDB treated it as a cancellation.
    - Go `ext/otelkafka`: franz-go client errors have stable `error.type` values: `RECORD_TIMEOUT`, `RECORD_RETRIES`,
      `MAX_BUFFERED`, `CLIENT_CLOSED`. Before, they got the Go type `*errors.errorString`.
    - .NET `StaffOps.OtelHelper.Kafka`: a send whose delivery report has a partition and no offset (`acks=0`) keeps
      `messaging.destination.partition.id`. Before, both were dropped.
    - .NET `StaffOps.OtelHelper.RabbitMQ`: the ambient-span link of a process span compares the ambient span with the
      creation context by trace id and span id, not by span id only.
  - *Documentation:*
    - .NET `StaffOps.OtelHelper.RabbitMQ`: the XML docs and the package description warn that `MessageId` and
      `CorrelationId` are exported as `messaging.message.id` and `messaging.message.conversation_id`, so they must not
      hold business identifiers.
  - *Parity:*
    - New cases:
      - `amqp.anonymous_queue_default_exchange`
      - `amqp.publish_on_closed_channel`
      - `amqp.default_exchange_queue_template`
      - `kafka.acks0_no_offset`
      - `kafka.tombstone`
      - `kafka.destination_template`
      - `kafka.exemplars`
    - New scenario `closed_channel` (RabbitMQ) and new options `no_ack` and `tombstone` (Kafka).
    - `amqp.destination_template_default` and `amqp.confirm_nack_broker_nack` were corrected for the ruling.
    - The two `*.metrics_unsampled` cases also assert that `messaging.operation.type` is absent from the sent, consumed and
      process metrics, and that every RabbitMQ series carries `server.address`.
  Python and Node.js:
  - *Fixed:*
    - **Python, Node.js RabbitMQ: process destination of an RPC reply.** On the default exchange with a routing key
      equal to an anonymous or temporary queue (the RPC-reply pattern), `messaging.destination.name` was dropped
      from the process span and the failure record. The routing key is now left out only when it equals the queue
      part actually written, so the span carries the reply queue (`amq.gen-…`) as its destination name. The span
      name stays `process` and the metric template stays `amq.default`.
    - **Python RabbitMQ: a publish on a closed channel is `error.type=channel-error`.** pika
      `ChannelClosedByClient` (reply code 200, a normal close), pika `ChannelWrongStateError` and aiormq
      `ChannelInvalidStateError` (also raised through aio-pika) used to give the exception type.
    - **Node.js RabbitMQ: a publish on a closed channel carries the close reason.** amqplib's
      `IllegalOperationError` now gives the channel's recorded close reason (`not-found`, `connection-forced`, …),
      else `channel-error`, as a confirm lost to a close already did. Before, it gave `IllegalOperationError`.
    - **Python, Node.js RabbitMQ: instrument descriptions** are the semantic conventions v1.45 briefs. **Node.js
      RabbitMQ and Kafka:** the `messaging.client.sent.messages` and `messaging.client.consumed.messages` counters
      and the RabbitMQ queue-depth gauge are integer instruments (`ValueType.INT`).
    - **Node.js RabbitMQ: queue-depth gauge vhost.** `registerQueueDepth()` takes a `vhost` option. When amqplib was
      loaded before `setup()`, the package never sees the connection open. Without the option, the points then
      have no `otelhelper.rabbitmq.vhost.name`, and one diagnostics line per gauge says so (it used to be silent).
    - **Node.js Kafka: a message without a value is a tombstone.** kafkajs writes a missing value as null, so
      `kafka.message.tombstone=true` is now set for `value: undefined` as well as `value: null`. An empty value is
      not a tombstone.
    - **Node.js Kafka: `kafka.message.key` keeps a leading byte-order mark.** UTF-8 keys are decoded with
      `ignoreBOM`, as in Go, Python and .NET. Before, a leading U+FEFF was stripped.
    - **Python Kafka: unbound `process(msg)`.** When `process()` (or `@processor()`) runs without its consumer while
      an entry point has a `destination_template`, one diagnostics line per process says that the span uses the
      topic, not the template, and has no consumer group, `server.*` or key. Pass the `KafkaConsumer`.
  - *Documentation:*
    - Python RabbitMQ: the module and `instrument_rabbitmq()` docstrings warn that `message_id` and
      `correlation_id` are exported as `messaging.message.id` / `messaging.message.conversation_id`, so they must
      not hold business identifiers (MQ5, Q10).
- **Python Kafka tests (task MX7, 2026-12-12).** CI installs the `[kafka]`
  extra on every Python leg (lower legs pin confluent-kafka 2.11.0); the 16
  `kafka_message` parity cases run against the job's Kafka service and their
  `python` statuses are `pass`; new `tests/test_mx7_kafka_unit.py` and
  `tests/test_mx7_kafka_broker.py`.
- **Python RabbitMQ tests and messaging coverage gates (tasks MX8, MX7,
  2026-12-12).** CI installs `[kafka,rabbitmq]` on every Python leg (lower
  legs pin pika 1.3.0 and aio-pika 9.4.0), runs the 18 `amqp_message` parity
  cases a second time with aio-pika (`PARITY_AMQP_CLIENT=aio-pika`), and
  gates `ext/kafka.py` and `ext/rabbitmq.py` at 90 % each (MQ19). The local
  `python-tests` compose service installs both extras. Go `otelrabbitmq`:
  `multiple` with delivery tag 0 now settles every outstanding delivery, as
  AMQP 0-9-1 and RabbitMQ define it (design MQ-D12).
- Parity: new fixture kind `scope_filter` and code key `disabled_tracers`
  (specs/scope-filter SF-D8, tasks SFT0/SFT3): 31 cases, 404 -> 435. Every
  case with the key is `xfail:SFT4`/`SFT5`/`SFT6`/`SFT7` until each language
  adds the option: by owner ruling of 2026-12-10 the adapters report a setup
  error naming the task, not an adapter-error skip. The `off_*` twins pass in
  all four. New recorded skips: `skip:dotnet-case-insensitive`,
  `skip:case-sensitive-languages`, `skip:python-only-variable` (D-NET15,
  D-JS14). `tools/trace_matrix.py` checks the `SF` prefix.
- **Soak K-cal driver `soak.py cal` (2026-11-25, task K-cal-d, design
  K-D20).** Inside `run`'s pre-flight, entry gate, hook and trap: phase A
  runs two k6 repeats of N requests (default 30 at 2 req/s) per cell of the
  K8b plan, four languages per k6 run, each followed by a quiesce, and writes
  `kcal-input.json` (the `verify.py soak cal` input) and `soak-cal.json`;
  each non-Go worker's first `demo.drive` from the copy's count step; phase B
  runs rate steps (default 2, 5, 10, 20 req/s) for the loaded rate (highest
  clean step minus one), the drain rate (only when a step leaves a backlog
  above max(10, 5 %)) and `k8b_rate` = min(loaded, floor(drain / ok share));
  a `rate_cap` FAIL exits 2. An absent copy series counts 0 only with a
  sibling success, ambiguous gateway families are excluded and named, the
  worker-drive
  check uses the worst case before each window, and the pre-flight checks the
  k6 memory limit against MemAvailable. `--dry-run` prints the plan and the
  1.9–2.4 h estimate (worst case 5.2 h) without a kubectl call. `calibrate()`
  now names invalid repeats and planned cells without repeats. Not yet run on
  k8s01.
- **Soak loop: a k6 container that exited 0 does not invalidate the window
  (2026-11-25).** In K-cal run `kcal-20261125b` a 300 s rate step ended right
  at the 300 s pull allowance, before the Job set `succeeded`, and the step
  was marked "k6: pod not running"; an exit-0 container now waits for the
  Job's status. Phase A of that run qualified Python, Node.js and .NET
  (k = 4 / 2 / 1 per request) and excluded the three Go services, whose span
  count per request varies at the copy and at the gateway.
- **Soak K8b `k8b-20261125`, and three soak tooling fixes (2026-11-26,
  design K-D12 and K-D20 corrections).** The 2 h loaded window at 4 req/s
  per language was valid. The copy count matched exactly for the 9 qualified
  Python, Node.js and .NET services, and the drain passed. Go is
  report-only. The owner accepted K8b on the copy verdicts. Fixes:
  - `soak.py run` now waits for the k6 Job to finish, then a guarded quiesce
    (`--quiesce`, 120 s), before the trap restores the demo. In the run the
    restore came 9 s after k6 ended, and the restored pods' traffic showed up
    as false gateway DUPLICATES.
  - The run records t1, t2 and the `count` arguments in `count-window.json`,
    and the worker state at the window start and at t2 in `workers.json`.
    `verify.py soak count` uses that record instead of the live pods. A
    worker problem refuses the window before k6 starts, and `--hook --rate`
    requires `--worker-interval`.
  - The calibration records k = 0 for a gateway family that was absent in
    a measured cell, when the language's other series are present.
    `verify.py soak cal --output` re-derives a calibration without the
    cluster and never overwrites the target.
- **Soak `verify.py soak extras` (2026-11-26, task K8b-x, design K-D21).**
  A new read-only check covers the K8b items that `count` does not:
  - the api → backend service-graph failed share, read at the first
    connector flush after the load;
  - the secret canary, scanned over Loki, the Collector logs, the fetched
    spans, the k6 log and the tool's output;
  - SR9 orphans on the k6 reservoir;
  - SR10 parity across the four languages, against an explicit allowlist
    (`testing/k8s/soak/sr10-gaps.json`; every entry waits for the owner);
  - per-severity Loki counts.

  Tempo reads are sequential, rate-limited, and stop at a tempo-0 memory
  ceiling. The trap now saves the demo container logs before the restore,
  and the k6 reservoir is spread over the window for every language. On
  `k8b-20261125`:
  - the share passed in Python, Node.js and .NET;
  - no canary hit in 25 sources;
  - 276 traces had no orphan;
  - SR10 waits for the allowlist ruling.
- **Soak K-shut, K3 and K5 tooling (2026-11-26, design K-D22).** A new mode,
  `soak.py shut`, runs one hooked window with `phase=pre` and `phase=post` k6
  scenarios. At the phase boundary plus δ it deletes each language's api pod
  by name, with a correction for the clock skew between laptop and cluster.
  - A pod watch records `finishedAt` and the exit codes, never the pod
    objects, since their env carries the canary header.
  - The dying container's log is saved, from a snapshot plus a follow, and
    scanned for the canary.
  - A narrow guard (b) exemption covers only the deleted api's connections,
    and only around the deletion.
  - Two new read-only checks: `verify.py soak identity` (K3: a new
    `service.instance.id` per pod, the same in Prometheus, the copy and
    Loki; the old instance's last sample within one export interval of its
    exit) and `soak labels` (K5: `job`, `instance` and the promoted resource
    labels).

  First valid run, `kshut-20261126c`:
  - each api pod deleted with k6 running exited within its 15 s grace with
    code 0, in all four languages;
  - the old process's span count was in bounds for Python, Node.js and
    .NET (Go is report-only);
  - K3 and K5 passed in all 12 services.

  The two earlier attempts found tool bugs, now fixed. They also found
  that the Go demo worker caps `DEMO_INTERVAL_SECONDS` at 3600 s
  (`go/demo/internal/demokit/demokit.go`, to fix after the soak code
  freeze); the soak now refuses a longer interval.
- **Demo batch DE16–DE22 and soak task K-go-int (2026-12-01; owner rulings O1,
  O2; soak gap AG17).**
  - **DE16, DE18 — one env rule in the four demo languages.** It applies to
    `DEMO_INTERVAL_SECONDS`, `DEMO_POLL_SECONDS`, `DEMO_HTTP_PORT` and
    `DEMO_GRPC_PORT`.
    - Only ASCII whitespace is trimmed.
    - Seconds: a plain decimal of at least 0.001 s, clamped at 2 147 483 s
      with one warning.
    - Ports: digits only, 1–65535. A `host:port` port outside that range or
      with a sign gives the default port.
    - An invalid value gives the default plus one warning that names the
      variable, never the value typed (owner O1).
    - The Go worker no longer drives every 5 s at intervals above 3600 s.
  - **DE19 — worker scheduling and shutdown.**
    - The Go and .NET workers drive at t0 and never merge ticks behind a slow
      request.
    - At most 32 drives run at once. A tick at the cap is skipped, with one
      warning per minute and one more at stop.
    - On SIGTERM/SIGINT the workers wait at most 8 s for drives in flight,
      then flush telemetry for at most 5 s, inside the 15 s pod grace (.NET:
      host shutdown timeout 10 s, then a bounded `ForceFlushOtelHelper`).
    - The .NET demo api serves only `GET /health`.
  - **K-go-int.** `soak.py` detects DE16 and DE19 by content at the run's demo
    tag (`GO_FIX_MARKERS`, `git grep`). With them, it accepts Go worker
    intervals above 3600 s, and Go's first drive is read from the copy like
    the other languages', in `run`, `cal` and `shut`. Runs recorded before
    keep the startedAt rule. `FREEZE_PATHS` covers every demo-tag input.
  - **DE17 — hygiene.**
    - `go/demo/cover.sh`: a 90 % coverage gate plus a race run, also in CI.
    - Node.js demo logic moved into tested `service.js` modules.
    - .NET demo `packages.lock.json` with locked restore.
    - The Go runtime CA bundle comes from the pinned build stage.
    - `demo-tag.sh` tracks `build-demo.sh`; package READMEs stay excluded
      (owner O2).
  - **DE20:** `verify.py record`, a read-only re-recording of the demo Tempo
    fixtures. It goes through the Tempo guard, checks the full span set and
    writes atomically. The Go, Node.js, Python and .NET fixtures are
    re-recorded after the combined images are deployed.
  - **DE21:** `python/example/python-custom-signals/Dockerfile.demo` installs
    the prebuilt wheel, and CI builds it.
  - **DE22:** stale references to the removed example apps are fixed.
- **MongoDB opt-in instrumentation: spec and packaging ADR (A47, 2026-11-30;
  code after 0.3.0 final).**
  - **Spec:** `specs/mongodb-instrumentation/`, draft r3.1, reviewed in three
    rounds by spec-refuter and observability. It covers:
    - Go `ext/otelmongo`, with the helper's own command monitor for driver v2;
    - the Python `[mongo]` extra;
    - Node.js `@staffops/otel-helper-mongo`;
    - .NET, parked.
  - **Behavior it specifies:**
    - write errors in an `ok: 1` reply count as failures;
    - `server.address` is the configured address;
    - no query text by default;
    - ADR-014 correlated records;
    - the helper's own `db.client.operation.duration`.
  - **ADR-017 accepted (owner):**
    - Go `ext` modules release on their own tag, mirroring the core version;
    - Python, Node.js and .NET keep one version per language, and a new opt-in
      ships in that language's next minor (Python `0.4.0`);
    - `go/**` tags get a CI trigger with a release gate (task MT10).
  - **Still open:** design questions Q1–Q10, task MT2.
- **Release order: the post-0.3.0 fixes move before the release, with one
  combined re-soak (owner, 2026-11-30).** These tasks now land before
  `0.3.0` final:
  - contract A54–A59:
    - the Python DB duration metric;
    - the .NET DB duration attributes;
    - the Go HTTP client `error.type` and span name;
    - SQL query span names in all four languages;
    - the Python ASGI INTERNAL spans;
  - demo DE16–DE22;
  - .NET C0 (`net10.0`).

  The code freeze (D10 rule (2)) reopens for them. One combined re-soak of
  all four languages on the final commit replaces the .NET-only re-soak. That
  supersedes "The .NET re-soak runs on this rc" in the `0.3.0-rc.3` item.
  - **Order:** K-cal, re-run in full, with Go calibrated for the first time.
    Then K8b + K8b-x, then K-shut + K3 + K5, then K8a (2 h: 30 min warm-up +
    90 min judged), then K11.
  - **Go worker intervals:** the soak tool's refusal of intervals above 3600 s
    is lifted with DE16, behind a check that the image contains DE16 (soak
    task K-go-int).
  - **SR10:** re-judged, with the allowlist re-classified for the new span
    names. The accepted gaps AG14–AG19 close when their items pass.
  - **.NET:** the release that ships is an rc later than `0.3.0-rc.3`, built
    for `net10.0`.
  - **Run `dn-k8b-20261130`** (.NET only) was stopped by the owner before t2,
    with no verdict.

  Records: contract design D10 (correction of 2026-11-30, later) and
  `specs/soak-simulation/requirements.md` "Evidence (r6.2)".
- **Soak `verify.py soak extras --only parity` and the SR10 re-classification
  (2026-12-02, task K8b-x, design K-D21 correction of that date).**
  - **Parity-only mode.** `--only parity --t1 … --t2 …` runs the SR10
    comparison alone, with no k6 log or `--kcal`, and reads spans from
    TraceQL metrics only (no trace is fetched). It writes
    `soak-extras-parity.json`, which `verify.py soak report` includes. It
    reads the A56 and A58 items over the K8a judged window.
  - The span read is cut into sub-windows of at most 3600 s
    (`--tempo-metrics-chunk`), each read through the Tempo rate guard.
  - `--only` and `--rejudge` cannot be combined. `--only parity` refuses
    `--k6-log` and `--kcal`. `--rejudge` keeps a saved UNQUALIFIED verdict.
  - **Traffic rule for gauges.** A gauge (an UpDownCounter such as
    `db_client_connection_count`) counts as having traffic when it has a value
    in the window. Before, it needed a changed value, so it came out
    UNMEASURED in every run.
  - **Test fixture.** The fixture is recorded on the test cluster by the new
    `testing/k8s/demo/record_parity_fixture.py`. Label values are dropped; only
    the keys are kept.
  - **Allowlist (owner ruling 2026-12-02, run `k8b-20261202b`).** One entry is
    added and nine are removed:
    - added: an `accepted` entry for the Python demo schema DDL span (DE-D7);
    - removed: the nine `unmeasured` entries scoped to run `k8b-20261125`.
- **Soak tooling: K11 review fixes (2026-12-03, design K-D16, K-D21 and S-D5
  corrections of that date).**
  - **SR10:** a failed or stopped TraceQL span read leaves parity UNMEASURED
    in a full `extras` run too; the fetched orphan-check traces no longer
    stand in for the window's spans. `--rejudge` keeps a saved result-level
    UNMEASURED (no demo series, spans unmeasured) instead of turning it PASS;
    a FAIL still wins. `--tempo-rate` above 10 reads per minute is refused.
  - **Provenance:** the report says whether the tag and `state.json` commits
    differ in the demo image and library inputs (`demo-tag.sh`'s list plus the
    demo manifests and scripts), naming up to 5 files, notes a dirty tree whether or not
    the tag resolves, and is written atomically. A failed `git status` is
    recorded as `dirty: null` with a reason.
  - **Trap:** after the demo restore it prints the earliest time for the
    end-of-window `verify.py demo` (restore end + 60 s + 15 min + 2 min).
  - **`verify.py soak passive --report-only RULES --ruling TEXT`:** those
    slope rules' FAIL reads `REPORT-ONLY (FAIL)` and no container verdict
    counts it; the ruling is recorded and rendered by `soak report`.
  - `record_parity_fixture.py` refuses `--t2` not after `--t1`.
- **`verify.py demo`: expectations for the .NET C20/A42 demo image (DE23,
  2026-11-30).** The new .NET demo images are deployed at `8d01d10`; the
  other languages stay at `7080d19`.
  - **Measured:** a .NET `unhandled` failure writes 2 ERROR records on the api
    SERVER and framework spans, the helper's server record and Kestrel's.
  - **Expectations:** `SERVER_RECORDS_UNHANDLED["dotnet"]` is now 2. The .NET
    `d.http` and `g.sentinel.app` cells are expected to pass.
  - **Run** `20261116t1812`: NA 6, PASS 56, XFAIL 2, both A43.
  - **Owner rulings for the .NET re-soak**, recorded in the soak requirements:
    - only .NET is hooked and loaded, while the other languages keep running
      at their soak images;
    - the .NET K8a is 2 h;
    - the order is K8b, then K-shut, then K8a;
    - the K-cal calibration `kcal-20261125d` is reused.
- **`verify.py demo`: DE6 refutation fixes and gap filing (DE8, DE11,
  2026-11-27).** The changes, by check:
  - **b.db_client:** the exemplar's span must be the DB CLIENT span. Go and
    .NET are now `xfail:A43` (A43 was decided on 2026-11-17: an upstream PR,
    no helper workaround).
  - **d.http, `unhandled`:** counts the ERROR records on the api SERVER span
    and the framework spans below it: Go 0, Python 1, Node.js 1, .NET 1
    (Kestrel).
  - **c:** fails without a finite `le` bucket.
  - **g:** a server-side sentinel search that returns its limit is marked as
    capped. A server-side token hit that the client-side scan cannot confirm,
    or a hit trace it cannot fetch, now fails the g cells. The poll-root
    sample is removed, so every listed trace is scanned.
  - **Pre-flight:** BLOCKs when a demo Deployment sets
    `OTEL_METRICS_EXEMPLAR_FILTER`. It reads env names only.
  - **Service-graph line:** reports a counter that does not exist as
    `0 (series absent, gateway job up)`, and adds the gateway-wide
    expired-edge share.
  - **`expected.json`:** citations no longer use root README line numbers.
  - **A42:** recorded as the owner's cross-language parity decision (keep
    `500`), not a conformance gap; DE8 is closed.

  Demo code findings are filed for after `0.3.0` final (DE17–DE20; D10 rule
  (2) now also allows the example trees to change). Measured on k8s01, run
  `20261116t1812`, images `7080d19`: NA 6, PASS 54, XFAIL 4.
- **Soak K11 report and checks (2026-11-27).**
  `specs/soak-simulation/reports/README.md`
  is the soak evidence for `0.3.0` final (D10). It summarizes the per-run
  reports of `k8a-20261124b`, `kcal-20261125d`, `k8b-20261125` and
  `kshut-20261126c`, with a score per language and per check.
  - The accepted gaps are now AG1–AG20; their fixes after the freeze are
    A54–A59 and DE16.
  - The code freeze held for every `soak/<run>` tag.
  - The demo image digests are proved by their Harbor push times, all
    before K8a.
  - Go is report-only (AG17).

  Tooling changes:
  - `verify.py soak report` writes the soaked commit from the run's tag (or
    `state.json`) and HEAD as "generated at".
  - `soak.py` records the commit, a dirty flag and the demo digests in
    `state.json` at window start.
  - The SR10 allowlist accepts a run-scoped `unmeasured` status.
  - `verify.py soak extras --rejudge` re-judges a saved run offline.
  - `testing/k8s/README.md` describes the soak modes and the
    `verify.py soak` actions.
- **Go `ext/otelsql`: one span and one duration point per statement, and the exemplar opens the statement (2026-12-08, A43, SM7).**
  - **BREAKING:**
    - The helper records `db.client.operation.duration` itself, in the
      statement's span, under the scope `StaffOps.OtelHelper.Sql` (schema URL
      1.45.0). Labels, unit and buckets are unchanged; series restart where the
      scope is a label.
    - `sql.conn.prepare`, `sql.rows` and `sql.connector.connect` spans exist only
      when they fail; `sql.conn.reset_session` is gone. A failed prepare is named
      like its statement.
    - **Error ratios can rise:** a rejected prepare now has a failed point. With
      go-sql-driver/mysql and no `interpolateParams`, every rejected statement
      with arguments was missing from the metric.
    - MySQL: no span for the attempt the driver skips. The driver receives the
      caller's context in connect and prepare (every driver) and, with MySQL, in
      `ExecContext` / `QueryContext`: spans of a dialer or a pgx `ConnectTracer`
      are children of the caller's span.
    - A driver panic in connect, prepare or a statement is a failed span and
      record (and point, except for connect), and its text is no longer on the
      span. A wrapped `driver.ErrSkip`, or one from a prepared statement, is a
      failure.
    - Go 1.27 with pgx or go-sql-driver/mysql: a value `Scan` cannot convert is
      no longer reported as a `sql.rows` failure, and the row's value no longer
      reaches a log record.
  - **Known gaps:** one span and point per attempt when `database/sql` retries a
    bad connection; the skipped attempt's span with drivers other than MySQL;
    errors from `Rows.NextResultSet`; a panic while rows are read; on Go 1.27,
    conversion errors of other drivers that convert columns themselves are still
    reported.
  - **Fixed:** a failed connection of a driver without `driver.DriverContext`
    (modernc.org/sqlite) had no span and no record; a failed SQLite row fetch had
    two records; a `MeterProvider` that could not create the duration histogram
    made the first query panic.
  - **Internal:** new test-only module `go/ext/otelsql/mysqltest` (MySQL,
    PostgreSQL, SQLite), never released.
- **Node.js: semantic conventions v1.45 (2026-12-08, SM2 Node.js part, SM5).**
  - No dependency range changes; the minimum versions stay.
  - Traces started by Node.js do not carry the W3C random-trace-id flag, so
    every Go OpenTelemetry version accepts them. With
    `OTEL_HELPER_DISABLED_SIGNALS=traces` an inbound `traceparent` is passed on
    unchanged, flag included.
  - **BREAKING:**
    - Resource schema URL `1.45.0`.
    - gRPC spans gain `rpc.status_code` (`OK`, `NOT_FOUND`) and
      `rpc.system.name`; failure records too. On a server it is the status the
      handler answered with, `UNKNOWN` for an error without a numeric code.
      After a deadline, a cancel or a response that does not serialize, the
      client can have seen another one (HOW-TO section 3). The older keys stay;
      `OTEL_SEMCONV_STABILITY_OPT_IN=http,rpc` removes them and makes
      `rpc.method` `pkg.Service/Method`, `http,rpc/dup` keeps them.
    - A gRPC handler error whose `code` is a number but no gRPC code (`5.5`,
      negative) makes the SERVER span ERROR with `error.type=UNKNOWN`.
    - A gRPC call that answers `OK` writes no failure record for an exception
      the handler recorded on the span.
    - An application's own SERVER span with `rpc.system.name=grpc` follows the
      gRPC status rule: ERROR is cleared for a client-side status such as
      `NOT_FOUND`.
    - SQS and SNS spans gain `messaging.system.name` (`aws.sqs`, `aws.sns`)
      next to `messaging.system` (`http,messaging` removes the old key), and
      SQS `aws.sqs.queue.url`. SNS `messaging.destination` →
      `messaging.destination.name`; `messaging.destination_kind` is gone.
    - pg pool metric `db.client.connection.max` → `db.client.connection.limit`.
      A disabled-metrics pattern on either name works.
    - `/metrics`: attribute names that collide (`a.b`, `a_b`) are joined in the
      order of the names, not of the values.
  - **Fixed:** with an application TracerProvider that returns one shared no-op
    span, instrumented calls failed or hung after some hundreds to thousands of
    calls. `0.3.0-rc.1` (AWS, pg) and `0.3.0-rc.2` (also gRPC, HTTP) are affected.
  - **Fixed:** trailing metadata that a unary or client-streaming gRPC handler
    passes to its callback reaches the client; the upstream instrumentation
    drops it. `0.3.0-rc.1` and `0.3.0-rc.2` are affected.
- **Node.js: SQL query durations, row values and socket addresses (2026-12-08, SM9).**
  - **Added:** `@staffops/otel-helper-sql` records `db.client.operation.duration`
    for mysql2, and now also for pg in place of instrumentation-pg: one point per
    query span that ends, sampled or not, under the scope
    `StaffOps.OtelHelper.Sql`. A failure has `error.type` and, with a code of the
    server, `db.response.status_code`. mysql2 still has no pool metrics; pg's are
    unchanged.
  - **BREAKING:**
    - **pg error ratios rise to their real value (B62).** A rejected promise query
      was counted as a success, and a `query()` that throws had no point.
      `error.type` is the SQLSTATE or `_OTHER` (was the driver's code, for example
      `ECONNREFUSED`). The scope changes from `@opentelemetry/instrumentation-pg`,
      so series restart where the scope is a label. Labels of successful queries,
      unit and buckets are unchanged.
    - New mysql2 series (B11): queries on this metric without a `db_system_name`
      filter now include MySQL.
    - A row value that a pg type parser (B63) or a mysql2 `typeCast` function (B61,
      mysql2 2.2.0 or newer) rejects is no longer a database failure: Unset span,
      successful point, no failure record. The application still gets its error. A
      row the driver cannot read, and a server or connection failure after the
      rejected value that the driver reports, stay failures.
    - A Unix socket is its path in `server.address`, without `server.port`, on
      spans and points (B64). It was `localhost:3306` for mysql2, and the directory
      and the port for pg.
    - mysql2 pool and cluster queries with several statements end with the last
      result (B65): a later statement's failure was exported as a success.
  - **Known gaps:**
    - mysql2 event form: the span ends at the first row, and never when there is no
      row or with values; no span end, no point. A rejected row value is still an
      ERROR span with a record.
    - pg event form (`pg.Query`, cursors, streams): the span never ends, so there is
      no point.
    - pg's native client keeps reporting rejected row values as failures (one
      warning).
    - mysql2 before 3.25.0 does not read the response after a rejected value: the
      connection closes or the waiting query fails, and a later statement's failure
      is not seen.
    - A mysql2 `typeCast` function that catches the driver's error for a row it
      cannot read, and throws another one without it as `cause`, makes that query a
      success.
    - pg 8.11.6 and newer (not 8.10.0): a type parser that throws a frozen error, or
      a value that is no object, in a promise query gives pg's own `TypeError`, and
      the query is a failure.
- **Python: raw database drivers (2026-12-08, SM8).**
  - **Added:** `[sql]` instruments PyMySQL, mysqlclient, psycopg2 and psycopg 3
    (sync and async). `instrument_sql()` and the default `SQL` path of
    `setup_telemetry()` turn on each one that is installed. One `execute`,
    `executemany` or `callproc` gives one CLIENT span and one
    `db.client.operation.duration` point, sampled or not, with the labels, error
    codes and correlated failure record of a SQLAlchemy statement. A statement
    SQLAlchemy runs keeps SQLAlchemy's span only, `pool_pre_ping` and asyncio
    included. The extra installs no driver. What is not traced: HOW-TO section 9.
  - **BREAKING:**
    - Raw driver statements now produce spans and points (B10), also on
      `engine.raw_connection()` and on engines created before the
      instrumentation. With MySQL, `execution_options(isolation_level=...)` gives
      two driver spans, `SET` and `COMMIT` (B57). A driver your code instrumented
      first is left alone, with a warning.
    - PyMySQL and mysqlclient connections and cursors are proxies; psycopg2
      connections and psycopg / psycopg2 cursors are subclasses: use
      `isinstance`, not `type(x) is`. Setup imports the installed drivers.
      `instrument_sql()` without SQLAlchemy returns `True` when a driver is
      installed (it raised `ImportError`). `instrument_sql(engine=...)` leaves
      the drivers alone (B58).
    - SQLAlchemy over PyMySQL, mysqlclient, `psycopg_async`, aiomysql, asyncmy or
      asyncpg: a row value the driver's converter rejects is no longer a failed
      statement (Unset span, successful point, no record). In an `executemany` it
      stays a failure, and its record has no exception text. An exception that is
      not the driver's has no MySQL error code: `SystemExit(1)` during a MySQL
      statement is `_OTHER`, not `1` (B59).
    - SQLAlchemy over PostgreSQL with no host in the URL (`?host=`, a `creator`):
      the duration point of a failed statement now has `server.address` and
      `server.port`, as a successful one, so those series restart. A connection
      the driver has already closed has no address (B60).
  - **Security:**
    - A row value that a converter of those drivers rejects no longer reaches the
      database failure record, neither as its message nor in the exception chain
      of another database failure. If your code does not catch the exception, the
      failure record of the server span or of your `traced` span still writes its
      message.
    - On raw driver spans, `sql.Literal` parts of a composed statement are written
      as `?`, and a `bytes` statement (psycopg2's `mogrify`, `execute_values`,
      `execute_batch`) has a summary and no text.
    - **A statement passed as `str` is written as it is.** That includes the `str`
      returned by `mogrify()` of PyMySQL, mysqlclient and `psycopg.ClientCursor`
      and by `as_string()` of a composed statement, with its values: pass
      parameters, or execute the composed object itself.
- **Python: semantic conventions v1.45, OpenTelemetry 1.46 (2026-12-07, SM2 Python part, SM4).**
  - **Upgrade Go services that receive traces from Python.** Every supported
    Python SDK (1.42 and newer, so also the helper 0.2.0) starts traces with the
    W3C random-trace-id flag: `traceparent` ends in `03` when sampled. Go
    OpenTelemetry up to v1.41.0, which includes the Go helpers 0.2.0 and 0.2.1,
    rejects it and starts a new trace without an error. Not new in this release.
  - Supports OpenTelemetry `>=1.42,<1.47` and contrib `>=0.63b0,<0.68b0`. The
    minimum versions do not change.
  - **BREAKING, with every OpenTelemetry version:**
    - Resource schema URL `1.45.0`.
    - gRPC spans gain `rpc.status_code` (`OK`, `NOT_FOUND`), `rpc.system.name`
      and, on servers, `network.peer.address`, `network.peer.port` and
      `user_agent.original`. On a server the status is the one the server ended
      the call with: `UNKNOWN` when a handler raises. After a deadline, a cancel
      or a response that does not serialize, the client can have seen another
      one (HOW-TO section 4). The older keys stay;
      `OTEL_SEMCONV_STABILITY_OPT_IN=http,rpc` removes them and makes
      `rpc.method` `pkg.Service/Method`, `http,rpc/dup` keeps them.
    - Failure records of gRPC handlers that call `abort_with_status()` carry its
      code and details (they had `error.type=UNKNOWN` and no message); a code
      that is not a server error, such as `NOT_FOUND`, writes no record.
    - SQS and SNS spans gain `messaging.system.name` (`aws.sqs`, `aws.sns`) next
      to `messaging.system` (`http,messaging` removes the old key).
      `messaging.url` and `aws.queue_url` → `aws.sqs.queue.url`,
      `messaging.destination` → `messaging.destination.name`;
      `messaging.destination_kind` is gone. All AWS spans: `http.status_code` →
      `http.response.status_code`.
    - `/metrics`: attribute names that collide (`a.b`, `a_b`) are joined in the
      order of the names, not of the values.
  - **BREAKING, when OpenTelemetry 1.46 / contrib 0.67 is installed (a new
    install gets it):**
    - SQLAlchemy pool metric `db.client.connections.usage` →
      `db.client.connection.count`, attributes `pool.name`, `state` →
      `db.client.connection.pool.name`, `db.client.connection.state`. A
      disabled-metrics pattern on either name works.
    - A span that reached its attribute limit drops new attributes, not the
      oldest; `error.type` and `rpc.status_code` can be lost there.
    - The first ERROR description of a span stays, also when `traced` marks it.
    - Baggage: a space is sent as `%20` and `+` is no longer read as a space, so
      `a b` from a Python service on 1.45 or older arrives as `a+b`.
    - An exception after the response started gives `error.type` = its class
      name on the server span and on `http.server.request.duration`.
    - `opentelemetry.sdk._logs.LoggingHandler` no longer exists: use
      `opentelemetry.instrumentation.logging.handler.LoggingHandler`.
      `opentelemetry._logs` and `opentelemetry.sdk._logs` are deprecated names
      of `opentelemetry.logs` and `opentelemetry.sdk.logs`.
    - `OTEL_LOGS_EXPORTER=console` output gains `instrumentation_scope`.
  - **Security:** with OpenTelemetry 1.46 the OTLP header values stay masked in
    the log exporter's errors, and the path of a gRPC endpoint is not printed.
  - **Fixed:** with tracing turned off (`OTEL_HELPER_DISABLED_SIGNALS=traces`, or
    an application's `NoOpTracerProvider`), gRPC, SQLAlchemy and Redis calls
    failed with `RecursionError` after about a thousand calls until the process
    restarted; SQLAlchemy and Redis also with `OTEL_SDK_DISABLED=true`.
    `0.3.0-rc.3` is affected.
  - **Added:** SQLAlchemy 2.1 is instrumented with contrib 0.67.
- **.NET: semantic conventions v1.45, OpenTelemetry 1.21 (2026-12-07, SM2 .NET part, SM6).**
  - **Upgrade Go services before .NET services.** A trace started by .NET now
    carries the W3C random-trace-id flag: `traceparent` ends in `03` (sampled)
    or `02`. Go OpenTelemetry up to v1.41.0, which includes the Go helpers 0.2.0
    and 0.2.1, rejects `03` and starts a new trace without an error, also behind
    a newer Go service that forwards the flag. Move every Go service a .NET
    trace can reach to the Go helper 0.3.0, or to otel ≥ v1.42.0, first.
  - **Security:** `OpenTelemetry.Instrumentation.AspNetCore` 1.21.0 contains the
    fix for GHSA-6xq4-gr25-qg2x: with an MVC fallback or dynamic controller
    route that has a parameter named `page`, text from the request path (for
    example a reset token) became the span name and `http.route`.
  - **BREAKING:**
    - Requires OpenTelemetry ≥ 1.21.0 and `System.Diagnostics.DiagnosticSource`
      ≥ 11.0.0, also on `net10.0` (`NU1605` otherwise).
    - Resource schema URL `1.45.0`; a later `AddService` no longer removes it.
    - gRPC spans: `rpc.response.status_code` → `rpc.status_code`, also on
      HTTP-shaped server spans, with `rpc.system.name`. A gRPC call to an
      unknown method or service is `UNIMPLEMENTED`; with RPC server spans turned
      on it is now ERROR with `error.type`. What a middleware answers on such a
      route (a 401, a CORS preflight, a 500) has no gRPC status.
    - AWS spans follow semantic conventions v1.45: `SQS.SendMessage` and
      `SNS.Publish` are PRODUCER when they carry the context;
      `messaging.system.name` next to `messaging.system`
      (`OTEL_SEMCONV_STABILITY_OPT_IN=messaging` removes the old key);
      `aws.queue_url` → `aws.sqs.queue.url`; `http.status_code` →
      `http.response.status_code`; DynamoDB `db.system.name`; `rpc` and
      `rpc/dup` now apply.
    - Npgsql `db.client.connection.max` → `db.client.connection.limit`; a
      disabled-metrics pattern on either name works.
    - MySqlConnector: `error.type` is the MySQL error number (`1146`), not the
      exception class. When no server answered there is no
      `db.response.status_code`: a failed connection is `_OTHER`, a command
      timeout of the driver is `timeout`.
    - MySqlConnector 2.6 and 3.0 are supported. 3.0 records no exception event,
      so the correlated log record is written from the span's status
      description: the full message for an error of the driver, only the code
      name (`NoSuchTable`) for an error of the server, and no stack trace. With
      2.6 and `OTEL_SEMCONV_STABILITY_OPT_IN=database` the record is written the
      same way, but a `MySqlException` of the driver also gives only a code name
      (`CommandTimeoutExpired`, or `None`).
    - `MeterProvider.ForceFlush(timeout)` returns `false` at its timeout instead
      of waiting for the Collector.
    - `/metrics`: duplicate series are written once. **A metric whose name
      equals a sample of another metric is left out** (histogram `aa.hist` and
      counter `aa.hist.sum`: rename the counter). Array labels are JSON. Each
      loss is reported when it starts or grows, and every ten minutes while it
      lasts.
  - **Added:** `OTEL_METRIC_EXPORT_MAX_BATCH_SIZE` (digits only, 1 to
    2147483647). Telemetry of other hosted services' `StartingAsync` is
    captured.
  - **CI:** the .NET tests run with MySqlConnector 2.6 and 3.0.
- **Go: semantic conventions v1.45, otel v1.48.0, contrib v0.73.0 (2026-12-07, SM2 Go part, SM3, SM17).**
  - **Security: inbound query values in Go server spans.** `otelhttp` v0.73.0
    records `url.query` on server spans and redacts only `X-Amz-Signature`,
    `X-Amz-Credential`, `X-Amz-Security-Token`, `sig` and `X-Goog-Signature`.
    Every other value (`access_token`, `token`, `code`) is exported by (1) a
    handler you build with `otelhttp.NewHandler` yourself, and (2)
    `NewHTTPHandler` of **every earlier helper version** (0.2.x, 0.3.0 up to
    rc.3) when anything in your build raises `otelhttp` to v0.73.0 or newer.
    Upgrade the helper together with `otelhttp` and use
    `otelhelper.NewHTTPHandler`, or remove `url.query` in the Collector. Check
    both versions with `go list -m github.com/staffops/otel-libs/go
    go.opentelemetry.io/contrib/instrumentation/net/http/otelhttp`.
  - **BREAKING:**
    - Minimum versions: grpc v1.85.0, client_golang v1.25.0; with
      `ext/otelaws`, aws-sdk-go-v2 v1.49.0. Go 1.26 is unchanged.
    - `go.opentelemetry.io/otel/log/global` is a deprecated module of its own:
      run `go mod tidy`, or use `otel.SetLoggerProvider` /
      `otel.GetLoggerProvider`. `otelhttp.Transport` no longer exists: use
      `http.RoundTripper`.
    - The resource schema URL is `https://opentelemetry.io/schemas/1.45.0`.
    - gRPC: `rpc.response.status_code` is now `rpc.status_code` on spans and
      metrics. RPC histograms have 41 boundaries instead of 14 (no `le` 0.075,
      0.75, 2.5, 7.5; about 2.6 times the series).
    - `OTEL_SEMCONV_STABILITY_OPT_IN=rpc/dup` or `rpc/old` and
      `OTEL_GO_X_DEPRECATED_RUNTIME_METRICS` no longer bring back the 0.2 gRPC
      and runtime metrics. Each gives one diagnostics line. This replaces the
      "temporary bridges" of the migration guide.
    - `http.server.request.duration` loses `server.address` and `server.port`.
      `http.client.request.duration` loses `url.scheme` and always has
      `server.port`. Client `server.address` and `server.port` follow an
      overridden `Host`.
    - Server spans from `NewHTTPHandler` gain `url.query` with every value
      `REDACTED`, at most 2048 bytes. Not covered: a secret used as a parameter
      name, a secret in the path, and the text of a panic that quotes the URL.
    - Client Labeler: on a failed status, `error.type` is the status code even
      when the Labeler has one. Attributes added during the request now reach
      its metric.
    - Responses sent with `io.Copy` report their real size and the status
      actually sent.
    - `OTEL_HELPER_HTTP_OPT_IN_METRICS=true` also records
      `http.client.active_requests`. Names you list in
      `OTEL_GO_X_HTTP_METRICS_OPTIN` are kept on their own; the helper adds its
      names to that variable between `otelhelper-added` and `otelhelper-end`.
      With `WithHTTPOptInMetrics(true)`, call `Setup` before `NewHTTPHandler` /
      `NewHTTPTransport`.
    - AWS: SQS and SNS spans gain `messaging.system.name` (`aws.sqs`,
      `aws.sns`). `messaging.system` stays unless
      `OTEL_SEMCONV_STABILITY_OPT_IN` contains `messaging` without
      `messaging/dup`. SNS publish gains `aws.sns.topic.arn` (it holds the
      account id) and DynamoDB gains `db.operation.name`.
    - `error.type` and `exception.type` of an `errors.Join` with one error are
      the inner error's type.
    - Console exporters write attributes as `{"key":value}`. The stdout log
      fallback is unchanged.
    - `/metrics`: scope labels change, so series restart. When attribute names
      collide once sanitized (`a.b` and `a_b`), the values are joined in the
      order of the original names, as the OpenTelemetry specification requires:
      `a.b="y"`, `a_b="x"` gives `a_b="y;x"` (was `x;y`), on data points and
      `target_info`.
  - **Changed:** `Shutdown` flushes and stops the helper's own span exporters
    before the `TracerProvider`, so a span processor of yours that blocks no
    longer costs the queued spans (otel v1.48.0 alone would drop them).
  - **Fixed:** a request with invalid UTF-8 in its path or `User-Agent` no
    longer loses the whole batch of spans over OTLP/gRPC (fixed by the new
    OpenTelemetry versions).
  - **CI:** `go/v*` and `go/ext/*/v*` tags now run the workflow and its gates;
    `go/ext/check-core.sh` tests an ext module against the core version it
    requires.
- **Parity groundwork for semconv v1.45 (2026-12-07, SM0, SM1).** No library
  behavior changes.
  - Expect keys `server_span_attrs`, `client_span_attrs` and
    `resource_schema_url` in the four runners, and six cases (402 in total; 403 since A69).
    Five cover the 1.45.0 schema URL and the gRPC keys and are
    `xfail:SM2`–`xfail:SM6` until each language lands;
    `http.server_url_query_redacted` passes in all four.
  - Release gates: Go, Python and Node.js now fail a release tag, release
    candidates included, on any `xfail:*` and any skip that is not on the
    runner's exact list of recorded differences. Before, only `skip:A…` (Go,
    Python) and `skip:B…` (Node.js) failed. Each gate reads its own language.
    The open `xfail:A51` statuses now block a release too.
  - Matchers: in Go and Python, `prefix`, `regex` and `not_contains` on a
    non-string value are a mismatch, as in Node.js and .NET; in Python a
    boolean no longer equals 0 or 1.
  - `tools/trace_matrix.py` tracks the `SV` requirements, and a parity case
    that is an `xfail` in any language no longer counts as evidence.
- **Go HTTP spans under a propagated-only parent (2026-12-07, A67).**
  - *Fixed:* `NewHTTPTransport` records its CLIENT span when the request
    context holds only a propagated span context (for example a consumer that
    extracts `traceparent` and starts no span). The span was silently dropped
    and the incoming `traceparent` forwarded unchanged. `NewHTTPHandler`
    likewise records its SERVER span when an outer middleware only extracted
    the headers.
  - *Behavior change:* an HTTP call under a span of the API's no-op provider
    (`trace/noop`) with a valid parent context now gets a span from the global
    provider. Code that used a no-op span to suppress the helper's HTTP spans
    must stop relying on it. Parents from any other provider keep their
    children as before.
- **0.3.0 scope expansion, draft specs (2026-12-07, ADR-018).** The owner moved
  MongoDB, Kafka, RabbitMQ, semconv v1.45, the `disabled_tracers` option and
  A43/A51–A53 into `0.3.0`. Draft specs, reviewed but with open findings, no
  code yet: `specs/mongodb-instrumentation/`,
  `specs/messaging-instrumentation/`, `specs/semconv-v1.45/` and
  `specs/scope-filter/`. The final validation is a full four-language re-soak
  with a 30 h K8a.
- **Test and demo hygiene (2026-12-05, owner rulings of 2026-12-04).**
  - The e2e runners (and the .NET Prometheus scrape) set
    `OTEL_RESOURCE_ATTRIBUTES=deployment.environment.name=DEV` instead of the
    deprecated `ENVIRONMENT`, so smoke runs no longer print the deprecation
    warning.
  - The parity cases `deprecation.service_name_warns` and `_warns_once` match
    the full deprecation message, so an `OTEL_SERVICE_NAME` line can no longer
    satisfy them.
  - Demo contract (DE1) reviewed: `demo/README.md` now documents the
    passwords as mounted files (DE-D13 r3.3); `go/demo/gen.sh` pins its Go
    image by digest, sets `GOTOOLCHAIN=local`, reports a failed protoc
    download or checksum and checks the protoc-gen-go pin against `go.mod`;
    the `demo-go-stubs` CI job pins its checkout action.
- **Soak K11: combined re-soak and K8a 12 h (2026-12-04).**
  `specs/soak-simulation/reports/README.md`, section "Combined re-soak", is
  the soak evidence for the soaked commit `4d8004b` (D10, note of this
  date): tag `soak/combined-20261202`, demo images `ef67962`, all four
  languages judged, Go for the first time. Later library changes re-open it
  pending the owner's final-validation decision.
  - K8a ran 12 h (`k8a-20261204c`) from a VPS with a temporary, scoped
    ServiceAccount, after laptop network drops lost two runs: all 48
    non-memory judged rows PASS; RSS and working set are report-only for all
    12 containers by owner ruling (22 measured PASS; node-worker's 2 measured
    FAIL at 1.07 / 1.02 × the slope limit), with a reversal over the next K8a
    window of at least 12 h before the next release. Node.js SR4 rests on that
    ruling; whether the 2026-11-25 30 h reversal applies is an open owner
    decision.
  - SR10 parity over the K8a judged window: 320 items, 64 FAIL, no new item;
    the end-of-window `verify.py demo` passed.
  - Per-run reports: `kcal-20261202b`, `k8b-20261202b`, `kshut-20261202`,
    `k8a-20261202`, `k8a-20261204c`.
- **CI runs the soak loop tests (2026-11-26, owner ruling).** The CI spec
  job and `testing/verify.sh demo-tests` now also run
  `testing/k8s/soak/test_*.py` (stdlib, against fakes, no cluster), on
  Python 3.10 and 3.12.
- **Demo PostgreSQL init check accepts restarts after a complete init
  (2026-11-25, DE-D13 correction).** Two k8s01 reboots left the
  `demo-postgres` container at `restartCount` 2 with a complete init, and
  `demo.sh apply` (the soak hook and the trap's demo restore) refused. With
  a restart, `verify_init` now also checks the initdb script's last effects
  (the four `demo_<lang>` databases, no `PUBLIC` `CONNECT` on `template1`)
  and passes when they hold.
- **Soak guard (c) scoped to the run path (2026-11-25, owner ruling, SR15
  correction).** After two k8s01 reboots that day, istio-cni had not set up
  three `argo-events` pods, and 64 HBONE `:15008` refusals from Prometheus
  scraping them refused the K-cal entry gate. `ztunnel_refused` now counts a
  line only when its source or destination is `dev-otel-libs` or
  `opentelemetry` (`soakplatform.RUN_PATH_NAMESPACES`), or both sides are
  roll-list pods (Tempo, Loki, Prometheus, kube-state-metrics); a gateway → backend
  refusal still counts through its `opentelemetry` source.
- **Soak K8a run `k8a-20261124b` valid and PASS under the 12 h ruling;
  passive coverage covers the whole judged span (2026-11-25, design S-D5
  corrections).** The 12 h window (90 min warm-up, 10 h 30 min judged) passed
  every container and `verify.py demo` passed after it. The observability
  review found node-worker and dotnet-worker still stepping 7–8 h in, inside
  the judged span; the owner accepted the PASS with that reduced sensitivity,
  recorded in S-D5 and SR15 with a 30 h re-run as the reversal action.
  `testing/k8s/soakcount.py`: the passive coverage bins add a partial last
  bin (≥ 10 min; a shorter tail is folded into the last hour), read with an
  instant `count_over_time` at the end, so a span that is not whole hours is
  checked to its end (it used to drop the last 30 min); the
  coverage shares are written into `soak-passive.json` for every judged rule,
  PASS included. Tests added (83 OK in `test_soakcount.py`).
- **Soak guard (a) not read (2026-11-24, owner ruling, SR15 correction).**
  Run `k8a-20261124a` ended invalid at 11 h 43 min on two consecutive
  guard (a) mismatches: the node-wide ztunnel proxy count still had a
  completed job of another namespace (`velero` `kopia-maintain`, then
  `argo-workflows` `techdocs-build`), whose redirection annotation istio-cni
  had already dropped. The soak judges the run's services in `dev-otel-libs`
  and their own Collector, not the cluster, so `testing/k8s/soak/guard.py`
  no longer reads (a) in the entry gate or the window reads (new
  `soakplatform.Options.skip_a`: the query does not run, so it cannot make a
  read blind either); (b)–(h) and the floors are unchanged, and
  `verify.py platform` still reports (a). Tests updated (128 OK).
- **Soak guard retries transport errors before a blind read (2026-11-24,
  592526e).** Run `k8a-20261123a` ended on one `connection reset by peer`
  from the API server. A kubectl or Prometheus read that got no answer
  (reset, refused, timeout, TLS handshake, EOF) or a 5xx is tried again at
  most twice (1 s, 3 s) while it fits before the read's deadline; writes are
  never retried; each guard read records `retries` and the last error.

- **K-copy: the Collector copy accepted on k8s01, with `soak.py run --control`
  (2026-11-23, soak r6.2).** New `run --control` runs the telemetrygen
  positive control through `soak-otlp` (copy) inside the trap, before the
  hook: it reads the copy's `soak-control` series, applies `soak-control`,
  waits for the Job, polls the counts and re-reads them two scrapes later,
  and passes only on an exact delta (`control.json`, a `windows.jsonl`
  record, `raw/soak-control.log`); a FAIL ends the run before the demo is
  touched. Two facts measured on the cluster changed the control:
  telemetrygen v0.165.0 with `--child-spans 0` still sends a CLIENT root and
  one SERVER child per trace (Tempo), so the control now has a fourth
  container with no rpc key (`<run>-ctl-n`, SERVER only) and expects +2 /
  +2 / +1 / +2 fixed spans and +8 spans (`render.control_expected`); and two
  streams without `service.instance.id` that differ only in `k8s.pod.ip`
  show as one series at the copy's Prometheus exporter, so the control
  refuses while an earlier control's `unset` series is still live (30 min).
  Results in `specs/soak-simulation/tasks.md` (K-copy row).
- **K-count: `verify.py soak`, the soak count and passive verdicts
  (2026-11-23, soak r6.2).** New `testing/k8s/soakcount.py`, read-only on the
  cluster, actions `passive`, `gate`, `count`, `shut`, `cal` and `report`.
  `passive` (K8a) judges each demo container after the 12 h warm-up over the
  18 h judged span with the S-D5 slope rule (judged span and its second half;
  the 1.10 ratio report-only; integer gauges by the owner ruling of the same
  day: limit max(1 %/h × median, 2 units / span), the queue on 15 min medians)
  on RSS, working set, `container_threads`, Go
  `go_goroutine_count`, the .NET thread pool (thread count, queue length) and
  the FDs of all four languages from the `exec` sweep; restarts must be 0;
  Python `process_open_file_descriptor_count` is a cross-check; Node.js
  runtime state is `n/a` (AG12); a judged series below 95 % of its expected
  samples in any hour makes the container INVALID (`platform: telemetry gap`;
  FDs: successful samples per guard read that ran);
  a demo pod first seen after the start counts as a restart. `gate` is the coverage gate (span metrics
  growing per demo job, runtime samples on ≥ 95 % of the export intervals).
  `count` (K8b) counts the fixed span families per service from the copy's
  `otel_libs_soak_fixed_spans_total` (primary, gated by the copy's own
  sentinels) and the gateway `traces_span_metrics_calls_total` per family
  (cross-check, gated by the shared sentinels, the queue floors and the
  gateway-restart detector) against the k6 cells × the K-cal k, with the
  series rules (first sample, reset, and an expiry decided by the time since
  the value last changed — a sample gap over 2 × scrape with the reappearance
  at least expiry − one scrape after the last change, copy 30 m, gateway 5 m;
  corrected 2026-11-23 after the code review, which found that the exporters
  keep a flat value until the expiry so the sample gap alone never shows it;
  a reappearance within two scrapes of the expiry is ambiguous and makes the
  count an interval, v − last to v; scrape interval per source, 15 s copy and
  30 s gateway, measured)
  and the verdicts PASS / LOSS / DUPLICATES / UNQUALIFIED, never a vacuous
  PASS (no answered request, or no drain with answered `ok` requests); a
  demo series with `service_instance_id="unset"` is a finding and makes that
  service UNQUALIFIED; the drain check is send = process per language.
  `count` also checks each worker's window (the t1 rule, no drive before
  t2 + quiesce, no worker restart). `shut` bounds the old
  `service_instance_id`'s count with the no-answer requests in the upper
  bound, gated by the copy's sentinels, and folds in the exit within the
  Deployment's `terminationGracePeriodSeconds` (FAIL on exit 137 or at
  grace − 1 s). `cal` derives
  the per-cell k (integral and equal over two repeats, else excluded with the
  cause named) and the rate cap against the drain rate. `report` writes
  `specs/soak-simulation/reports/<run>.md` (counts, queries, digests, commit
  and tag) only after the secret scan with the run's canary and the fakeotlp
  token. The run loop now records the FD sweep (`ls -1 /proc/1/fd` per demo
  container, no shell, lines counted; a failed or empty listing is an error,
  never 0) at every guard read, through a new `Kube.exec_fd` that runs that
  fixed command in demo pods only, and keeps a fixed cadence (it sleeps the
  interval minus the read's own time).

- **K-loop: the soak run loop (2026-11-23, soak r6.2).** New
  `testing/k8s/soak/` (standard library only): `soak.py` runs a window on the
  laptop under `caffeinate` with a 60 s guard read and a heartbeat (a
  wall-clock gap over 180 s invalidates the window; a guard breach suspends
  the k6 Job and invalidates it with the item that fired; a blind read deletes
  the k6 Job, retried until the Job's deadline; a failed k6 Job or a k6 pod
  not running after the pull allowance invalidates it); reads (pre-flight,
  entry gate) before any write, and after the hook waits for the rolled demo
  pods and a copy-count increase; an EXIT / INT / TERM / HUP trap that saves
  `kubectl logs job/<k6>`, deletes only the objects labelled
  `otel-libs/soak-run=<run>`, restores the namespace label only when it is
  not `ambient`, and — only when the hook was applied — puts the demo back
  at its recorded image tag and replicas; `cleanup --run <id>`; a pre-flight
  that refuses while any soak-run object or an unlabelled object with a soak
  name exists, the label is not `ambient`, or the running demo tag is not the
  expected one; renderers for every soak-run object (k6 ConfigMap and Job on
  `grafana/k6:2.3.0` by digest, the `soak-otlp` variants, the fakeotlp hung
  and redirect pods and Services, the telemetrygen positive control, the SR6
  fallback Service); and the k6 script generator (open loop, one no-op
  threshold per cell and outcome, `maxVUs` and `activeDeadlineSeconds` from
  the plan, the reservoir as stdout lines bounded per cell across VUs). The
  guard reuses K1's `soakplatform.py`. `demo.sh` gains `DEMO_RESTORE=1`
  (`apply --lang/--all` and `scale` only): it puts running apps back without
  the hook's values and skips the capacity pre-flight; it refuses
  `DEMO_ENV_FILE`, apps that are not applied, a scale-up, another running
  image tag and a target at 0 replicas. With the hook, the entry gate is read
  again right before the window. Guard (a) breaches only on two consecutive
  mismatches and tolerates pods in transition. `soak.py dry-run` proves offline that the trap deletes
  exactly the objects it created. Docs: `testing/k8s/soak/README.md`.

- **K1: `verify.py platform`, the soak platform snapshot and entry gate
  (2026-11-23, soak r6.2).** New mode in `testing/k8s/soakplatform.py`,
  read-only on the cluster: records the three Collector CRs and the
  `soak-agent` ConfigMap (credentials stripped), Prometheus `spec.otlp`,
  retention and the PVC capacity against the CR request, versions and
  digests of the backends, Collectors and mesh, the namespace ambient labels,
  the gateway `span_metrics` settings, the Tempo and Loki limits, node
  allocatable and requests, the roll list and the K8a runtime-metric names;
  runs the mesh and platform guard (a)–(h) and the sentinels over a 30 min
  lookback (entry gate); reads a 24 h baseline of every sentinel and guard
  counter, including `istio_tcp_connections_failed_total` on the two
  telemetry edges, and 1 h of node MemAvailable, idle CPU and root
  filesystem free space, which fails below the initial K-D13 floors (the
  floors stay the initial ones until K-cal measures the run's footprint);
  checks that
  PID 1 is the app in every demo container (one read-only `exec` each); and
  measures the Tempo resource-attribute set and the selectors it supports.
  Every shared-job query carries `cluster="k8s01"`. Output, including
  `snapshot.json` for later tasks, goes to the git-ignored
  `testing/k8s/soak/runs/<run>/`; a file the secret scan flags is not
  written. A raw read reaches one scrape plus a grace before its window, so a
  counter series born in the window counts, unless it has a sample in the
  hour before the window (a scrape gap: reset-unknown, an error item); guard
  (a) tolerates pods in transition; guard (g) skips Terminating pods. Tests:
  `testing/k8s/demo/test_platform.py`. Docs: `testing/k8s/README.md`.

- **DE13: demo env-override hook and `demo.sh scale` (2026-11-23, soak r6.2
  prerequisite).** `testing/k8s/demo/demo.sh apply` and `render` read an
  optional `DEMO_ENV_FILE` (`<lang>/<app> NAME=VALUE`, `*` for either part):
  a line replaces an app default in place or adds a variable, never a second
  entry for one name; only `OTEL_*` / `DEMO_*` names, with
  `OTEL_SERVICE_NAME`, `OTEL_RESOURCE_ATTRIBUTES`, `DEMO_PG_*`,
  `DEMO_REDIS_*` and `DEMO_*_PASSWORD_FILE` denied; a bad line exits 2 with
  its number and name (never its value) before any write; `render` shows
  `*_HEADERS` values as `<set>`; `DEMO_RESTART_NONCE` forces a roll. Without
  the file the manifests are byte-identical (golden
  `testing/k8s/demo/fixtures/render-default.yaml`). New `scale --lang <lang>
  <n> | --all <n>` scales the demo apps only (pre-flight and FailedScheduling
  watch for n > 0, none for 0); the apps apply now passes `--force-conflicts`
  so an apply after `scale` takes `.spec.replicas` back. Tests:
  `testing/k8s/demo/test_demo_hook.py`. Docs: `testing/k8s/README.md`,
  `demo/README.md`.

- **K-hang: `testing/fakeotlp --hang` (2026-11-23, soak r6.2 prerequisite).**
  The receiver gains a hang mode (`--hang` / `HANG=true`): every OTLP
  request completes the handshake, is recorded and its body read, and is
  never answered, so a gRPC client ends with `DEADLINE_EXCEEDED` and an HTTP
  client with its own timeout; at most `--hang-max` (`HANG_MAX`, 256) calls
  are held and the oldest is closed beyond the cap; admin `GET /held`. The
  default modes (A29 echo, A31 redirects, A51 gRPC 3xx) are unchanged; the
  gRPC server and listener setup moved into `newGRPCServer` / `newServer`
  for the new `testing/fakeotlp/main_test.go`. New
  `testing/k8s/build-fakeotlp.sh` builds `otel-libs-fakeotlp` (linux/amd64,
  `build-images.sh` flags, `build-demo.sh` guards) and prints the digest to
  record. Docs: `testing/README.md`, `testing/k8s/README.md`.

- **A37: .NET demo cells retagged (2026-11-19, owner decision 8).** The
  .NET part of A37 is parked as `specs/dotnet-otel-helper/tasks.md` C20
  (ASP.NET Core and HttpClient `RecordException=false`) and C21 (gRPC server
  unhandled path). `testing/k8s/demo/expected.json`: `dotnet/d.http` is
  `xfail:A42` with `also_xfail: ["C20"]`, `dotnet/g.sentinel.app` is
  `xfail:C20`; reasons unchanged, so both stay strict XFAIL. The Go, Python
  and Node.js `xfail:A37` cells are not flipped: a k8s01 run decides them.
  `test_verify_demo.py` asserts the new tags.

- **A37 closed: demo HTTP and gRPC cells measured on k8s01 (2026-11-19).**
  A k8s01 demo run with Go, Python and Node.js images built from 3f36074
  (.NET unchanged) gave XPASS on the six strict `xfail:A37` cells
  (`python/d.grpc`, `python/d.http`, `python/g.sentinel.app`,
  `node/d.grpc`, `node/d.http`, `node/g.sentinel.app`; summary
  `NA 6, PASS 50, XFAIL 2, XPASS 6`), so `testing/k8s/demo/expected.json`
  marks them `pass` and no `xfail:A37` cell remains; the .NET cells keep
  `xfail:A42` + `C20` and `xfail:C20`. `testing/k8s/demo/test_verify_demo.py`
  moves its xfail examples to the .NET cells and asserts that the pre-A37
  Python and Node.js fixtures now judge FAIL (a regression fails the run).
  A first run judged `g.sentinel.app` XFAIL on spans of the replaced pods:
  check g's start-up scan covers every language's pod starts, so after a
  rolling update rotate the other languages too (`demo.sh delete --lang` /
  `apply --lang`) before measuring a hygiene cell. Task A37 in
  `specs/config-contract-v0.3/tasks.md` is done (.NET parked as C20, C21).

- **A36 closed: demo DB cells measured on k8s01 (2026-11-19).** A k8s01 demo
  run with images built from 84372c0 gave XPASS on the four strict
  `xfail:A36` cells (`go/d.db`, `go/g.sentinel.db`, `python/d.db`,
  `node/d.db`; summary `NA 6, PASS 46, XFAIL 8, XPASS 4`), so
  `testing/k8s/demo/expected.json` marks them `pass` and no `xfail:A36`
  cell remains. `testing/k8s/demo/test_verify_demo.py` moves its xfail
  examples to the `xfail:A37` cells and asserts that the pre-A36 Go and
  Node.js fixtures now judge FAIL (a regression fails the run). Task A36 in
  `specs/config-contract-v0.3/tasks.md` is done; SQL only (Redis: A52, AWS:
  A53).

- **Go demo images: build context includes `go/internal/` (2026-11-19).**
  The allowlists `go/demo/{api,backend,worker}/Dockerfile.dockerignore`
  gained `!go/internal/`; without it the demo images failed to build after
  A36 added `go/internal/exclog`. The other Go builds (`go/example/*`,
  `testing/k8s/images/go.Dockerfile`) use deny-list `.dockerignore` files
  and already included it.

- **Demo verifier: DB exception events (2026-11-19, A36 review ruling).**
  `testing/k8s/verify.py` `_d_db` accepts at most one `exception` event with
  `exception.type` only, or none (Python statement spans record none); the
  other checks stay. `expected.json` keeps its `xfail:A36` cells until a
  k8s01 run with the A36 images; ruling in `specs/demo-environment/design.md`.

- **Node.js: A21 keep-alive test no longer timing-dependent (2026-11-18).**
  `nodejs/packages/otel-helper/test/metrics.test.cjs` ("a client holding a
  connection … never keeps the process alive") measured the stalled
  client's close from `spawn()`, so a slow child startup failed it; it now
  measures from the child's exit (`closedAfterExit < 2_000`), which keeps
  the claim that the held connection does not outlive the process. Test only.
- **D16 parity cases (2026-11-18, design D16, R12, task A46).** Four new cases
  in `parity/cases.json` (391 cases): `http.server_5xx_error_type` (an HTTP
  SERVER span answering 500 carries `error.type=500`),
  `grpc.client_failed_precondition_error_type` (CLIENT `FAILED_PRECONDITION`,
  SERVER UNSET without `error.type`), `grpc.server_internal_error_type`
  (SERVER ERROR and CLIENT both `INTERNAL`) and
  `grpc.server_not_found_no_error_type` (no SERVER `error.type`, CLIENT
  `NOT_FOUND`). New fixture surface, documented in `parity/README.md`: the
  `http_server` input `response_status`, the snapshot fields
  `server_span_error_type` (`http_server`, `grpc_server`) and
  `client_span_error_type` (`grpc_server`), and the Echo methods
  `FailedPrecondition` and `Internal`. The four runners (Go, Python, Node.js,
  .NET) accept them and the four drivers implement them; .NET changes only its
  test harness and driver. Status `pass` in every language, each measured
  locally without the fake receiver (these cases need none); a mutated copy of
  the cases fails all seven `error.type` assertions in every language.
  Review round (2026-11-18; 393 cases): two negative cases,
  `http.server_4xx_no_error_type` (a 404 SERVER span has no `error.type`) and
  `grpc.server_ok_no_error_type` (a successful call leaves SERVER and CLIENT
  without it), `pass` in all four languages. The snapshot reports a
  non-string `error.type` as `<non-string:T>` (T `bool`, `int64`, `float64`
  or `slice`, the same in the four drivers), so an int64 500 never matches
  `"500"`. Every runner accepts `response_status` only as a JSON integer
  literal from 200 to 599 (`500.0` and `5e2` are rejected; Go decodes the
  raw case with `UseNumber`, Node.js reads the literal through the
  `JSON.parse` reviver source, .NET checks the literal text and an `int`
  read), with a unit test in each runner. Without `response_status` the
  `http_server` handlers run exactly as before. The mutation check covers
  the six cases (ten assertions) in every language. The release skill's
  .NET SDK-bump checklist says these cases pin upstream .NET behavior.

- **Demo verifier: check g bounded to the run window and startup minutes
  (2026-11-18, DE-D11 M7, owner decision option A).** `verify.py demo` check g
  and the Loki hygiene scan no longer read everything since the earliest pod
  start: they cover the run window plus the first 300 s after each pod's
  `status.startTime` and its latest container start (`scan_intervals`,
  `STARTUP_SCAN`); earlier restarts of the same pod get no interval. On pods about 14 h
  old the old scan meant about 10 000 trace fetches and about 19 minutes. A
  secret that shows up only in traffic outside both windows is no longer seen
  by `verify.py`; the run's own traffic covers every demo route. The
  name-filtered connection-time search is folded into the startup intervals.
  The three server-side run-token searches keep the full range. The detail
  line names the interval count instead of the connection-time root count.

- **Demo verifier on the Python and Node.js D16 run, and transport retries
  (2026-11-18).** `testing/k8s/demo/expected.json`: Python and Node.js `d.db`
  stay `xfail:A36` without the A44 reason (`db.response.status_code None`,
  `reason_notes`, `also_xfail`); the Node.js `ref` points at A36 and the D16
  section of `nodejs/HOW-TO.md`. Measured on k8s01, run `20261116t1812`,
  images `2eb28e6`: the failed `INSERT demo_python` and
  `pg.query:INSERT demo_node` spans carry `db.response.status_code=23505` and
  `error.type=23505`. The eight Python and Node.js Tempo fixtures were
  re-recorded read-only from that run (traces after 07:25 UTC, strings cut at
  240, not edited). `verify.py`: a backend request that fails in transport
  (`Unable to connect to the server`, `connection reset`, `TLS handshake
  timeout`, `i/o timeout`, or kubectl's own 60 s timeout) is tried up to three
  times, 1 s and 3 s apart; an HTTP error answer (`Error from server …`) never
  is. Check g fetches one trace per request from the earliest pod start, so a
  single dropped connection on a long-lived run no longer fails the cell. The
  `demo` tally line now counts pre-flight BLOCKED lines
  (`…; pre-flight BLOCKED 1; FAIL`).

- **Demo verifier on the Go D16 run (2026-11-18).** `testing/k8s/demo/expected.json`:
  Go `d.http` and `e.edge.db` are expected to pass, and Go `d.db` stays
  `xfail:A36` without the A44 reason. Measured on k8s01, run `20261116t1812`,
  images `ea25d10`: the api 500 SERVER span carries `error.type=500`, the
  `backend -> demo_go` edge has `connection_type=database`, and the failed
  `sql.conn.exec` span carries `db.response.status_code=23505`. The four Go
  Tempo fixtures in `testing/k8s/demo/fixtures/` were re-recorded read-only
  from that run (traces after 05:30 UTC, strings cut at 240, not edited). They
  replace the DE3 local smoke `smoke1116`, so `test_verify_demo.py` now uses
  that run for Go.

- **Demo apps on the A45 API (DE12a, 2026-11-17).**
  - **Go, Python, Node.js:** the demo apps use `otelhelper.WithSpan` /
    `staffops_otel_helper.traced` / `withSpan` on the owning spans only:
    backend `demo.order.process`, and api `demo.order.accept` on
    `unhandled`. That gives one ERROR record per failure.
    - The pinned `error.type` literals come from the per-error override.
    - The hand-written failure helpers are removed.
    - The Python worker no longer passes the arguments A45 rejects.
  - **.NET** (demo code only; the library is unchanged): it keeps
    hand-written marking, without the type-only `exception` event, and its
    failure records carry only `exception.*`.
  - **Propagating spans** (`demo.order.accept` on 422/409/502,
    `demo.drive`) are marked ERROR with `error.type` = the HTTP status and
    write no record.
  - **`verify.py demo`, check d:**
    - the owning span has an empty description and no exception event;
    - there is exactly one ERROR record per failure trace on or below the
      demo spans, on the owning span, with the pinned `exception_type` in
      all four languages;
    - the shape of the propagating spans is checked.

    The .NET Kestrel record (A37) and the d.db record are outside that
    budget.
  - **`verify.py demo`, check c:** the metric `error_type` equals the pinned
    literal.
  - Spec: dated DE-D8 note, DE-D7/D9/D11 updates, tasks row DE12a.

- **Demo DE7 and DE9 (2026-11-17).** Requests recalibrated from the live run
  (`testing/k8s/demo/demo.sh`): all four languages plus PostgreSQL and Redis
  now request 195 m CPU / 1056 Mi (was 450 m / 1424 Mi), memory limits ≥ 2×
  the measured maximum, no CPU limit. Grafana links checked read-only on the
  data side: Loki `trace_id` → Tempo, Tempo span → Loki (Grafana pads a
  leading-zero trace id to 32 hex, so the Loki query finds the records), and
  Prometheus exemplar → Tempo all resolve to the right trace and span.
- **Demo baseline on k8s01 (DE6, 2026-11-17).** Run `20261116t1812` with
  images `1d36be4`: `verify.py demo` over a 15-minute window gives NA 6,
  PASS 44, XFAIL 14 and exits 0 across Go, Python, Node.js and .NET; every
  xfail cell names its open task (A36, A37, A38, A40, A42, A44). The
  observability scorecard of the same window is ≈ 9.1/10 (log ↔ trace
  correlation, exemplars, custom metrics, ADR-014 errors). `expected.json`:
  Node.js `b.rpc_server` is `n/a:upstream-no-rpc-metrics` (the gRPC
  instrumentation emits no RPC metrics); the Go, Python and Node.js d.db cells
  also cite A44. A39 is closed: the Node.js demo trace holds the http SERVER,
  express and gRPC spans with a single `setup()` on the cluster.
- **`verify.py demo` (DE5; spec `specs/demo-environment/` DE-D10, DE-D11 r3.3,
  r3.6, r3.7).** `python3 -I testing/k8s/verify.py demo --run <id> [--langs]
  [--window 15m] [--settle 2m] [--expected] [--dry-run]` checks a live demo
  run read-only through the API-server service proxy: 16 cells per language
  (a logs → traces, b exemplars per metric, c custom metrics, d span sets
  demo/gRPC/HTTP/DB, e trace structure and service-graph edges, g secret
  hygiene and run-token sentinels), verdicts PASS / FAIL / XFAIL / XPASS / NA /
  UNEXPECTED / BLOCKED and a matrix; exit 1 on FAIL, XPASS, UNEXPECTED or
  BLOCKED, 2 on usage. Strict expectations in `testing/k8s/demo/expected.json`:
  an xfail cell names its task and the problems it owns (any other problem is
  FAIL), an n/a cell can require that its series exist. Pre-flight BLOCKED when
  exemplar storage is off or unreadable, and when the window starts < 60 s
  after the youngest app pod start. Ids are normalised (base64 / hex, zero
  padding) before any comparison; the Loki scan covers the line and every
  structured-metadata field; hits print kind, span id and field label only.
  `tools/spec_lint.py` checks the xfail tasks in `expected.json` (also
  `also_xfail`); `tools/trace_matrix.py` knows `DR<n>` ids. Fixtures: recorded
  Tempo traces of the four languages × four scenarios. New contract task A44
  (Go, Python, Node.js DB spans without `db.response.status_code`). Not yet
  run against the cluster (DE6).
- **Demo apps, r3.6 (scorecard of the first k8s01 run, 2026-11-16).** The
  worker waits before its first `demo.drive` until the api's `GET /health`
  answers 200, and the api answers 200 only when Redis is connected and the
  backend's `grpc.health.v1` answers SERVING (1 s timeout, 1 s cache,
  untraced); this removes the start-up connection errors the first run showed
  in its first 12 s. `XREADGROUP` runs untraced in every language (no root
  span per poll; the CONSUMER span and its `XACK` stay traced). The Node.js
  demo drops its A39 workaround and runs a single `setup()` now that the
  helper fix landed (e4378b9); core HTTP, express and gRPC spans are present.
  .NET adds `Grpc.HealthCheck` 2.62.0 for the api's readiness check.
- **Demo apps on Kubernetes (DE4; spec `specs/demo-environment/` r3.5).**
  `testing/k8s/build-demo.sh` builds the twelve images
  `otel-libs-demo-<lang>-<app>:<tag>` from a root `git archive HEAD`,
  `linux/amd64`, one at a time, with a `MIN_FREE_GB` guard; it never tags or
  pushes `latest` and never logs in (exit 4 when the registry refuses
  authentication). The default tag (`testing/k8s/demo/demo-tag.sh`) is the
  short sha of the newest commit that touches an image input (demo code, the
  helpers the images pack), so docs-only commits do not change it.
  `testing/k8s/demo/demo.sh apply --lang <l>|--all` runs worker, api and
  backend per language on the shared backing services with their run id:
  DE-D2 env, passwords as 0440 files with `fsGroup` = the image's user and
  least privilege (worker and api: Redis; backend: its `demo_<lang>` role),
  startup/readiness on api `GET /health` and backend `grpc.health.v1`, TCP
  liveness, Budget-table requests with a memory limit only. With the default
  tag it refuses before touching the cluster when an image does not exist.
  The K-D2 pre-flight covers the app pods (an `--all` that does not fit
  applies no app); `schedwatch.py` watches `FailedScheduling` during the
  rollout and after it, scales this apply's apps to 0 on a hit, and fails the
  apply when it could not read events at all. `delete --lang` removes one
  language's apps (waiting for the pods) and keeps the backing services.
  `testing/k8s/build-examples.sh` gains the same numeric disk guards. Tests:
  `test_demo_apps.py` (selector-exact fake kubectl; a sentinel proves usage
  errors never reach a cluster), `test_schedwatch.py`. Applied on k8s01
  2026-11-16 (tag `d39da6b`, run `20261116t1812`): 12 app pods Ready, 0
  restarts.
- **Demo apps in all four languages (DE3a–DE3d; spec `specs/demo-environment/`
  r3.5).** `go/demo/{worker,api,backend}` (+ `internal/demokit`),
  `python/demo/`, `nodejs/demo/` (its own package and lockfile, outside the npm
  workspace; images pack the workspace helper over the `0.3.0-rc.1` pins and
  fail the build if the installed tree drifts from the lock) and
  `dotnet/demo/` (net10.0, project references, outside the solution and every
  pack/release job). Each worker drives a fixed cycle of `ok`,
  `business_error`, `db_error` and `unhandled` orders at a fixed rate in a
  root span `demo.drive` → api (HTTP; Redis quote cache; gRPC) → backend
  (`demo.order.process`, PostgreSQL through the `-sql` extensions) → a Redis
  Stream PRODUCER span; the worker's CONSUMER span has the producer as parent
  and as its one link and acknowledges inside it. Failures follow ADR-014 by
  hand: the owning demo span is ERROR with `error.type` and one event with
  `exception.type` only; message and stack trace go to an ERROR log inside
  that span; run tokens appear only in logs. Custom metrics
  `demo.orders.processed` (`{order}`) and `demo.order.duration` (`s`) carry
  `demo.scenario`, `demo.outcome` and, on failures, `error.type`. Pinned
  conventions (DE-D7 r3.4/r3.5): run id from `otel_libs.run` in
  `OTEL_RESOURCE_ATTRIBUTES`; order ids `ok-`/`ord-<seq mod 500>`, the backend
  inserts `dup-<run>`; 422/409 for the business codes, 502 for other gRPC
  failures, cache and publish failures only WARN; passwords only from
  `DEMO_*_PASSWORD_FILE`; schema from `DEMO_SCHEMA_FILE`; `GET /health` and
  `grpc.health.v1`. Images: repository-root context with per-Dockerfile
  allow-lists, linux/amd64, non-root, base images by digest (Python from a
  hashed lock, build tools included). Gates: CI jobs `demo-python`,
  `demo-dotnet`, `demo-node`, `demo-go-images`, `go/demo` in the go-test and
  govulncheck loops; `testing/verify.sh` steps `demo-node`, `demo-python`,
  `demo-dotnet` (`demo-go` now runs with a 4 GiB tmpfs). Tests: Go
  `go test -race`; Python 72 (99.8 %); Node.js 63 (`lib/` 100 %); .NET 106
  (95.5 %). Local smokes against PostgreSQL 17.11, Redis 7.4.12 and a
  Collector showed one trace per request across the three services in every
  language and 0 secret hits. Measured gaps, recorded as tasks for DE6's
  strict xfail cells: Go DB spans keep `dup-<run>` (A36) and lack
  `db.namespace` (A38); Go HTTP server spans have no `error.type` on 5xx (new
  A40); framework server spans keep exception detail (A37: ASP.NET Core,
  express `request handler`, Python aio gRPC `AbortError`); the .NET api's
  gRPC-client exemplars point at unexported spans (parked .NET item). The Go
  demo turns off go-redis maintenance notifications (Redis 7.4 answers
  `CLIENT MAINT_NOTIFICATIONS` with an error span). The Node.js demo works
  around A39 (new task) with `setup()` → `shutdown()` → `setup()` and one
  shared `service.instance.id`; the workaround goes when A39 lands.
- **Demo environment, shared contract and backing services (DE1, DE2;
  spec `specs/demo-environment/` r3.3).** `demo/proto/otellibs/demo/v1/demo.proto`
  (`demo.v1.OrderService`: `PlaceOrder`, `GetOrder`) and
  `demo/sql/schema.sql` (table `orders`; a `BEFORE INSERT` trigger raises
  SQLSTATE 23505 `duplicate order <id>` for ids `dup-%`, so the duplicate
  path needs no seed row; an advisory lock makes concurrent backend start-ups
  safe) are shared by the four languages' demo apps. Go stubs are committed in
  `go/demo/gen/` (separate module `go/demo`, `replace` to the local helper);
  `go/demo/gen.sh check` (Docker, pinned protoc v36.2 by SHA-256) fails on
  drift, in CI (job `demo-go-stubs`) and in `testing/verify.sh` (steps
  `demo-go`, `demo-tests`). `testing/k8s/demo/demo.sh` (`apply`, `render`,
  `delete --lang <l>`, `delete --all`) runs PostgreSQL 17.11 and Redis 7.4.12
  by digest in `dev-otel-libs` only (other targets refused unless
  `DEMO_ALLOW_OTHER_TARGET=1`): passwords generated at `apply` that live until
  `delete --all`, SCRAM-SHA-256 verifiers computed by a stdlib helper reading the
  password on stdin (`scram.py`, RFC 7677 vector tested), Redis `requirepass`
  from a Secret-mounted `redis.conf`; no backing-service container gets a
  password through `env` (PostgreSQL reads `POSTGRES_PASSWORD_FILE`, the Redis
  probes read a mounted file), a resource pre-flight (`preflight.py`), an init
  check (no restart, four roles), and a re-`apply` that reuses running
  services (a different explicit `RUN` is refused).
  Measured on k8s01 on 2026-11-16 (run `20261116t1802`): each `demo_<lang>`
  role reaches only its own database through the Service and a wrong password
  is denied; upserts repeat cleanly and `dup-x` fails with 23505; Redis answers
  `NOAUTH` without the password; 0 secret values in pod specs, annotations,
  `kubectl logs` or Loki. The image trusts loopback inside the PostgreSQL
  container only (recorded in DE-D13). The demo apps follow (DE3).
- **Node.js: intermittent hang of the `-redis` tests fixed (test-only; no
  library change).** The real-Redis scenario
  (`packages/otel-helper-redis/test/fixtures/scenario.cjs`) published on one
  connection without awaiting `subscribe()` on another; Redis does not order
  commands across connections, so a PUBLISH that arrived first was dropped
  and `server.test.cjs` waited for the message forever with two node-redis
  sockets open. This hung the Node 22 leg of the `dotnet/v0.3.0-rc.2` tag run
  until the 30-minute job timeout. Measured 2026-11-16 on Kubernetes against
  `redis:7.4.12-alpine`: the unawaited pattern lost 19 of 500 messages (0 of
  500 awaited, 0 against the in-process RESP fake); the `-redis` test script
  hung 2 of 40 runs on Node 22.23.4, both in `server.test.cjs` with exactly
  those two sockets open. The scenario now awaits the subscription and asserts
  that PUBLISH reached one subscriber; it, `server.test.cjs` and the re-setup
  test of `redis.test.cjs` close every client in `finally`. Safety net: every
  Node.js test script (and `test:parity`) runs `node --test
  --test-timeout=300000`, and the CI test step has `timeout-minutes: 10`. On
  Node 22 the timeout bounds a whole test file and kills its process (the old
  race, rerun with a 180 s value, failed as `not ok - test/server.test.cjs` in
  182 s); on Node 24 and 26 it bounds each test, and the process stays up while
  it holds open handles, so the step timeout covers that case
  (`nodejs/TESTS.md`).
- **A30 owner rulings of 2026-11-06 and 2026-11-08.** Node.js: `httpOptInMetrics` / `OTEL_HELPER_HTTP_OPT_IN_METRICS`
  accepted and resolved (`Resolved.httpOptInMetrics`) with no effect —
  instrumentation-http 0.300 has no opt-in instruments
  (`skip:no-upstream-node-http-opt-in-metrics`; one INFO line when it is on);
  `-aws` names every SDK call span `<Service>.<Operation>` (core
  `dbTracerProvider` option `spanKind`; kinds PRODUCER on SQS/SNS send and
  publish, CONSUMER on SQS receive, CLIENT otherwise, owner amendment
  2026-11-08), adds `messaging.operation.name` on SQS and SNS spans, and maps the RPC
  keys by `OTEL_SEMCONV_STABILITY_OPT_IN` (`rpcMode`); `server.address`/`port`
  stay absent (a documented gap, owner Q4 (a)); `-sql` writes the legacy
  `db.statement` in the legacy-keys mode, also when pg sets `db.query.text`
  after start (coordinator decision Q5). **Node.js upgrade note:** AWS span
  names `<queue> send` / `<queue> receive` / `<topic> send` / `<function>
  Invoke` become `<Service>.<Operation>` (kinds unchanged). **Trace-derived
  telemetry (Node.js):** spanmetrics `span_name` series change with the AWS
  and gRPC names (`grpc.pkg.Svc/Method` → `pkg.Svc/Method`); Collector `filter`
  / tail-sampling rules and TraceQL on those names (`grpc.grpc.health…`, `<queue>
  send`) stop matching; DynamoDB `db.system.name` becomes `aws.dynamodb`, and the
  service-graph node does not change in the default dup mode: Tempo and the
  Collector take the first of `db.namespace` (the table name, when the call has
  one), `db.name`, `db.system`, `db.system.name`. It moves from `dynamodb` to
  `aws.dynamodb` only in the stable `database` mode for calls without a table;
  kinds, and so edge types, stay as they were.
  New snapshot fields `resolve.http_opt_in_metrics` (code key
  `http_opt_in_metrics`) and `grpc_server.client_span_name`, and new
  `http.opt_in_metrics_*` and `grpc.*` cases (.NET `xfail:C11`, body size
  `skip:no-upstream-dotnet-http-body-size`; Go
  `skip:no-upstream-go-otelhttp-active-requests` for active requests).

- **A30 instrumentation parity backlog (contract task A30, 2026-11-05).** Node.js: instrumentation-grpc is
  bound to `grpcNamingTracerProvider`, so its spans start as
  `<service>/<method>` (was `grpc.<service>/<method>`) and the health sampler
  matches `grpc.health.v1.Health/` as in Go and Python; `-redis` writes the
  legacy `db.statement` (= `db.query.text`) in the legacy-keys mode (core
  `dbTracerProvider` option `legacyStatement`); `-aws` maps DynamoDB
  `db.system.name` `dynamodb` → `aws.dynamodb` (the legacy `db.system` stays
  `dynamodb`); `REDACTED_QUERY_PARAMS` gains `access_token`,
  `X-Goog-Credential` and `GoogleAccessId` and is passed to
  instrumentation-http as `redactedQueryParams` / `redactedQueryParamsServer`.
  **Node.js upgrade note:** queries on `grpc.pkg.Svc/Method` span names and on
  `db.system.name="dynamodb"` must use `pkg.Svc/Method` and `aws.dynamodb`.
  New parity snapshot field `server_span_name` (Go, Python and Node.js
  drivers) and case `grpc.server_span_name_semconv` (358 in total; .NET
  `xfail:C11`). The owner questions of this round (HTTP opt-in metrics, AWS
  RPC keys, AWS messaging span kinds and names, Node AWS
  `server.address`/`server.port`) were ruled on 2026-11-06 and 2026-11-08 (entry
  above).

- **A29 final round (2026-11-05, after two confirmation passes).** In Go,
  Python and Node.js the masked header values are the union of the values
  captured when setup builds the exporters and the variables' current values
  (deleting or rotating `*_HEADERS` after setup no longer unmasks what the
  exporters still send); masking marks every occurrence of every form,
  overlapping ones included, and replaces each marked run by one `<redacted>`;
  a leading auth-scheme name (`Bearer`, `Basic`, `Digest`, `Negotiate`) is not
  masked on its own. Node.js caches the forms per header set. Go: an error
  whose gRPC status carries details is always rewrapped; the chain walk visits
  each pointer error once (a self-referencing chain no longer runs forever);
  `errors.As` fails for every typed error of the sanitized chain, documented.
  Fixture: `metrics.port_prometheus_port_both_invalid` counts the echoed
  values, not the fallback wording.
- **A29 fix round (2026-11-05; observability, code-review and dev reviews,
  no BLOCKING).** 15 more parity cases (357 in total): the token-only and
  overlapping-value echo cases (`export.http_error_reason_token_header_values_masked`,
  `export.grpc_error_token_header_values_masked`,
  `export.grpc_error_overlapping_header_values_masked`), three gRPC path cases
  (schemeless, skipped invalid value, http/protobuf not warned) and nine
  `metrics.port_prometheus_*` cases; the two error-text cases gain a
  body-only marker and positive controls, the path cases match the variable on
  the warning line. fakeotlp: `x-parity-echo-error=token` echoes only the
  credential (HTTP reason phrase, gRPC message), and the 400 body carries
  `parity-body-marker`. New fixture `code` key `prometheus_metrics_port`.
  Node.js (unreleased since `0.3.0-rc.1`): `maskLiterals` replaces every form
  in one pass, longest first (insertion order let `team` leave
  `<redacted>-secret-token`), adds the token parts, the form-encoded and the
  HTML-escaped forms, and trims header values with the contract set; the
  bind-failure record and the worker/cluster notices name the option or
  variable that set the port (and `OTEL_EXPORTER_PROMETHEUS_HOST`).
- **A29 parity cases and Node.js alignment (contract task A29, 2026-11-05;
  not yet independently reviewed).** 18 parity cases (342 in total):
  `export.http_error_body_header_values_not_logged`,
  `export.grpc_error_details_header_values_masked`,
  `export.grpc_endpoint_path_ignored_warned`,
  `export.grpc_per_signal_endpoint_path_ignored_warned`,
  `export.grpc_code_endpoint_path_ignored_warned`,
  `export.grpc_endpoint_root_path_not_warned`, eleven
  `metrics.port_prometheus_*` and `metrics.listener_prometheus_host_loopback`
  (.NET `xfail:C8`, `xfail:C7b`, `xfail:C12`). The `resolve` snapshot gains
  `prometheus_metrics_host` in the three runners. fakeotlp answers a request
  carrying `x-parity-echo-error` with an error echoing its `x-parity-*`
  headers (HTTP 400 JSON body, gRPC `INVALID_ARGUMENT` message). Node.js
  (unreleased since `0.3.0-rc.1`, a behavior change for rc.1 users): the same gRPC path warning (`otlp.ts`), `OTEL_EXPORTER_PROMETHEUS_PORT`
  / `_HOST` (`metrics-endpoint.ts`, new `Resolved.prometheusMetricsHost`),
  SDK error text unchanged (B14 already drops bodies and masks the header
  values). Specs: three Deferred rows of `specs/config-contract-v0.3/tasks.md`
  promoted to A29; the .NET Phase C decision O10 (a) superseded (C12 honors the
  Prometheus variables).
  Measured 2026-11-05: the 18 cases pass in Go, Python (3.13 latest; 3.10 and
  3.13 lower) and Node.js (24, 22.15.0, 26); with Go's sanitizer disabled, or
  Python's filter not installed (sdk 1.45), the error-text cases fail. Existing
  tests updated to the new rule: Go `TestResolveEndpoint`,
  `TestResolveEndpointA17Rulings` and
  `TestSetup_SDKDoesNotEchoMalformedResourceItems`, Python `test_shims` logger
  scan, the Node.js `Resolved` key list.
- **Node.js workspace scaffolding (Phase B, tasks B1a–B1c; not released).**
  `nodejs/` is an npm workspace (private root, committed `package-lock.json`,
  `npm ci --ignore-scripts`, engines `>=22.15.0`) with placeholder packages
  `@staffops/otel-helper` (subpaths `/hooks`, `/register`, `/testing`) and
  `@staffops/otel-helper-{aws,redis,sql,pino,winston}` (factories throw
  "not implemented yet (task B10x)"). TypeScript 6.0 compiles once to CJS; a
  hand-written ESM wrapper re-exports it, so `require` and `import` share one
  state on `Symbol.for('staffops.otel-helper.state.v1')` (a test asserts it).
  `/hooks` installs import-in-the-middle (`^3.5.3`) sync hooks where
  supported, else `module.register`; it skips Node's internal hooks thread,
  and under `--eval`/`--print` (iitm sync hooks crash there) it uses the async
  loader, or on Node >= 26 no ESM hook plus one diagnostic line. The shared
  state never throws: an unreadable, foreign or other-version slot makes the
  copy inactive with one diagnostic line. Dependencies: OTel JS `~3.0.0` /
  `~0.300.0`, `@opentelemetry/api` peer `>=1.10.0 <1.11.0` (what the SDK
  declares); the install test asserts one copy of api, core, instrumentation,
  otlp-grpc-exporter-base, grpc-js and import-in-the-middle. Checks: eslint + typescript-eslint, `tsc --noEmit`,
  publint, `@arethetypeswrong/cli`, `node:test` + c8 (≥ 90% lines per
  package). Compose `fakeotlp-node` / `node-tests`, `testing/verify.sh` step
  `node`, CI jobs `node-test` (22.15.0, 22, 24, 26) and `node-api-range`. The
  B1c go/no-go spike and its findings: `specs/nodejs-otel-helper/spike-B1c.md`.
- **Node.js parity runner (Phase B, task B2; not released).**
  `nodejs/test/parity/` ports the Python runner to `node:test`
  (`runner.test.cjs` + `harness.cjs`: env reset, placeholders, `_dest_ips`,
  matcher, well-formedness, strict xfail, `PARITY_REQUIRE_FAKEOTLP`,
  `PARITY_RELEASE`) and adds `driver.cjs`, one child process per case with every
  kind wired against the planned helper API (`fork` via `cluster.fork()`); a
  kind whose helper API does not exist yet reports `adapter_pending` naming its
  task. It runs inside the core package's `npm test`, so its children count
  towards the c8 gate. Every `nodejs` status in `parity/cases.json` moved from
  `skip:phase-b` to `skip:B<n>-<reason>` (the task that will flip it), except
  the two gRPC RPC-metrics cases: `skip:no-upstream-rpc-metrics`, as Python.
  The diagnostics sink now receives `(line, {origin: 'helper'|'diag', level})`
  (design D-JS5): `helper_log` is origin `helper` only, `diagnostics` warn and
  above plus process warnings. Root devDependencies `express` and
  `@grpc/grpc-js` (test-only, owner-approved). Text matchers apply to strings
  only and regexes compile with the `u` flag in the Node runner (Go/Python
  follow-up in the config-contract tasks).
  `tools/trace_matrix.py` reads `JS<n>` ids and Node test files
  (`nodejs/**/test/**`, `test(`/`it(`/`describe(`); `JS2`–`JS10` are
  allow-listed with their owner task. Node 26 refuses an IP literal as TLS
  ServerName (spike F5), so the Node runner reaches the fake receiver by DNS name
  (`fakeotlp` / `fakeotlp-tls`, new certificate SAN, `extra_hosts` in compose,
  `/etc/hosts` in CI); Go and Python keep the IP addresses (design D-JS14).
- **Node.js resolver, resource and diagnostics (Phase B, task B3; not
  released).** `@staffops/otel-helper` exports `setup(options?)` (synchronous,
  idempotent: first call wins, returns a frozen `Resolved` with `serviceName`,
  `environment`, `serviceInstanceId`, `debug`, `logLevel`), `shutdown(timeoutMs?)`
  (one ref'd deadline, clamped to 2^31-1 ms, cleared when providers finish;
  cached promise; a synchronous provider throw is reported as an
  `AggregateError`; the next `setup()` rebuilds) and `defaultLogLevel(env, debug)`;
  `/testing` adds `getResource()` and a `reset()` that unregisters what the
  helper registered. Identity follows the 0.3 contract and the D1 rulings dated
  2026-10-29: `service.name` code option > code `resourceAttributes` >
  `OTEL_SERVICE_NAME` > `OTEL_RESOURCE_ATTRIBUTES` > `SERVICE_NAME` > SDK
  `unknown_service:<argv0>` + warning (no warning for a code-only attribute);
  `deployment.environment.name` code > `OTEL_RESOURCE_ATTRIBUTES` >
  `ENVIRONMENT` > absent + warning (ADR-003, unknown values verbatim);
  `service.instance.id` per-process UUID unless set (D4); blank identity values
  count as not provided; trim set ` \t\n\r\v\f`. The helper parses
  `OTEL_RESOURCE_ATTRIBUTES` itself (blank items ignored, trimmed after
  decoding, malformed, empty-key or badly encoded items warned by position,
  never by value); the resource is `defaultResource()` plus those attributes,
  no detectors (D-JS4). Log level per R4 (`minimumLogLevel` option wins).
  Deprecated `SERVICE_NAME`, `ENVIRONMENT`, `OTEL_HELPER_SAMPLE_RATIO`,
  `OTEL_HELPER_DISABLED_SIGNALS` warn once per process;
  `OTEL_HELPER_EXTRA_INSTRUMENTATION` is accepted with no effect and a warning
  (as Go G9). Invalid code options throw a `TypeError` naming the option
  (unknown keys included; `undefined` = not set); options are read once into a
  frozen snapshot; environment problems only warn, echoed values cut to 64
  characters. A stderr `DiagLogger` forwards OpenTelemetry SDK messages to the
  helper's sink (`origin: 'diag'`, one bounded, escaped record each) at WARN, or
  `OTEL_LOG_LEVEL` when set (unknown values warn and use WARN);
  `installDiagLogger: false` opts out (and removes a logger an earlier setup
  installed). `setup()` registers the `AsyncLocalStorageContextManager` and a
  `TracerProvider` with the resource and the optional `spanProcessors`, no
  exporters yet (B4); a foreign global TracerProvider or context manager is
  detected first and kept, with one warning each. An inactive copy (another
  helper version owns the process) resolves without the per-setup warnings and
  installs nothing. The 27 identity, environment, log-level and deprecation
  cases of `parity/cases.json` now pass for `nodejs`; 17 new cases (204 in
  total) cover the D1 identity/`OTEL_RESOURCE_ATTRIBUTES` rulings — `nodejs`
  pass, Go/Python `xfail:A16` except the ones they already pass (Go 3,
  Python 4). New D-JS14 rows: per-setup identity warnings, `telemetry.sdk.*`
  override direction and schema URL, `unknown_service` suffix. `JS3`/`JS4` left
  `tools/trace-allow.txt`.
- **Identity/resource rulings in Go, Python and Node.js (task A16).** No
  fixture status says `xfail:A16` any more: Go 13 of the 14 Go cases pass
  (`identity.blank_env_environment_absent` is
  `skip:no-upstream-go-resource-env-merge`), Python all 13. Six new cases
  (210 in total): `resource_attributes.telemetry_sdk_{env,code}_ignored`
  (all three keys), `resource_attributes.unicode_space_key_verbatim` (Go
  skip, same reason), `resource_attributes.code_empty_key_fails`,
  `resource.detector_var_ignored_warned` (Go `skip:no-detector-variable`)
  and `resource_attributes.proto_key_kept` (Node
  `skip:no-upstream-resource-proto-key`: `@opentelemetry/resources` 3.0
  drops a `__proto__` key in `Resource.attributes`; new D-JS14 row). Node.js
  follows the same rules: `telemetry.sdk.*` always from the SDK (code value
  warned once), schema URL `https://opentelemetry.io/schemas/1.43.0`,
  `OTEL_NODE_RESOURCE_DETECTORS` beyond `env`/`serviceinstance`/`none`
  ignored and warned once, identity and parse warnings once per process, and
  `__proto__` kept as an ordinary key up to the SDK resource. Two D-JS14 rows
  removed (`telemetry.sdk.*` direction, per-setup warning cadence).
- **Node.js endpoint rulings of the A17 refutation (not released).** The host
  is checked by the contract's one host rule instead of being compared with
  WHATWG `URL` output: RFC 3986 reg-name bytes (`a{b`, `"h"` invalid), a host
  ending in a number must be a canonical dotted quad (`127.1` no longer becomes
  `127.0.0.1`; it is invalid), IPv6 kept as written and lowercased
  (`[::ffff:127.0.0.1]` no longer becomes `[::ffff:7f00:1]`); WHATWG
  `domainToASCII` is used for non-ASCII hosts only. An invalid `%` escape in an
  http/protobuf path is invalid (`checkCodeOtlp` now uses the resolved
  protocol). An opaque value renders as `unix:` only; `%40` in a path counts as
  `@`. D-JS14 host-normalization row superseded. Final review round: `domainToASCII` runs on the
  host plus a guard label, so its WHATWG IPv4 parsing no longer turns fullwidth
  `１２７.１` (or `２１３０７０６４３３`, `０１.２.３.４`) into a valid address — the
  one host rule rejects them as in Go and Python. Final review round: with an `@` (or `%40`) in the path or query every
  diagnostic shows only `<scheme>://` (`<schemeless endpoint>` for a schemeless
  value) — `http://user:1234/x@host` used to show `http://user:1234`; a
  non-ASCII host with an empty label or over 253 characters after punycode is
  invalid; a dotted quad with one trailing `.` (`10.0.0.1.`) is accepted; an
  http/protobuf value with an invalid path escape renders as
  `<unparseable URL>`.
- **Node.js OTLP endpoint, protocol and TLS-setting resolution (Phase B, task
  B4a; not released).** `setup()` accepts `otelEndpoint`, `tracesEndpoint`,
  `metricsEndpoint`, `logsEndpoint`, `otlpProtocol` and `insecure`, and
  `Resolved` gains `otlp` (per signal: `protocol`, `url`, `grpcTarget`,
  `insecure`, `source`, `ignoredTlsVariables`; `undefined` = no OTLP exporter).
  Resolution only — exporters are built from it in B4b. The contract D1 rows
  apply (Go's `go/endpoint.go` is the closest reference; the D1 rows dated
  2026-10-29 record where Go and Python still differ, task A17). Endpoints are
  split by RFC 3986, then checked against WHATWG `URL`, which must agree on
  host and port: a backslash, an empty authority, a schemeless value starting
  with `/`, a percent-encoded byte, space or zone id in the host, or a port
  outside 1–65535 make the value invalid; leading-zero ports compare
  numerically; path escapes are kept verbatim; an empty `?`/`#` is removed
  with the userinfo/query warning (once per variable and value, not per
  signal); an `@` in the path or query warns naming the variable only. OTLP is
  configured per signal (code per-signal > code
  generic > env per-signal > env generic; an unparseable env value warns and
  falls back to the next level, an unsupported or opaque scheme leaves the
  signal unconfigured); schemeless `host:port` → `https://` (`http://` with
  `INSECURE=true`) + default port, deprecated for `http/protobuf` (once per
  process); portless gRPC URL → `:4317` + warning; an explicit scheme-default
  port is kept (`http://h:80` → gRPC target `h:80`, which WHATWG `URL.host`
  would drop and grpc-js would dial on 443); `http/protobuf` generic endpoints get
  `/v1/<signal>`, per-signal ones keep their path; userinfo, query and
  fragment are removed and never echoed; a control character makes the value
  `<unparseable URL>`; IPv6 brackets are kept. WHATWG host normalization
  remains (lowercase, punycode, IPv4 shorthand, IPv4-mapped IPv6; D-JS14). Protocol: code > per-signal env >
  generic env > port-4318 inference (INFO once per setup) > `grpc`;
  `http/json` and unknown env values warn and are ignored. `INSECURE` uses the
  boolean grammar (garbage warns, reads false); contradicting a URL scheme
  warns and the scheme wins; TLS file variables with a plaintext endpoint are
  warned by name only. Code values fail fast with a `TypeError` naming the
  option (unusable endpoint, unknown `otlpProtocol`, `insecure` contradicting
  a code URL); an empty string is not set. A global API registry whose
  `version` differs from the exact version of the `@opentelemetry/api` copy the
  helper loads (the API registers only into a registry of its own exact
  version) is now reported with the required version and left alone; a
  registration the API refuses anyway is reported too. The 12 `nodejs: skip:B4a-…` cases
  pass on Node 22.15.0/22/24/26; new case `export.grpc_http_explicit_port_80`
  (Go and Python pass, Node `skip:B4b-otlp-endpoint` until the exporters
  exist). Five D1 rulings from the B4a review (2026-10-29, task A17 for
  Go/Python): an unparseable `INSECURE` warns without an endpoint; a control
  character beats an opaque scheme (invalid, fall back); an empty code
  `otlp_protocol`/`compression` is not set; a port outside 1–65535 is invalid
  (Node now also rejects port 0, which WHATWG URL accepts); an unparseable
  endpoint is always shown as `<unparseable URL>` (Node: also schemeless
  values such as `collector:abc`). Twelve cases cover them: Node `pass`
  (`config.code_empty_compression_not_set`: `skip:B4b-otlp-compression`),
  Go/Python `xfail:A17` where they diverge. Twenty-one more cover the
  refutation rulings (RFC 3986 parsing, leading-zero ports, host characters,
  empty query/fragment, `@` in the path, warning dedupe): Node `pass`, Go
  `xfail:A17` ×7, Python `xfail:A17` ×15. Six more from the re-review (250 in
  total): `redaction.credentials_in_path_never_echoed` (Go `xfail:A17`) —
  diagnostics drop an endpoint's path when the path or query holds an `@`,
  and an opaque value is cut before its last `@`; a backslash in the path
  (env + code) and IDN rulings — hosts punycoded, a host failing IDNA invalid
  (`endpoint.idn_host_punycoded`, `endpoint.idna_failure_invalid` + code
  variant) — Go and Python `xfail:A17`.
- **Endpoint rulings in Go and Python (task A17).** No fixture status says
  `xfail:A17` any more: 48 statuses flipped to `pass` on 35 cases (Go 19,
  Python 29). New case `export.http_path_escape_verbatim`: the generic
  endpoint path `/a%2Fb` must reach the receiver as `/a%2Fb/v1/<signal>` —
  Python `pass`, Go `skip:no-upstream-go-http-raw-path` (exporter decodes the
  path), Node `skip:B4b-otlp-endpoint`. Nine more from the refutation round
  (260 in total), `pass` in Go, Python and Node: `endpoint.port_long_digits`,
  `endpoint.idn_deviation_char`, `endpoint.idn_zwj_invalid`,
  `endpoint.http_path_invalid_escape` + `config.code_http_path_invalid_escape_fails`,
  `endpoint.ipv4_shorthand_invalid`, `endpoint.ipv4_octet_out_of_range_invalid`,
  `endpoint.host_non_regname_invalid`, `redaction.opaque_scheme_renders_scheme_only`. Final review round (266 in
  total): `endpoint.ipv4_fullwidth_shorthand_invalid` and
  `redaction.at_in_path_numeric_password_prefix` (`pass` everywhere), and the
  wire-level twins `export.ipv4_shorthand_falls_back`,
  `export.ipv4_octet_out_of_range_falls_back`,
  `export.host_non_regname_falls_back`,
  `export.ipv4_fullwidth_shorthand_falls_back` (Go/Python `pass`, Node
  `skip:B4b-otlp-endpoint`), which assert that traces reach the generic
  endpoint. `testing/fakeotlp` records the
  path as sent (`raw_path`, `net/url` `EscapedPath`), and the three parity
  runners expose it as a record field.
- **Node.js OTLP exporters for traces, metrics and logs (Phase B, task B4b;
  not released).** `setup()` now builds the OTLP exporters (gRPC and
  http/protobuf) of every configured signal, a `BatchSpanProcessor`, a
  `PeriodicExportingMetricReader` (interval 30 000 ms until B4c) and a
  `BatchLogRecordProcessor`, and registers the global `MeterProvider` and
  `LoggerProvider` (a foreign one is kept and reported); `shutdown()` flushes
  the three providers. Every helper-owned value is passed explicitly — URL or
  gRPC `host:port` target, headers, timeout, compression and, for gRPC,
  channel credentials — and the helper-owned
  `OTEL_EXPORTER_OTLP[_<SIGNAL>]_{ENDPOINT,HEADERS,TIMEOUT,COMPRESSION,PROTOCOL,INSECURE}`
  variables are hidden from `process.env` while the exporters are built
  (restored in `finally`, also when construction throws); the certificate and
  client key/certificate variables stay visible. New options
  `exportTimeoutMs` (integer ms in [1, 86 400 000]; larger values fail fast —
  Go and Python accept them, D-JS14) and `compression` (`gzip`/`none`, empty =
  not set); `Resolved.otlp[signal]` gains `timeoutMs` and `compression`
  (headers stay out of `Resolved`). Headers, timeout and compression follow the
  contract D1 rows as in Go (key grammar, last wins, whole-value decoding,
  control characters skipped, warnings by position only; plain-decimal ms
  clamped to [1 ms, 24 h]; case-insensitive `gzip`/`none`, default `gzip`). A
  header value gRPC metadata or Node's HTTP layer cannot carry is skipped with
  a warning naming the variable and position. The batch processors use an
  explicitly set `OTEL_BSP_EXPORT_TIMEOUT`/`OTEL_BLRP_EXPORT_TIMEOUT`, else the
  resolved OTLP timeout; the metric reader's is capped at the interval with a
  warning. `OTEL_BSP_*`, `OTEL_BLRP_*` and the attribute/span/log-record limit
  variables (which SDK 3.0 no longer reads) are read by the helper with the
  specification defaults; invalid values warn. gRPC credentials are built by
  the helper (no lazy env TLS read): an unreadable TLS file is ignored with a
  warning naming the variable (never the path), a CA file without a parseable
  certificate falls back to the system roots, only one of client key/certificate
  gives server authentication only, credentials the TLS layer rejects fall
  back to the system roots, and a TLS IP-literal target is warned (Node 26
  refuses an IP as TLS server name). A failing exporter construction is
  reported and that signal is not exported; `setup()` does not throw. The 84
  `nodejs: skip:B4b-…` cases pass on Node 22.15.0/24/26 (including the A17
  export twins and `export.http_path_escape_verbatim`). New cases (268 in
  total) `export.grpc_certificate_unreadable_falls_back` and
  `export.grpc_certificate_not_pem_falls_back` pass in Go, Python and Node. A
  key-without-certificate case was not added: Go ignores the incomplete pair
  silently while Python's grpc aborts the process — open, needs a ruling.
  **Fix round (B4b review, contract task A18):** the TLS files are read and
  validated by the helper for both protocols (per-signal then generic, the
  pair checked with `tls.createSecureContext`, a pair gRPC still rejects
  retried with the CA only, then the system roots; http/protobuf gets them
  through `httpAgentOptions`) and every TLS variable is masked too; the
  resolved OTLP timeout is the deadline of BSP, BLRP and reader
  (`OTEL_BSP/BLRP/METRIC_EXPORT_TIMEOUT` warn and are ignored); the
  metric-reader cap warning names the timeout's source; `exportTimeoutMs`
  accepts finite values in [1, 86 400 000] (decimals allowed);
  `Resolved.otlp[signal].timeoutSource` is new; decoded header values must be
  printable ASCII (warned as `item #N`, the env position); a value-length
  limit of 0 and a batch size above the queue size warn. The gRPC exporter
  packages are loaded only when a gRPC signal is configured, so
  `require('@staffops/otel-helper')` no longer loads `@grpc/grpc-js`; each
  signal's exporter and processor/reader are built under one `tryBuild`
  (a built exporter is shut down if its processor fails); exporter
  diagnostics are written after the environment is restored; HTTP headers
  use a null-prototype object; the `shutdown()` `AggregateError` names the
  providers that failed and the first reason. Ten new cases (278 in total)
  pass in Go, Python and Node. Final round: the batch-size warning names both
  variables (contract row "Batch size above queue size"); Python keeps a
  non-zero per-signal value-length limit when only the generic one is 0; Go
  reads any spelling of 0 (`00`) for the log limit. Three more cases (281 in
  total): `config.attribute_value_length_limit_zero_signal_wins`,
  `config.bsp_batch_size_above_queue_clamped`,
  `config.blrp_batch_size_above_queue_clamped`.
- **Node.js exporter lists, console exporters, `OTEL_SDK_DISABLED`,
  `OTEL_CONFIG_FILE` and the metric export interval (Phase B, task B4c; not
  released).** `OTEL_TRACES_EXPORTER`, `OTEL_METRICS_EXPORTER` and
  `OTEL_LOGS_EXPORTER` are parsed as in Go and Python: comma-separated,
  trimmed, case-insensitive, duplicates dropped; `logging` is the deprecated
  spelling of `console` (warned); unknown values warn and are dropped; `none`
  with other values warns and disables the signal; nothing valid left = the
  default (`otlp` for traces and logs; for metrics `otlp` with a metrics
  endpoint, else `prometheus` — its `/metrics` reader is task B7). An env
  `otlp` metric exporter without an endpoint warns and is dropped; the new
  code option `metricExporters` fails fast on `otlp` without an endpoint, an
  unknown value (`logging` included) or `none` with other values. `console`
  uses the SDK console exporters (stdout) behind a batch processor or a
  periodic reader. `OTEL_SDK_DISABLED=true` builds no provider, exporter or
  resource (the API no-op providers stay) and still installs the context
  manager; an unparseable value warns and reads as `false`.
  `OTEL_HELPER_DISABLED_SIGNALS` (deprecated) maps to `none` for each listed
  signal unless that signal's `OTEL_<SIGNAL>_EXPORTER` is set; unknown entries
  warn; new code option `disabledSignals` wins over it (`[]` included).
  `OTEL_METRIC_EXPORT_INTERVAL` (positive integer ms, default 30 000; garbage
  and 0 warn and use the default; above 2^31-1 ms clamped with a warning) and
  the new option `exportIntervalMs` (integer in [1, 2^31-1]) set the interval
  of every periodic reader. The OTLP metric reader's timeout stays the OTLP
  timeout capped at the interval; the warning now names the source of the cap
  (the interval's when only the interval is short, else the timeout's plus
  `interval=<source>`). `OTEL_CONFIG_FILE` is warned once per process (name
  only) and ignored. `Resolved` gains `sdkDisabled`, `tracesExporters`,
  `metricExporters`, `logsExporters` and `metricExportIntervalMs`. The 23
  `nodejs: skip:B4c-…` cases pass on Node 22.15.0/24/26. Its open items became
  contract task A19 (design D1 rows of 2026-10-29: the standard variable wins
  over `OTEL_HELPER_DISABLED_SIGNALS`, `logging` fails in code, the interval
  grammar `^\+?[0-9]+$` with the 2 147 483 647 ms clamp and code bound,
  `OTEL_CONFIG_FILE` warned in every language), implemented in Go and Python
  in the same change; the seven A19 cases pass in Node too. **Fix round:** a
  standard variable counts as set only with a valid entry and code
  `metricExporters` beats `OTEL_HELPER_DISABLED_SIGNALS` for metrics;
  `OTEL_EXPERIMENTAL_CONFIG_FILE` is warned like `OTEL_CONFIG_FILE`;
  `OTEL_SDK_DISABLED=true` logs the contract INFO line; a resolved
  `prometheus` metric exporter is reported once at INFO ("not implemented
  yet in Node", until B7); the interval clamp warning reads "above 2147483647
  ms; clamped"; a reader timeout capped below 1000 ms warns; the parity
  driver maps `disabled_signals`. The six fix-round cases that Node can run
  pass; `propagation.sdk_disabled_propagators_kept` is `skip:B5-propagators`.
- **Node.js sampler, health sampler, propagators and debug marker (Phase B,
  task B5; not released).** The helper parses `OTEL_TRACES_SAMPLER` /
  `OTEL_TRACES_SAMPLER_ARG` itself, as Go and Python do: the six spec names
  (trimmed, case-insensitive), default `parentbased_always_on`; an unknown
  name, or `jaeger_remote`/`parentbased_jaeger_remote`/`xray` ("unsupported by
  this helper"), warns and uses the default; `_ARG` is a plain decimal in
  [0, 1] (no sign, exponent, hex or NaN), else warned and 1.0. The deprecated
  `OTEL_HELPER_SAMPLE_RATIO` selects `parentbased_traceidratio` only while
  `OTEL_TRACES_SAMPLER` is unset; an invalid value warns and is ignored. New
  code option `sampleRatio` (a number in [0, 1], any value — 1 included —
  wins over both variables; anything else throws). A health sampler wraps the
  whole resolved sampler, outside ParentBased (design D-JS7, as Go): SERVER
  spans with no or a remote parent whose `url.path` (else `http.target`) is a
  health path — exact, case-insensitive, trailing slash and query ignored — or
  whose span name is the instrumentation's name of a `grpc.health.v1.Health`
  method (see the fix round below), and CLIENT spans of that service with any
  parent, are not recorded, keeping the parent's tracestate. It decides from
  the span name and start attributes only, so task B6 just feeds it. New
  option `healthPaths` (ASCII, starts with `/`, no query, fragment or comma;
  `[]` traces every HTTP path). `OTEL_PROPAGATORS`: `tracecontext`,
  `baggage`, `none` (trimmed, case-insensitive, empty tokens and duplicates
  dropped); `b3`/`b3multi`/`jaeger`/`xray`/`ottrace` and unknown values warn
  and are skipped; nothing supported left = the W3C default; `none` with other
  values warns and disables propagation. The propagator is installed also
  under `OTEL_SDK_DISABLED=true` (whose INFO line loses its "until task B5"
  note); a propagator registered by someone else is kept and reported. Debug
  mode (`debug` / `OTEL_HELPER_DEBUG_LEVEL`) adds `debug="true"` to spans with
  no or a remote parent, never from inbound tracestate or baggage. `Resolved`
  gains `sampler`, `propagators` and `healthPaths`. The 26 `nodejs:
  skip:B5-…` cases pass; `config.code_sample_ratio_out_of_range_fails` now
  matches the option name by regex (`[Ss]ample_?[Rr]atio`: Go/Python
  `sample_ratio`, Node `sampleRatio`); new case
  `propagation.env_none_disables` (296 in total) passes in Go, Python and
  Node. The HTTP/gRPC health cases stay `skip:B6-…` (they need the
  instrumentations). **Fix round (2026-10-30):** gRPC health spans are matched
  by span name only, in the instrumentation's form
  `grpc.grpc.health.v1.Health/<method>` — instrumentation-grpc sets `rpc.*`
  after start, so the `rpc.method` branch is gone, and a user service in
  package `health.v1` (`grpc.health.v1.Health/<method>`) is kept;
  `isGrpcHealthMethod` handles full-method values for B6. A propagator
  registered before `setup()` is kept and reported as `...; the helper keeps
  it and OTEL_PROPAGATORS is not applied` (Go and Python replace it: design
  D-JS14); re-setup releases only the helper's own propagator instance; under
  `OTEL_SDK_DISABLED=true` the sampler variables are not read and the INFO
  line says `the helper installed no propagator` when none was installed.
  `healthPaths` errors name `item #N`. Shared `PLAIN_DECIMAL`, `typeName`,
  `asciiLower`/`asciiUpper` in `env.ts` (also used by health-path
  normalization). Contract task A20 (same change, Go
  and Python too): per-token propagator warnings with `using` = the
  effective list, `none` with other values warned, one ignored-alias message
  for `OTEL_HELPER_SAMPLE_RATIO`, ASCII-only case folding of env enum values;
  `config.code_sample_ratio_out_of_range_fails` now expects
  `(sample_ratio|sampleRatio).*1\.5`; five new cases (301 in total) pass in
  Go, Python and Node: `propagation.a20_none_combined_warns_each_token`,
  `propagation.a20_per_token_warnings`,
  `propagation.a20_warning_names_effective_list`,
  `sampler.a20_sample_ratio_alias_out_of_range_ignored`,
  `sampler.a20_non_ascii_name_falls_back`.
- **Node.js Prometheus `/metrics` (Phase B, task B7; not released).** With no
  OTLP metrics endpoint, or `prometheus` in `OTEL_METRICS_EXPORTER` /
  `metricExporters`, metrics are served for scraping (ADR-007): a Prometheus
  reader (`@opentelemetry/exporter-prometheus`, its own server never started)
  and a helper listener on `OTEL_HELPER_METRICS_PORT` (default 9464, `0` = no
  listener; new option `prometheusMetricsPort`, an integer in [0, 65535] that
  wins over the variable; an invalid variable warns and uses 9464), host
  omitted (`::` dual-stack, else `0.0.0.0`), serving only `/metrics`,
  `unref()`'d so it never keeps the process alive, closed by `shutdown()`
  before the MeterProvider flushes. A busy port does not fail the synchronous
  `setup()`: it is one ERROR record on the diagnostics sink naming the port
  and the mount alternative (Go fails `Setup`; design D-JS14). A cluster
  worker with a non-zero port is warned (each scrape reaches one worker). New
  export `metricsHandler()` — `(req, res)` for `node:http` and express — with
  the contract status table: 503 before setup, after a failed setup, after
  `shutdown()` and when the global MeterProvider is not the helper's; 200 with
  an empty body when Prometheus is deliberately off (`OTEL_SDK_DISABLED=true`,
  `OTEL_METRICS_EXPORTER` without `prometheus`); otherwise the exposition text
  (`text/plain; version=0.0.4; charset=utf-8`), only OTel series. Metric names
  match Go and Python: unit suffixes (`s` → `_seconds`, `ms` →
  `_milliseconds`, `By` → `_bytes`, `a/b` → `_a_per_b`, `{…}` dropped, `1` →
  `_ratio` on gauges, as Go), the unit before `_total`, `target_info` for the
  resource and an `otel_scope_name` label on every series. `Resolved` gains
  `prometheusMetricsPort`. `OTEL_HELPER_DISABLED_METRICS` is **not
  implemented in Node yet** (Go uses `path.Match`, Python `fnmatch`; no
  contract ruling, and the SDK View wildcard matches neither): warned once per
  process and ignored (*superseded the same day by A21, below*). The B4c INFO
  report "prometheus metric exporter not implemented yet in Node" is gone. Parity: the three `nodejs:
  skip:B7-metrics-endpoint` cases pass on Node 22.15.0/24/26; the
  `metrics_scrape` drivers (Go, Python, Node) also increment `parity.payload`
  (unit `By`) and the `http_server` snapshot gains `scrape`; three new cases
  (304 in total) — `metrics.scrape_counter_unit_suffix`,
  `metrics.scrape_target_info_and_scope_label` (pass in Go, Python and Node)
  and `metrics.http_server_duration_histogram_name` (pass in Go and Python;
  Node `skip:B6-http-instrumentation`). **A21 (same day, contract design D1
  rows of 2026-11-02, Go and Python too):** `OTEL_HELPER_DISABLED_METRICS` and
  the new option `disabledMetrics` (array of strings; `[]` wins) are
  implemented — case-sensitive globs (`*` any run, `?` one character,
  everything else literal), items trimmed, blanks ignored — through a dropping
  wrapper around every push exporter (OTLP, console) and the same filter on
  the scrape (SDK Views cannot express the glob); `Resolved.disabledMetrics`.
  `1` → `_ratio` on Gauges only. `OTEL_HELPER_METRICS_PORT`: `^\+?[0-9]+$`
  (`-0` now invalid). The listener answers 405 (`Allow: GET, HEAD`) to other
  methods on `/metrics`. Eleven new parity cases (315 in total) pass in Go,
  Python and Node: `metrics.disabled_metrics_glob_star_dot`,
  `_question_mark`, `_bracket_literal`, `_case_sensitive`,
  `metrics.scrape_gauge_unit_one_ratio`, `metrics.port_env_underscore_invalid`,
  `_out_of_range_invalid`, `_long_digits_invalid`, `_leading_zeros_valid`,
  `metrics.listener_other_path_404`, `metrics.listener_get_head_only`; new
  fixture kind `metrics_listener` and `resolve` field
  `prometheus_metrics_port`. **Fix round (2026-11-02, after observability,
  dev and code-review):** the listener `unref()`s accepted connections and
  checks its timeouts every second, so a stalled or keep-alive client no
  longer keeps the process alive (it took about 30 s to exit); 404/405 carry
  text bodies; colliding label names are merged as Go does (they were
  written twice, which Prometheus rejects); the scope labels are written by
  the helper, empty values included. New D1 rows "Colliding label names",
  "Suffix semantics", "Exposition details"; "Unit 1", "Metrics listener" and
  "Disabled-metric patterns" amended. Five new cases (320 in total):
  `metrics.scrape_colliding_label_names_merged` (pass everywhere),
  `metrics.scrape_unit_word_inside_name`, `metrics.scrape_total_inside_name`,
  `metrics.scrape_ratio_inside_name` (pass in Python and Node, Go
  `skip:no-upstream-go-otlptranslator-tokens`),
  `metrics.disabled_metrics_mixed_case_instrument` (pass in Go and Node,
  Python `skip:no-upstream-python-case-preserving-names`); the listener cases
  probe TRACE and PROPFIND; `metrics.scrape_gauge_unit_one_ratio` asserts the
  values; `metrics.scrape_target_info_and_scope_label` runs on Python from
  sdk 1.43; the runners require a non-empty `input.requests` for
  `metrics_listener`. **Final round (2026-11-02):** merged label values are
  sorted as strings before joining (Go sorts the values, not the keys;
  `a.b="y"`, `a_b="x"` → `a_b="x;y"`), in Node and Python, on data points and
  `target_info`; Python renders colliding non-strings as Go and Node
  (`true`, `5`, `["a","b"]`) and copies nothing when no name collides; Python
  binds no listener when a foreign MeterProvider is already installed (a busy
  port no longer fails `setup_telemetry()` then); the 500 log and the
  upper-case pattern warning are truncated (the pattern is now named). New
  case `metrics.scrape_colliding_label_values_sorted` (321 in total);
  `export.code_export_timeout_wins_grpc` allows one `grpc-timeout` encoding
  unit (`lte` 2100).
- **Node.js instrumentation (Phase B, task B6; not released).** `setup()`
  instruments `node:http`/`node:https` (servers and clients,
  `@opentelemetry/instrumentation-http`), `fetch`/undici
  (`-undici`), express (`-express`, middleware layers ignored) and
  `@grpc/grpc-js` (`-grpc`) — all already dependencies since B1a; no new
  dependency. Stable HTTP semconv only (`http.server.request.duration` and
  `http.client.request.duration` in s, scraped as
  `http_server_request_duration_seconds`; server metrics carry
  `http.request.method`, `http.response.status_code`, `http.route`,
  `url.scheme`). Health checks follow contract D5: server spans are dropped by
  the B5 health sampler (HTTP by `url.path` at span start, gRPC by the span
  name `grpc.grpc.health.v1.Health/<method>`, CLIENT spans of that service
  too), never by an instrumentation filter, so health requests stay counted
  in the HTTP server metrics; HTTP client requests (`node:http` and `fetch`)
  to a health path get no span and no client metric, as Go
  `NewHTTPTransport` and Python's `excluded_urls`. Also excluded: the helper's
  `/metrics` listener (neither traced nor counted, as Go and Python) and the
  helper's OTLP/HTTP export requests (the SDK suppresses their spans, but
  instrumentation-http 0.300 still recorded `http.client.request.duration`
  for each export). The instrumentations are built once per process after
  the providers are registered, bound to the helper's providers (or to a
  foreign global one), disabled by `shutdown()` and enabled and re-bound by
  the next `setup()`; not built under `OTEL_SDK_DISABLED=true` (as Python).
  gRPC spans carry the legacy `rpc.*` attributes and no RPC metrics are
  emitted (upstream instrumentation-grpc 0.300; Python has the same two gaps,
  but gRPC span names differ in all three languages — README gaps). Parity: the 15
  `nodejs: skip:B6-…` cases pass on Node 22.15.0/24/26 (the `http_server` and
  `grpc_server` kinds, `metrics.http_server_duration_histogram_name`); no new
  case (321 before the fix round). New `test/instrumentation.test.cjs` (url.path at start,
  the gRPC span-name format, two scrapes of the listener leave the HTTP server
  count unchanged, client exclusions, re-binding, the app's grpc-js patched
  when the gRPC exporter loaded it first). **Fix round (2026-11-02, after
  observability, dev and code-review; Node unreleased, so no BREAKING
  marker):** express and grpc-js required before `setup()` in CommonJS are now
  instrumented (the first enable re-requires their cached entry; one warning
  per package for CJS cache hits — *reworded by the dev re-probe, same day:*
  `<module> was loaded before setup(); apps, routers and clients created
  before setup() may lack spans or have an incomplete http.route — call
  setup() in a preload (e.g. --import ./otel.mjs that imports the hooks
  entry and calls setup()) before the app loads`; not reported for an ESM
  import with the loader hooks installed), and ESM named imports of `node:http` see
  the patched functions (`module.syncBuiltinESMExports()`); gRPC SERVER spans
  are ERROR only for the six semconv codes (NOT_FOUND etc. → UNSET, as Go and
  Python); `fetch`/undici spans redact userinfo and signature query values in
  `url.full` and carry no `url.query` (the `node:http` client and Go write
  none on client spans; *corrected by the dev re-probe, same day*);
  express `router` layer spans are gone; client health matching reads the
  pathname of absolute-form (proxied) targets; health paths are
  percent-decoded (A22); a failed instrumentation build is retried by the
  next setup; `/testing` `reset()` always disables the instrumentations;
  `isGrpcHealthMethod` (unused) removed. New D-JS14 rows (HTTP/2, express
  span shape, HTTP metrics, `error.type`, `http.route`, URL redaction,
  foreign TracerProvider) and README gaps; `parity/README.md` lists the R10
  extra attributes. **A22 (contract D1 rows "Percent-encoded health paths"
  and "gRPC server span status", 2026-11-02):** the Go, Python and Node
  `grpc_server` drivers serve `/parity.v1.Echo/NotFound` (NOT_FOUND) and
  report `server_span_status`; two new cases (323 in total),
  `http.health_percent_encoded_path` and `grpc.server_not_found_status_unset`,
  `pass` in Go, Python and Node (Go and Python: driver changes only, no
  library change — both already decode health paths and apply the
  six-code server rule). **Final review (2026-11-02):** the undici query is
  kept as written unless a redacted name is present (no `flag` → `flag=`,
  `%20` → `+`); the gRPC status processor never throws; a package loaded
  only through a deep path (`express/lib/express.js`) is reported and its
  main entry re-required. **Dev re-probe (2026-11-02):** the preload warning
  no longer names `/register` (it does not call `setup()` before B9) and is
  skipped for ESM imports under the loader hooks; undici client spans drop
  `url.query`; new D-JS14 rows and README gaps: routers created before
  `setup()` get a truncated `http.route`, and a gRPC handler that throws
  synchronously leaves its SERVER span unended (upstream).
- **Node.js logging (Phase B, task B8; not released).** New
  `createLogger({name, level?})` (spec JS6): a frozen logger with
  `debug`/`info`/`warn`/`error(message, attributes?)` that never throws;
  invalid options throw a `TypeError` naming the option. Per record it writes
  through the OpenTelemetry Logs API of the active setup while that setup has
  a logs exporter (OTLP and/or `OTEL_LOGS_EXPORTER=console`, the SDK console
  exporter — a debugging format, not line-parseable), else one JSON line on
  stdout — never both (design D6). Level (R4): the logger's `level`, else
  the level the last successful `setup()` resolved (`minimumLogLevel`, else
  `defaultLogLevel(environment, debug)`; `info` before the first setup),
  read per record, kept after `shutdown()`, applied on both paths. Stdout
  line, as Go and Python (contract A23 rulings): `time` (RFC 3339, ms, UTC
  `Z`), `level`, `msg`, `logger`, the attributes, `exception` (stack of the
  first `Error`, also under a reserved key); attributes named `time`,
  `level`, `msg`, `logger` are skipped; no trace ids; compact JSON, always
  valid — NaN/±Infinity, bigint and symbols as text, functions as
  `[Function: name]`, `Map` as an object, `Set` as an array, cycles as
  `[Circular]`, nesting past 100 as `<max-depth-exceeded>`, a throwing
  getter or Proxy trap as `[unreadable …]` (a revoked Proxy or a throwing
  `getPrototypeOf` as `[unreadable object]`). OTel path: the logger name is
  the instrumentation scope (as Python), the first `Error` becomes the
  record exception, the active span correlates the record, and objects,
  `Map`s, arrays and `Set`s are sent as OTLP maps and arrays (as Go and
  Python; `Date` and bigint as text; the exception is passed as a plain
  `{name, message, stack, code}` read through guarded reads). A record whose attributes cannot even
  be listed is dropped and reported once (`a helper log record could not be
  written and was dropped`, reason only). With a foreign global
  LoggerProvider the helper's loggers keep exporting through the helper's
  own provider, as in Go and Python (both logs registration reports say
  so). Parity: `logging.console_when_no_exporter`,
  `logging.console_when_logs_exporter_none` and
  `logging.stdout_time_utc_under_tz` pass for Node (324 cases). New
  `test/logging.test.cjs`. The rulings' history is in contract design D1
  ("Stdout fallback time zone", "Stdout fallback fields", "OTel log scope
  name") and D-JS6/D-JS14.
- **Node.js lifecycle (Phase B, task B9; not released).** The helper now
  registers one **forwarding** TracerProvider, MeterProvider, LoggerProvider
  and propagator per process (design D-JS10) and points them at the SDK
  providers of each `setup()`: tracers, meters, instruments (observable and
  batch callbacks included) and Logs API loggers obtained before a
  `shutdown()` → `setup()` keep working with the new providers (the `todo`
  test "re-setup keeps tracers obtained earlier working" now passes).
  `shutdown()` keeps each provider as their delegate until that provider's
  own shutdown settles (its final export still runs the observable and batch
  callbacks), then points them at the API no-ops; the propagator stays; the
  context manager is registered once. **The delegate of the API's global
  TracerProvider proxy, and the global MeterProvider and LoggerProvider
  themselves, are now the helper's forwarders, not the SDK providers**: code
  that reached SDK internals through `trace.getTracerProvider().getDelegate()`
  must use the forwarders' own `forceFlush()` (new) or `/testing`
  `getProviders()`. A re-setup no longer
  unregisters any global: the helper owns a global while the registry still
  holds the exact entry it registered, and one someone replaced is reported
  as `no longer the helper's` and kept. **Foreign globals (spec JS7):** kept
  and warned as before, and the new `Resolved.inactiveSignals` lists
  `traces` / `metrics` whose global provider is not the helper's (all three
  under another `@opentelemetry/api` version or helper version; a foreign
  LoggerProvider lists nothing). New option **`replaceGlobals`**: replaces a
  foreign TracerProvider, MeterProvider, LoggerProvider and propagator (one
  INFO line each), never the context manager; the instrumentations then
  bind to the helper's providers. **Rollback (Go G1):** a `setup()` that
  fails after resolution undoes every step it took (DiagLogger, context
  manager, propagator, providers and their forwarding delegates,
  instrumentations, `/metrics` listener), shuts down what it built, leaves
  the previous state in place (`metricsHandler()` answers 503, loggers write
  stdout) and rethrows; the next call starts over. **`/register`** now calls
  `setup()` from the environment (a failure is reported, never thrown), and
  the "loaded before setup()" report names
  `--import @staffops/otel-helper/register` as the cure again. **ESM without
  hooks (spec JS5):** `setup()` in an ES module entry (`.mjs`, `"type":
  "module"`, `--input-type=module`) without the loader hooks warns once that
  later imports are not instrumented. `/testing` gains `getProviders()` (the
  active SDK providers) and `reset()` discards the forwarders, so objects and
  callbacks of one test never reach the next. No signal handler is
  installed (the SIGTERM pattern goes to the HOW-TO, B12). New D-JS14 rows:
  re-setup vs Go/Python, foreign globals and `replaceGlobals`, the thrown
  rollback, ESM entry detection limits, observable callbacks across
  re-setups. New `test/forwarding.test.cjs`; no `skip:B9-*` parity case
  existed (324 cases unchanged). **Fix round (2026-11-02, after observability,
  dev and code-review):** the forwarders no longer drop the observable and
  batch callbacks before the final collection of `shutdown()` (H1, found by
  all three reviews); `forceFlush()` on the three forwarders; tracers, meters
  and loggers cached by name, version and schema URL, and callback-less
  observables no longer retained; a batch callback re-homes only its own
  meter's observables; without a delegate a local no-op tracer replaces the
  deprecated `ProxyTracerProvider`; a failed setup undoes the `trace`/`logs`
  registrations through the registry, so tracers and Logs API loggers
  obtained before it join the app's own SDK, records each undo step before
  touching the registry, shuts down what it built at every step (the
  pipelines alone when a provider constructor throws), and redacts its
  report; `/register` calls `setup()` only in the main thread (a worker gets
  the hooks only) and a worker thread's `setup()` starts no
  `/metrics` listener; code options passed after a `/register` setup are
  warned; the MeterProvider gets the shutdown deadline; `getProviders()` is
  frozen and `undefined` after shutdown; an explicit package `type` wins over
  `--experimental-default-type`; `Resolved.inactiveSignals` documented as Node
  only, global ownership only. **Final round (2026-11-02):** on the shutdown
  deadline every provider, a hung one included, stops being a delegate before
  the rejection; `redactErrorText` matches credential names generically
  (quoted too), strips schemeless `user:pw@`, keeps the host of
  `dns:///user:pw@host`, and leaves prose such as "basic auth failed" alone;
  the shutdown `AggregateError` message is redacted; a synchronous throw of
  a delegate's `forceFlush()` rejects; `/register` is silent in worker
  threads; `/testing` `getResource()` is `undefined` after shutdown, as
  `getProviders()`.
- **Node.js prefork model (Phase B, task B9b; not released).** The parity
  `fork` kind runs `cluster.fork()` twice, each worker calling `setup()`
  (design D-JS13); `fork.instance_ids_distinct_post_fork` and
  `fork.env_instance_id_warns_and_kept` now pass for Node. Each worker is a
  fresh process, so the helper's per-process `service.instance.id` is
  regenerated in every worker and never inherited from the primary. New: a
  `service.instance.id` set explicitly (code or `OTEL_RESOURCE_ATTRIBUTES`)
  in a `cluster` worker is kept and **warned once per worker**, as a
  conditional with the same wording as Python except the worker kind
  (`forked`/`cluster`) (`service.instance.id is set
  explicitly in a cluster worker: unless each worker sets a different value,
  every worker reports the same id; …`; contract design D4, task A24). Node detects every cluster
  worker (`cluster.isWorker`); Python warns only
  when it was imported before the fork (D-JS14). The `/metrics` listener
  under `cluster` is unchanged and recorded: workers on one port share it
  round-robin (warned), a primary that also ran `setup()` owns the port and
  the workers report `EADDRINUSE` (warned + error), per-worker ports work
  when they come from a stable slot owned by the primary
  (`cluster.fork({ OTEL_HELPER_METRICS_PORT: String(base + slot) })`, re-forked
  on the same slot; `cluster.worker.id` is never reused, so `base +
  cluster.worker.id` would lose a restarted worker's metrics). The
  cluster-worker port warning is reworded as a conditional ("if several
  workers use this port, each scrape reaches one of them at random; give each
  worker its own port (e.g. base + a per-worker slot) or use OTLP only"),
  still WARN and once per worker. Tests wait for real events under a 20 s
  deadline and cover shared-port round-robin, a worker restarted on its slot
  and a `child_process.fork()` child (not a cluster worker, not warned).
  New `test/cluster.test.cjs`; HOW-TO items for cluster/pm2 added to B12.
- **Node.js SQL instrumentation (Phase B, task B10a; not released).** New
  core option `setup({ instrumentations: [...] })` takes opt-in
  `Instrumentation` objects. Each setup binds them to the helper's providers
  (or to a foreign global provider, as the core instrumentations) and enables
  them; `shutdown()`, a failed setup's rollback and `/testing` `reset()`
  disable them. Under `OTEL_SDK_DISABLED=true` or another API version's
  registry they stay disabled. One that throws while being enabled is
  reported and left out; `setup()` carries on. `@staffops/otel-helper-sql`
  implements `sqlInstrumentation({ pg?, mysql2? })` over the official
  `@opentelemetry/instrumentation-pg` 0.77 and `-mysql2` 0.70 (dependencies;
  `pg`/`mysql2` stay the app's). Each library is instrumented when it
  resolves from the app. One named `true`, or the only one left, that is
  missing throws the D14-worded error, and so does the absence of both.
  Spans and synchronous measurements (`db.client.operation.duration`) carry
  `db.system.name` and, until 1.0, the legacy `db.system`, unless
  `OTEL_SEMCONV_STABILITY_OPT_IN` holds `database` without `database/dup`
  (Go's rule; design D-JS9). The helper wraps the tracer and meter for this,
  not a span processor. Never recorded: bound values (pg
  `enhancedDatabaseReporting` off; mysql2 records the statement as written,
  where upstream would format its values into `db.query.text`), connection
  strings and users. A library loaded before `setup()` is still patched. The
  core now warns once about an `OTEL_SEMCONV_STABILITY_OPT_IN` value without
  `http` or with `http/dup` (Node HTTP is stable-only), and the
  `OTEL_HELPER_EXTRA_INSTRUMENTATION` warning names `sqlInstrumentation()`,
  `redisInstrumentation()`, `awsInstrumentation()` and the option. Pool
  metrics: Node emits what upstream emits (pg `db.client.connection.*`;
  mysql2 none). Go and Python use other names; recorded with the other
  divergences in design D-JS14 (rows of 2026-11-02). Tests run against real
  PostgreSQL and MySQL: new compose services `sql-postgres`
  (postgres:17.11-alpine) and `sql-mysql` (mysql:8.4.11), data on tmpfs, used
  by `node-tests`. They include the D-JS11 ESM custom-preload test (hooks
  plus `setup({ instrumentations })`, a pg span). `ci/api-range-install.sh`
  also installs `-sql` and checks the shared packages are single copies.
  Test-only devDependencies: `pg`, `mysql2`.
- **Node.js SQL instrumentation fix round (task B10a, 2026-11-03; not
  released).** Failed DB spans keep status ERROR with no description, since
  the database's error text can quote a bound value (contract task A25). The
  `-sql` tracer wraps `setStatus`; the `exception` event is kept. mysql2 span
  names now come from the statement: the first word, uppercased, after
  whitespace and comments. Library detection: every library whose contrib
  module loads is instrumented. One the app does not resolve is reported once
  and still patched when loaded, and `{ pg: true }` no longer throws on
  resolution; only a contrib module that does not load throws. The pool max
  now survives a re-setup (a generation guard on the meter wrapper). The
  database mode is read once per process, and the shared contrib
  instrumentations count enables. Core: `setup({ instrumentations })` rejects,
  by name, two instrumentations for one library and those the core installs
  (http, undici, express, grpc), so a raw `MySQL2Instrumentation` next to
  `sqlInstrumentation()` is refused. A rollback at any step, an inactive copy
  and an ignored `setup()` call turn off the opt-in objects they did not
  enable, and the ignored call names them. Enable errors are redacted. The
  `OTEL_HELPER_EXTRA_INSTRUMENTATION` warning names only
  `sqlInstrumentation()` until B10b/B10c. Tests: R1 error cases, pool
  re-setup and two-pool numbers, a stub-`pg` preload, nested `pg`, a mysql2
  preload. `SQL_TEST_REQUIRE` defaults to 1, and `ci/api-range-install.sh`
  now installs pg and calls `sqlInstrumentation()`.
- **CI: database services for the Node.js `node-test` job (task B10a,
  2026-11-03).** The job now runs `postgres:17.11-alpine` and `mysql:8.4.11`
  service containers, with the compose credentials and health checks, and
  sets `SQL_TEST_POSTGRES`, `SQL_TEST_MYSQL` and `SQL_TEST_REQUIRE=1`. The
  `@staffops/otel-helper-sql` database tests therefore run in CI instead of
  being skipped. In default mode, a library the app does not resolve is
  reported at `diag` debug level; only one named `true` gets the WARN.
- **Node.js `-sql` second fix round (2026-11-03; not released).** A span
  whose ERROR description is dropped now gets `error.type=_OTHER` when it
  carries no `error.type`. The WARN for an unresolved library named `true`
  names only the entry directory and the cwd; the full lookup chain goes on a
  debug line. A meter bind that throws restores the previous generation.
  `ci/api-range-install.sh` now proves that the installed `-sql` instruments
  the installed `pg`.
- **Node.js pino destination and winston transport (Phase B, task B10d; not
  released).** `@staffops/otel-helper-pino` exports
  `createPinoDestination({name?, minimumLogLevel?})`, passed by the app to
  `pino(options, destination)` or as one stream of `pino.multistream`;
  `@staffops/otel-helper-winston` exports `OtelHelperTransport` (winston's
  transport options plus `name`, `minimumLogLevel`). Both apply the per-record
  rule of `createLogger` (design D6): the OpenTelemetry Logs API while the
  helper's logs exporter is active, else one stdout JSON line of exactly the
  core shape (`time`, `level`, `msg`, `logger`, the fields, `exception`) —
  never both, and the app's other destinations/transports are never touched.
  Levels: pino 10/20/30/40/50/60 and winston's npm, syslog and cli levels map
  to TRACE 1, DEBUG 5, INFO 9, WARN 13, ERROR 17, FATAL 21 (custom levels by
  their bucket); `severityText` is the source level name upper-cased; the
  stdout `level` is one of DEBUG/INFO/WARN/ERROR (trace below debug, fatal
  as ERROR, as Python); trace-level records are always dropped and the
  helper's level (fixed, or the installed one, read per record) applies on
  top of the library's own (R4, as Go `NewSlogHandler`). The pino
  destination reads the serialized line (redaction, serializers and
  formatters apply) plus pino's destination metadata (level, logger,
  `messageKey`, `errorKey`); pino's `err` becomes the record exception (its
  other keys, e.g. `statusCode`, stay a map under the error key), `level` and
  `time` are not fields, nor `pid`/`hostname` when they are this process's.
  `pino(createPinoDestination())` with one argument works (`writable: true`).
  winston: `logger.error(err)`, `logger.error(msg, err)`, an `Error` field,
  `format.errors({ stack: true })` output and the `handleExceptions` /
  `handleRejections` info become the exception. Trace correlation: pino
  writes inside the logging call (the active context); while the winston
  transport is attached, the logger's `write` records each call's context
  and time for the info object in a process-wide `WeakMap` (nothing is added
  to the info; the logger's own `write` is restored when the last helper
  transport is removed), so a record winston buffers under backpressure keeps
  its caller's trace; an unstamped record (e.g. one written before the
  transport was attached) is uncorrelated (root context), never on the span active at
  delivery. A non-string message is a map body on OTel and its JSON text on
  stdout. `logger.flush(cb)` (pino), `close()` and `logger.end()` (winston)
  flush the logs pipeline; overlapping flushes are serialized and
  `shutdown()` waits for them (sdk-logs 3.0 returns early from a flush that
  overlaps another). `pino.transport({ target
  })` is not supported (its default export throws saying so). No contrib
  instrumentation is used. Peer dependencies: the core at the same version,
  `pino` `^10.0.0` / `winston` `^3.10.0`; a missing library throws an error
  naming it (contract D14 wording). The packages write through a new
  **non-public** core subpath, `@staffops/otel-helper/internal/bridge`
  (design D-JS6, 2026-11-02); the root `lint` script now builds the core
  first (type-aware lint of packages that import it). Test-only
  devDependencies `pino` ~10.4.0, `winston` ~3.19.0 (owner-approved list);
  the OTLP path is asserted on records decoded from a local receiver
  (`nodejs/test/otlp-logs.cjs`); package coverage gates at 99%;
  `ci/api-range-install.sh` also installs the packed bridges next to their
  peer floors, pino 10.0.0 and winston 3.10.0. Fix round 2026-11-03 (three
  reviews, no BLOCKING): the winston backpressure trace misattribution and
  the one-argument pino form (the two HIGHs above), plus the MEDIUM/LOW
  items recorded in design D-JS6 and D-JS14 (rows of 2026-11-03). Fix round
  2 (2026-11-03, re-reviews): the winston stamp moved off the info object
  (it leaked into other transports' output and went stale on reused
  objects), and bridge flushes are serialized with `shutdown()` waiting for
  them; plus pino overhead (cached bound name, reviver and split only when
  needed), the winston exception-handler shape (first-line body; no `date`,
  `process`, `os`) and the LOW items in design D-JS6 "Fix round 2". Final
  round (2026-11-03, re-reviews clean): the logger's `_transform` is wrapped
  too, so a logger-level `format.errors()` keeps the call's trace; bridge
  flushes are serialized per LoggerProvider (a new setup's flush never waits
  behind an old, hung one; `shutdown()` waits only for its own provider's
  pending flushes); flush failures are reported redacted.
- **Node.js Redis instrumentation (Phase B, task B10b; not released).**
  `@staffops/otel-helper-redis` implements `redisInstrumentation({ redis?, ioredis? })`
  over the official `@opentelemetry/instrumentation-redis` and
  `-ioredis` 0.72 (dependencies; `redis`/`ioredis` stay the app's),
  with the `-sql` model: one shared contrib instance per process, counted
  enables, cached files re-required so a library loaded before `setup()` is
  patched, `coveredInstrumentations` (a raw `IORedisInstrumentation` next to
  it is refused), the D14 rule (only a contrib module that does not load
  throws; an unresolved library is reported, WARN when named `true`). Spans
  carry `db.system.name=redis`, the legacy `db.system` (same opt-in rule as
  `-sql`), `db.operation.name`, `server.address`/`server.port`, and
  `db.query.text` as the command name and one `?` per argument (`SET ? ?`,
  Python's format): upstream's default serializer records keys and, for many
  commands (`GET`, `EVAL`, `SISMEMBER`, `LREM`, ...), every argument. ioredis
  spans are created without a parent too (upstream defaults
  `requireParentSpan` to true), as Go, Python and node-redis. A failed span
  keeps ERROR without description and gets `error.type=_OTHER` (A25 parity
  with `-sql`); Redis errors can quote arguments (`ERR unknown command 'X',
  with args beginning with: '<arg>'`). The exception event is kept (the A25
  residual). The tracer and meter wrappers and the database opt-in rule moved
  from `-sql` into a new internal core entry,
  `@staffops/otel-helper/internal/db` (not public API, as `internal/bridge`),
  shared by both packages. The database mode is now read once per process by
  the first `sqlInstrumentation()` or `redisInstrumentation()`. The
  `OTEL_HELPER_EXTRA_INSTRUMENTATION` warning also names
  `redisInstrumentation()`. Divergences from Go and Python (span names,
  `db.operation.name`, no Redis metrics in Node, ioredis handshake spans) are
  in design D-JS14 (rows of 2026-11-03). Tests: an in-process RESP fake
  (RESP2 and RESP3) and a real Redis, new compose service `redis-test`
  (redis:7.4.12-alpine, throwaway password, tmpfs, `REDIS_TEST_URL`,
  `REDIS_TEST_REQUIRE=1`), also a `node-test` CI service. They cover promise
  and callback forms, MULTI, pipeline, pub/sub, AUTH, WRONGTYPE, NOAUTH,
  WRONGPASS, connection refused, no argument, password or URL in any span,
  a preloaded library, a re-setup, the database mode and an ESM custom preload
  (without the hooks, ioredis imported from ESM is not instrumented).
  `ci/api-range-install.sh` installs `-redis` with redis 6 and ioredis 6 and
  checks both are patched. Test-only devDependencies: `redis`, `ioredis`.
  *Rulings 2026-11-03 (B10b Q1-Q4, contract task A26):* span names are the
  command uppercased (`SET`, as Python and semconv `{db.operation.name}`;
  connection spans `connect`; one span per MULTI/pipeline command, so not
  Python's `SET GET`); the contribs' `redis-SET` / `set` names are renamed.
  Go and Python now drop the Redis ERROR description too (A26). The
  exception event stays the accepted residual. In dup mode Node copies only
  `db.system` (Python also writes `db.statement`). Note: the database semconv
  mode is read once per process by the first `sqlInstrumentation()` or
  `redisInstrumentation()`, for both packages.
  *A26 fix round (2026-11-03):* a failed Redis span carries the reply's code
  as `db.response.status_code` and `error.type` (`_OTHER` without one; `-sql`
  unchanged); the statement serializer handles an empty name, typed-array
  names, huge argument counts and code points; `setConfig()` on `-redis` and
  `-sql` warns once that it is ignored; the JS5 "without the module hooks"
  warning names ioredis when `redisInstrumentation()` is passed. ioredis
  traces each connect/reconnect handshake as root spans (recorded in design
  D-JS14 with a mitigation). Span-name uppercasing is documented as parity
  with Python, not semconv.
  *A26 final round (2026-11-03):* only allowlisted Redis reply codes become
  `error.type` (a Lua `error_reply` word is `_OTHER`); a `setConfig()` call
  is warned on the next enable (once the DiagLogger is installed).
- **Node.js AWS SDK instrumentation (Phase B, task B10c; not released).**
  `@staffops/otel-helper-aws` implements `awsInstrumentation()` (no options
  yet; any key is a TypeError) over the official
  `@opentelemetry/instrumentation-aws-sdk` `~0.79.0` (a dependency, matched to
  the core's `@opentelemetry/instrumentation` `~0.300.0`); the AWS SDK v3
  clients (`@aws-sdk/client-*`) stay the app's. One span per `send()`,
  retries included, with the contrib's attributes (`rpc.system=aws-api`,
  `rpc.service`, `rpc.method`, `cloud.region`, `http.response.status_code`,
  S3 bucket, DynamoDB `db.system.name=dynamodb` and table names, SQS/SNS
  messaging attributes with trace context in the message attributes, Lambda
  `faas.*`) plus `aws.request_id` and `aws.region` (Go and Python keys; the
  contrib's `aws.request.id` is kept) and, on DynamoDB, the legacy
  `db.system` (same opt-in rule as `-sql`/`-redis`). The HTTP requests the
  SDK makes are not traced again under its span
  (`suppressInternalInstrumentation`, as Go and Python). Never recorded:
  credentials (access key, secret, session token, signature), request and
  response bodies (no DynamoDB statement serializer, no SQS payload parsing),
  DynamoDB `aws.dynamodb.item_collection_metrics` (it holds the partition-key
  value; dropped), an SNS phone number (`phone_number:**`, as Python). A
  failed call keeps ERROR without description (the A25 rule) and gets
  `error.type` = the AWS error code (`NoSuchKey`, `ThrottlingException`; only
  PascalCase codes `^[A-Z][A-Za-z0-9]{1,63}$`, else `_OTHER`); the exception
  event is kept (the A25 residual). Same model as `-sql`/`-redis`: one shared
  contrib instance per process, a client built before `setup()` is
  instrumented, `coveredInstrumentations` (a raw `AwsInstrumentation` next to
  it is refused), the D14 rule (only a contrib module that does not load
  throws). Divergences from Go and Python are in design D-JS14 (AWS rows of
  2026-11-03); Go and Python still keep the AWS ERROR description and Python
  records `item_collection_metrics` (contract rulings requested). The
  `OTEL_HELPER_EXTRA_INSTRUMENTATION` warning also names
  `awsInstrumentation()`. **Core internal:** the contrib-instance machinery
  of `-sql` and `-redis` (shared instances, counted enables, tracer/meter
  binding with the generation guard, the re-require of preloaded files, the
  one-time reports, D14 detection and load errors) moved to a new non-public
  entry, `@staffops/otel-helper/internal/contrib`, used by all three packages
  (no behavior change for `-sql` and `-redis`); `internal/db`
  `dbTracerProvider` gained an optional attribute sanitizer. Tests: an
  in-process fake AWS endpoint (S3, DynamoDB, SQS, SNS, Lambda wire formats,
  service errors, throttling, fake credentials only) with the real clients
  (`@aws-sdk/client-{s3,dynamodb,sqs,sns,lambda}` `~3.1153.0`, test-only
  devDependencies): every service, a secrets sweep (credentials, signatures,
  presigned query values, bodies), a re-setup, a preloaded client, an ESM
  custom preload with and without the loader hooks, the database mode;
  `ci/api-range-install.sh` installs `-aws` with the newest
  `@aws-sdk/client-sqs` and `client-s3` and checks one SDK span per `send()`.
  *Rulings 2026-11-03 (B10c Q1-Q3, contract task A27):* Go and Python now
  drop the AWS ERROR description and write the AWS error code as
  `error.type` too; Python drops `item_collection_metrics`; the RPC key split
  (Node.js and Python legacy, Go current) and Node's missing
  `server.address`/`server.port` are a recorded parity gap. Dependencies
  owner-approved.
  *Code-review round (2026-11-03):* a traced call made in an S3
  `GetObject` body listener records nothing (the body keeps the SDK's
  suppressed HTTP context; documented with a `context.with` workaround); the SNS phone number is redacted in attributes and the span name
  (an `InvalidParameter` exception event quotes it, the A25 residual); the
  secrets sweep also covers the diagnostics and `/metrics`; a transport
  error's `error.type` is its Node `code` (`ECONNREFUSED`); the request id of
  a failed call is written as `aws.request_id`; a Lambda `Unhandled`
  function error is not an ERROR span.
  *A27/A28 fix round (2026-11-03):* the S3 host id is also written as the
  semconv `aws.extended_request_id`; `getSignedUrl` records a phantom SDK
  span (D-JS14); HEAD errors without a body map their status code through
  the shared table (`403` → `Forbidden`).
  *A28:* Go and Python now redact the same URL query parameters as Node.js.
- **Node.js e2e smoke against a real Collector (Phase B, task B11a; not
  released).** `testing/e2e/smoke.sh` now also runs the `node-smoke` compose
  service (`node:${NODE_VERSION:-24}-slim`, no image build: the workspace is
  copied out of the read-only mount, `npm ci --ignore-scripts`, core built in
  the container) and `testing/e2e/node-smoke/smoke.cjs`, which emits the Go
  smoke markers (span `e2e-smoke-span`, counter `e2e.smoke.runs`, WARN record
  `e2e-smoke-log`) once per combination of `testing/e2e/combos.sh` — gRPC,
  http/protobuf with an `/otlp` path prefix, a per-signal traces endpoint, and
  TLS with the generated CA (`OTEL_EXPORTER_OTLP_CERTIFICATE`). Node has the
  same expectation rows as Go and Python. *Review LOWs (2026-11-03), all three
  languages:* two leak rows (per-signal metrics and logs must not reach the
  per-signal traces receiver) and a `logs-correlated` row (every marker log
  record carries the Trace ID of a marker span of its service, in every
  combination; Python checks "Failed to dispatch" inside
  `process.queue-consume`) — 16 rows per language, 48 in all, all pass (no
  `XFAIL`). Each Go and Node smoke run is bounded by `timeout 60`, the CI job
  by `timeout-minutes: 20`; `verify.sh`'s `node` step runs `node --check` on
  the smoke program. The CI job `e2e-smoke` is renamed "e2e smoke
  (Collector, Go + Python + Node, grpc/http-prefix/per-signal/tls)". The
  whole Node workspace is installed (the core build needs the root
  `typescript`/`@types/node`). No library code changed.
- **Node.js example apps (Phase B, task B11b; not released).**
  `nodejs/example/node-api` (express, `:8000`: `POST /notify`,
  `GET /notify/:notificationId`, `GET`/`POST /templates`, `GET /metrics/summary`,
  `GET /health`; JSON 422/400/404/500 errors; a 5 s deadline on every gRPC
  call), `node-backend` (gRPC `:50051`, `notification.NotificationService`
  from `nodejs/example/protos/notification.proto` loaded at runtime with
  `@grpc/proto-loader`, plus `grpc.health.v1` via `grpc-health-check`, set to
  NOT_SERVING when shutdown starts; a failing handler answers `UNKNOWN`) and
  `node-process` (four workers, one `startRootSpan()` per cycle, `fetch` to the
  API with a 5 s timeout and the shutdown signal, `/health` and `/healthz` on
  `:8080`) — the Node twins of the Python notification service: same routes,
  env vars (`BACKEND_URL`, `API_URL`; `NOTIFICATION_PROTO` added), ports, custom
  span names, span attributes, resource attribute `app.component` and legacy
  metric names. Each app handles SIGTERM with a bounded drain (4 s) and a 5 s
  flush, inside `docker stop`'s 10 s. Each has a `Dockerfile` (the helper built
  and `npm pack`ed from the workspace source in a first stage) and a
  `Dockerfile.demo` (installs a prebuilt tarball
  `nodejs/tarballs/staffops-otel-helper-${HELPER_VERSION}.tgz`), both on
  `node:24.22.2-slim`; the app dependencies are pinned by each example's
  `package-lock.json`, the helper's own dependencies resolve within its declared
  ranges at install time (as Python's wheel install), and the helper is not
  named in the examples' `package.json` (the `@staffops` npm scope is not
  claimed yet). All six Dockerfiles pass `docker build --check`; none was
  built locally. New `nodejs/.dockerignore`; the examples are linted with the
  workspace (`eslint.config.mjs`); the CI `example-images` job builds the three
  `Dockerfile`s and now waits for `node-test` (the `Dockerfile.demo` wiring
  needs the Node `npm pack` in `build-lib`, task B13; the matrix already has an
  `artifact_path` key for it). Verified against
  `otel/opentelemetry-collector-contrib` 0.160.0: one trace
  `process.queue-consume` → `POST /notify` (node-api) →
  `grpc.notification.NotificationService/SendNotification` (node-backend), the
  `Notification sent` log record correlated with `api.send-notification`, no
  `/health` or gRPC health span, and `docker stop` of node-process with the API
  paused exits within the budget with its final log flushed. Found on the way
  (design D-JS14): a hand-injected `traceparent` on an instrumented `fetch` is
  sent twice and breaks the trace, so `node-process` does not inject it.
- **Node.js custom-signals example and `EXAMPLES.md` (Phase B, task B11c; not
  released).** `nodejs/example/node-custom-signals/custom-signals.js` is the
  Node twin of `go-custom-signals` and `python-custom-signals`: one batch of
  three orders (`ord-3` fails), root span `orders.process-batch`
  (`startRootSpan`, `batch.size`, ERROR `1 of 3 orders failed`), child spans
  `order.process` (`order.id`, `order.type`, event `order.validated` with
  `order.amount`, exception event + ERROR `payment declined`), the instruments
  `order.processed` (Counter), `order.duration` (Histogram, `s`, buckets 5 ms –
  1 s), `order.active` (UpDownCounter) and `order.queue.depth` (observable
  gauge, `queue.name`) on scope `orders`, with `error.type` on failures only,
  and the `order processed` / `order failed` / `batch finished` log records
  correlated with the active span. The counts use `valueType: ValueType.INT`
  (integers, as Go and Python; the JS default is a double). `Dockerfile` and
  `Dockerfile.demo` as the other Node examples. `nodejs/example/EXAMPLES.md`
  mirrors `python/example/EXAMPLES.md` (custom signals, the notification
  service per app, cross-service trace, PromQL/TraceQL) and adds "Differences
  from Python and Go": `exception.type` (`PaymentDeclinedError`,
  `__main__.PaymentDeclinedError`, `*main.PaymentDeclinedError`), log scopes,
  no exemplars in Node, express `http.route` syntax, the extra express and
  ASGI spans, gRPC span names, error response shapes vs FastAPI, the Node-only
  log records, the instrumented probe server, and the backend that finishes a
  call after the client's deadline. Verified against collector-contrib 0.160.0
  side by side with the Go and Python twins: the same span, metric and log
  names, attribute keys, units and instrument kinds. No library code changed.
  *Fix round 2026-11-03:* the 7 counters and up-down counters of node-api,
  node-backend and node-process also pass `valueType: ValueType.INT` (integer
  points, as Python; design D-JS14 rows "Integer instruments need
  `ValueType.INT`" and "Log instrumentation scope per language"); `ord-3`
  costs `10.5` in the Go, Python and Node twins (was `10`, an `Int` in Python
  and Node but a `Double` in Go); the Go and Python READMEs, Python
  `EXAMPLES.md` and the twin comments name `node-custom-signals`; links to the
  `.js` file are absolute GitHub URLs (MkDocs-safe).
- **Node.js documentation (Phase B, task B12; not released).** New
  `nodejs/README.md` (requirements, packages, installation from `npm pack`
  tarballs until B13, quick start, the Node.js environment-variable tables —
  `OTEL_LOG_LEVEL`, `OTEL_NODE_RESOURCE_DETECTORS`, no semconv default,
  `OTEL_HELPER_EXTRA_INSTRUMENTATION` without effect —, endpoint and TLS
  rules, public API, known differences), `nodejs/HOW-TO.md` (preloads and ES
  modules, express and outbound HTTP, gRPC, workers with `startRootSpan`,
  `createLogger` and the pino/winston packages with their caveats and
  overhead, custom signals with `ValueType.INT`, sampling, debug mode, the
  `-sql`/`-redis`/`-aws` packages — including a Collector filter for ioredis
  handshake root spans —, `/metrics`, `SetupOptions`/`Resolved`, the
  lifecycle: SIGTERM pattern, re-setup, foreign globals and `replaceGlobals`,
  `cluster`/pm2 per-worker ports, worker threads; testing your app,
  troubleshooting, FAQ) and `nodejs/TESTS.md`; a `README.md` in every package
  (npm packs it; `nodejs/ci/check-pack.mjs` now requires it). MkDocs: a
  Node.js section (`docs/site/nodejs/` symlinks), `docs.yml` path triggers,
  `site_description`. Root `README.md`: Node.js in the library matrix,
  architecture, quick start, guides, environment heading ("Node.js notes"),
  opt-in table and four gap rows (Redis metrics, ioredis handshake spans, AWS
  `server.address`, runtime metrics and exemplars); `docs/site/index.md`
  regenerated. `CONSUMING.md`: "Node.js (npm packages, planned)" — the
  unclaimed `@staffops` npm scope (do not install by name from npmjs), the
  `.npmrc` scope mapping for GitHub Packages and npmjs, peer dependencies.
  `AGENTS.md`, the `release` and `parity-case` skills, and a Go note
  (`go/HOW-TO.md` §12: the harmless `client` ERROR span per connection on
  Redis before 8). No library behavior changed.
  *Corrected 2026-11-03 (B12 fix round):* "No library behavior changed" no
  longer holds — the fix round added the Node.js `beforeExit` flush (see
  Changed); and the Go `client` ERROR span is recorded on the **first
  connection of each client** (Redis < 8), not "harmless … per connection"
  (see Changed).
  Dated spec corrections (B12, 2026-11-03): JS5 (modules loaded before
  `setup()` are re-patched and reported), D-JS3 (the helper reads and masks
  the TLS files for both protocols, A18), D-JS11 (`--require …/register`
  instruments ES module apps too), D-JS13 (a worker the primary disconnects
  gets no SIGTERM: flush on `process.once('disconnect', …)`; new test in
  `nodejs/packages/otel-helper/test/cluster.test.cjs`). The root README
  heading "Installing (private packages)" is now "Installing" (no link
  targeted the old anchor).
  *Fix round 2026-11-03 (three reviews; one HIGH):* **a process that ends on
  its own now flushes** — the first successful `setup()` of the main thread
  registers one `process.once('beforeExit')` listener that calls `shutdown()`
  when the app has not (Python's SDK does the same from `atexit`); not after
  a failed setup, not in a worker thread, never stacked by a re-setup,
  removed by `/testing` `reset()`; `process.exit()` and signals still need
  `await shutdown()` / the SIGTERM handler (`test/exit.test.cjs`; design
  D-JS10, JS7, D-JS14). Docs: short-lived jobs (HOW-TO §4, §13, quick
  starts), `import { shutdown }` in ES module quick starts with the preload
  and code `setup()` as alternatives (README, package README, CONSUMING),
  worker-thread preloads (file workers run `--import` and `--require`,
  `eval` workers only `--require`; guard custom preloads with
  `isMainThread`), cluster workers also flush on `SIGTERM`/`SIGINT`, pm2
  `kill_timeout`, `cluster.setupPrimary({ execArgv })`, per-library DB
  exception events and `error.type`, gRPC endpoints use only
  `scheme://host:port`, install order of the tarballs and the `.npmrc`
  mapping now, the Go `CLIENT MAINT_NOTIFICATIONS` span (first connection
  per client, with the `ModeDisabled` fix), two troubleshooting rows, and the
  LOW items. `nodejs/ci/check-pack.mjs` reports "required files present".
- **Node.js release CI (Phase B, task B13; nothing published yet).** A
  `nodejs/vX.Y.Z[-rc.N]` tag now runs `publish-nodejs-npmjs` and then
  `publish-nodejs-ghp` (`.github/workflows/ci.yml`): after `node-test`,
  `node-api-range`, the new `e2e-smoke-node` (Node 24 and the 22.15.0
  floor; `e2e-smoke` keeps Go and Python) and the new `build-lib-node` job,
  each checks that the tarballs are byte for byte the six `build-lib-node`
  packed (`sha256sum`, recorded as a job output) and that the tag matches
  every version location and every tarball manifest, then publishes them,
  core first — to npmjs through trusted publishing (OIDC, `--provenance`,
  environment `nodejs-release`, no token in the repository or in CI
  secrets), and in a separate job without `id-token` to GitHub Packages
  with `GITHUB_TOKEN`. Release candidates get the dist-tag `next`. A version
  already on a registry is skipped only when its `dist.integrity` equals the
  tarball's sha512 (so a re-run completes a partial publish); other bytes,
  or an unreadable registry answer, fail the job. `build-lib-node` packs
  the six packages once, runs `npm publish --dry-run` on every pull request
  and push for versions not yet on npmjs, and feeds the Node example images,
  which now build their `Dockerfile.demo` from those tarballs
  (`HELPER_VERSION` from the core's `package.json`). `testing/e2e/smoke.sh`
  gains a `SMOKE_LANGS` filter. New `nodejs/ci/version.mjs` (`check`, `set`,
  `dist-tag`, `tarballs`, `verify-sums`, `registry-state`) keeps the six
  `package.json` versions, the exact core peer pins, the `VERSION`
  constants, the lockfile entries, the `Dockerfile.demo` defaults and the
  README version mentions identical, with tests in
  `nodejs/ci/version.test.mjs`. The Python and .NET release jobs now fail
  when the tag does not match `pyproject.toml` (after PEP 440
  normalization) or every project `<Version>`; tag names and tokens reach
  their scripts through `env:` only. Every action in the publish jobs and
  in `build-lib-node` is pinned to a full commit SHA (`# vX.Y.Z` comment),
  kept current by the new `.github/dependabot.yml` (GitHub Actions,
  weekly). The `release` skill documents the Node publish, the required
  `nodejs-release` environment protection (tags `nodejs/v*` only, the owner
  as reviewer) and how to check it, the one-time first-publish bootstrap
  the owner runs (a throwaway `0.0.0-bootstrap.0`, deprecated at once: npm
  accepts a trusted publisher only for an existing package), the Node
  after-tagging checks and an SDK-bump checklist. `CONSUMING.md`: the
  `@staffops` npm scope is claimed (2026-11-04); until the first stable
  release `latest` is the deprecated bootstrap version, so always install
  an exact version. Both Node publish jobs pin Node 24.22.2 (its bundled npm
  11.19.1 publishes; no npm self-upgrade in the OIDC job), the
  `node-packages` artifact is kept 30 days on a `nodejs/v*` tag run, and
  Dependabot waits 7 days (`cooldown`) before proposing an action release.
  No library behavior changed.
- **`nodejs/ci/version.mjs` follows the release-candidate wording (task
  B14, 2026-11-04).** `set` now also rewrites, and `check` warns about,
  "Release candidate `<v>`", `@staffops/otel-helper[-x]@<v>` install specs
  and the tag `` `nodejs/v<v>` `` when they carry the previous core version,
  in `nodejs/README.md`, the package READMEs and now `nodejs/HOW-TO.md`;
  `check` also warns when a stable version is still described as a
  "release candidate" (by hand). The repository-root `README.md` and
  `CONSUMING.md` stay by-hand items (release skill, "Before tagging" step 3).
  Tests in `nodejs/ci/version.test.mjs`.
- **Node.js whole-package review fixes (Phase B, task B14; not released,
  2026-11-04).** `@staffops/otel-helper`: the warnings of the opt-in
  instrumentation packages (`setConfig()` ignored, a library that does not
  load or resolve) and the `/metrics` collection errors are now helper
  records on the diagnostics sink (`origin: 'helper'`), no longer SDK `diag`
  messages: the debug-level ones appear only with `OTEL_LOG_LEVEL=debug`, a
  collection error is one ERROR record per scrape with the count and the
  first error redacted, and a custom sink or the parity `helper_log` now
  sees them. The SDK `diag` messages the helper forwards are redacted
  (URL userinfo/query, tokens, credential-like `key=value` pairs) as its own
  error attributes are, and the text of a `/metrics` 500 response is
  redacted too. `@staffops/otel-helper-pino`: `flush(cb)` calls `cb` on its
  own tick, so a throwing callback is an uncaught exception, not an
  unhandled rejection. `@staffops/otel-helper-winston`: a foreign or
  unreadable value at its shared-registry key is left alone (the copy keeps
  a registry of its own) instead of being used as the registry. The source
  maps no longer embed the TypeScript sources (`inlineSources` dropped);
  the `.d.ts` module docs are user-facing (the root entry links to the
  README and HOW-TO). `nodejs/README.md` gains "API stability (0.x)": the
  root exports, `/register`, `/hooks` and the `SetupOptions`/`Resolved`
  fields are the contract; `/testing` and `internal/*` are not
  (`getState()`, `STATE_KEY` and `HelperState` are marked `@internal`,
  test-only); `spanProcessors` and `instrumentations` take SDK types and the
  `@opentelemetry/api` peer stays `<1.11`. CI sets `PARITY_RELEASE=1` on
  release tags (`go-test` and `python-test` on `v*`, `node-test` on
  `nodejs/v*`), so a parity case still skipped pending a task fails the
  release run; `testing/verify.sh --release` does the same locally.
  `tools/trace_matrix.py` no longer reads test files under `.claude/` (agent
  worktrees) and counts `nodejs/**/*.test.*` files such as
  `nodejs/ci/version.test.mjs`. Tests: the metrics listener tests wait for
  `listening`/`error` instead of a fixed delay and retry once on
  `EADDRINUSE`; every package's c8 gate states its thresholds.
- **Node.js B14 re-probe fixes (Phase B, task B14; not released,
  2026-11-04).** Correction to the entry above: the forwarded SDK `diag`
  text was not free of header values. With `http/protobuf`,
  `OTEL_LOG_LEVEL=all` and an endpoint answering 400/500 with the request
  headers echoed in its body, the `OTLPExporterError` response body reached
  stderr. `@staffops/otel-helper` now (1) drops the response body of an
  exporter error before forwarding (`<response body omitted: N
  characters>`; also a raw response buffer, and the JSON string the SDK's
  global error handler logs), (2) masks the values of
  `OTEL_EXPORTER_OTLP_HEADERS` and `OTEL_EXPORTER_OTLP_<SIGNAL>_HEADERS`
  (4 characters or more) wherever they appear, and (3) redacts more
  credential forms: escaped JSON (`\"api-key\":\"…\"`), util.inspect
  (`{ 'x-api-key': '…' }`), `credential`/`session`/`signature` names,
  `&`-joined query pairs, whole `Cookie`/`Set-Cookie` values and `Digest`
  parameters ("basic auth failed" stays). Layer 3 is pattern-based (HOW-TO
  §14). `@staffops/otel-helper-redis`: an ioredis command issued before the
  connection is `ready` (offline queue) or resent after a reconnect is one
  span, not two; the span starts when the command is issued, so it includes
  the wait. `db.operation.name` keeps the client's casing (node-redis
  `SET`, ioredis `set`), as semconv recommends; now documented. Packages:
  no source maps are built or published (they pointed at the unpublished
  `src/`; `ci/check-pack.mjs` rejects `*.map`); `@staffops/otel-helper-pino`
  and `-winston` export `VERSION` (kept by `ci/version.mjs`); each opt-in
  README and "API stability (0.x)" list the root exports (the `-pino`
  default export, the `pino.transport` target that only throws, is not
  contract). `testing/verify.sh --release` sets `PARITY_RELEASE=1` for
  every step it runs — scope it with `--only` (release skill); the skill's
  bootstrap clones the branch or commit that will be tagged. Go has the
  same response-body exposure through the SDK default error handler
  (backlog, `specs/config-contract-v0.3/tasks.md` Deferred); Python logs
  the status code and reason phrase only.
- **Node.js B14 third-round fixes (Phase B, task B14; not released,
  2026-11-04).** Correction to the entry above: the exporter-body leak did
  not need `OTEL_LOG_LEVEL=all` — the SDK logs exporter errors at ERROR, so it
  also happened at the default WARN. `@staffops/otel-helper`: the forwarding
  `DiagLogger` never throws into the SDK (a message it cannot render — a
  throwing getter or `inspect.custom`, a revoked Proxy — is one record with
  `msg="<diag message could not be rendered>"`); forwarded text is redacted
  before the 2048-character cut; the configured header values are also
  masked in their util.inspect-escaped form; `pwd` and `jwt` count as
  credential names, while status words (`16 UNAUTHENTICATED: denied`,
  `unauthorized: …`) are no longer redacted; a `Cookie` value with a quoted
  pair (`a="b"; sid=…`) is redacted whole; redaction stays linear on long
  backslash runs; a `/metrics` collection error whose text cannot be read is
  reported as `<unprintable error>` instead of failing the scrape's error
  path. The opt-in packages' library reports have a constant message with
  the details as attributes: `<package>: a library is not instrumented
  library=<name> error="…"` and `<package>: a library could not be resolved
  from the app directories; instrumented if it loads library=<name>
  dirs="…"` (match on the attributes, not the old wording). CI and the
  release skill: the Go gate comment names the joint `v*` tag (a `go/v*`
  module tag runs no CI); the Node bootstrap clones `$BRANCH`, the branch to
  be tagged.
- **Node.js B14 fourth-round fixes (Phase B, task B14; not released,
  2026-11-04).** Correction to the third-round entry above: its status-word
  rule and its backslash bound let some credentials through. Now a status
  word (`(un)authenticated`, `(un)authorized`) is exempt only unquoted and
  before `:`, and the pairs inside its value are still redacted
  (`unauthorized: token=<redacted>`); `Authentication: …`,
  `authentication=…`, `"authenticated":"…"`, `unauthorized=…` and
  `authentication_failed: …` are redacted. JSON escaped any number of times
  and long backslash runs inside quoted values are redacted again, in linear
  time; a quoted value cut open by the end of the scanned text is redacted to
  the end, and forwarded diag records are cut only from redacted text. The
  opt-in packages' `error` attribute is the load error's first line,
  redacted, at most 512 characters. Release skill: the bootstrap check stops
  (`false`) when the clone has no `nodejs/`.
- **Node.js B14 fifth-round fix (Phase B, task B14; not released,
  2026-11-04).** Correction to the fourth-round entry above: a status word
  followed by a space swallowed the next `name: secret` (`401 Unauthorized:
  x-api-key: …` kept the key), and so did any credential name
  (`Authorization: x-api-key: …`). Status words are no longer pair names at
  all, and a credential name followed by `: ` is never read as a value, so
  each such name now has its own value redacted. HOW-TO §14 lists the known
  pattern limits.
- **Python example: python-process no longer injects `traceparent` by hand.**
  The injection was a no-op (the httpx instrumentation replaces the header);
  `_propagation_headers()` is removed from
  `python/example/python-process/workers.py`. Emitted telemetry is unchanged.
- **Node.js `getTracer()`, `getMeter()` and `startRootSpan()` (Phase B, task
  B11b; not released).** `@staffops/otel-helper` now exports the Go
  `GetTracer`/`GetMeter`/`StartRootSpan` and Python
  `get_tracer`/`get_meter`/`start_root_span` counterparts from the design's API
  table (owner ruling 2026-11-03). `getTracer(name?, version?)` and
  `getMeter(name?, version?)` read the global providers, scope `otel-helper`
  when the name is omitted or empty. `startRootSpan(name, fn, { tracer?,
  attributes?, kind?, links? })` runs `fn(span)` in a new trace whatever span
  is active (baggage kept, the sampler sees no parent, kind INTERNAL by
  default, attributes set at start). A sync `fn` ends the span on return; a
  thenable result gives a real `Promise` (typed `Promise<T>`) that settles once
  and ends the span then. A throw, a rejection or a throwing `then` records an
  exception event (`exception.type` is the error's name, not its `code`) and
  ERROR `"<error name>: <message>"`, then the original value is rethrown;
  recording never throws. A non-string name or non-function `fn` throws
  `TypeError`. A promise that never settles leaves the span open, as in Go and
  Python. The examples use them.
  The return type is `RootSpanResult<T>` (`T extends PromiseLike<infer U> ?
  Promise<U> : T`, exported); a failure always sets ERROR, even when reading
  the error's `name` or `message` throws.
- **Go test hygiene:** `captureDiag` (`go/config_contract_test.go`) no longer
  prints slog timestamps, which made `TestDeprecatedEnvWarnsNamingReplacement`
  (`go/deprecation_test.go`) flaky.
- **License: Apache-2.0** (`LICENSE`, the official text; same as
  OpenTelemetry). Declared in `python/pyproject.toml` (`license`) and the
  NuGet packages (`PackageLicenseExpression`). Before this the repository had
  no license, so reuse was not legally granted.
- **Spec-driven tooling (`specs/repo-tooling/`).** `testing/verify.sh` runs
  the CI risk matrix locally (Go + ext, Python 3.10/lower, 3.13/lower,
  3.13/latest, e2e, `mkdocs --strict`, spec checks; `--quick`, `--only`);
  `tools/spec_lint.py` enforces the `specs/README.md` rules (ADR index,
  reversal actions, open `xfail:<task>` targets, no TBD, dated corrections);
  `tools/trace_matrix.py` builds the requirement → test matrix and fails on an
  uncovered SHALL requirement outside `tools/trace-allow.txt` (only citations
  inside a test definition count, not file headers);
  `tools/regen_index.py` regenerates `docs/site/index.md` from `README.md`
  (and refuses README constructs it cannot rewrite);
  CI job `spec-checks` runs them on Python 3.10 and 3.12, with the hook tests
  required (`REQUIRE_HOOK_TESTS=1`). `testing/e2e/smoke.sh` and `verify.sh`
  stop only the Collector/fake receivers they started. Claude Code project config: hooks
  (`.claude/hooks/`) — the commit reminder now fires only on `git commit`
  (it fired on most Bash calls), a guard that asks before Docker
  prune/rm/`down -v` and force-push/ref deletion/history rewrite, and a
  session-start summary of open spec tasks; skills `change-loop`, `release`,
  `parity-case`; agent `spec-refuter`.
- **Soak simulation spec (`specs/soak-simulation/`)** replaces D10's
  "soaked in DEV/HML" (no such environment); Kubernetes checks deferred as
  its Phase K.
- **Kubernetes test tooling (`testing/k8s/`).** Runs the e2e smoke programs
  as Jobs and the example apps as Deployments on a real cluster, exporting to
  the node-local OTel agent, and checks the result in the backends.
  `build-images.sh` / `build-examples.sh` build linux/amd64 images from the
  committed HEAD (`git archive`) and push them, tagged with the short sha that
  `smoke-jobs.sh` and `examples.sh` use by default; `smoke-jobs.sh` (one Job per
  language x grpc/http, `apply --verify` or `VERIFY=1` polls the Jobs, stops on
  the first failure, and verifies);
  `examples/examples.sh` (`LAYOUT=compact`, one pod per language, for a node at
  its pod limit; `split` for one pod per app); `verify.py` (stdlib only,
  read-only queries through the API server's service proxy): `smoke --run <id>`
  checks per service a Tempo trace rooted at `e2e-smoke-span` with
  `k8s.namespace.name`/`k8s.pod.name`, the `e2e-smoke-log` Loki line on the same
  trace_id and the `e2e_smoke_runs_total` series; `examples` checks current
  traffic only (last `--fresh` minutes): requests on the service-graph edges
  and a sampled log line whose trace_id resolves in Tempo. New
  `images/python-smoke.py` (the repo had no Python smoke program) exits 1 when
  an OTLP exporter logs an ERROR record: the Python SDK reports a refused export
  only in its log, `shutdown_telemetry()` and `force_flush()` still succeed
  (measured; `images/check-python-refused.sh` asserts it locally). First run
  2026-11-15: smoke 8/8 services, examples 4/4 languages; the differences found
  are in `testing/k8s/README.md`, three of them recorded as Deferred rows in
  `specs/config-contract-v0.3/tasks.md`. A first partial run of the deferred
  soak Phase K check K2 (`k8sattributes` enrichment).
- **Soak Phase K promoted to the homelab cluster (`specs/soak-simulation/`, r5).**
  Owner rulings 2026-11-15: the trigger is amended (a cluster being available
  is enough; soak acceptance still needs Phase S), the K4 ambient toggle on
  `dev-otel-libs` is allowed, and kubelet `maxPods` was raised. New SR15 and
  decisions K-D1–K-D9 (platform pipeline, CPU/memory budget with a watch that
  scales the run to 0 when platform pods cannot schedule, checker queries,
  ambient toggle, OBI experiment); tasks K0–K11. `testing/k8s/README.md` now
  credits the service graph to the gateway's `service_graph` connector.
- **Consumption docs: the repository is public.** `CONSUMING.md` drops the
  private-repo instructions — no `GOPRIVATE` (it silently disables Go
  checksum verification), anonymous wheel download; a token is needed only
  for the .NET packages (GitHub Packages). New: a `nuget.config` with
  `<packageSourceMapping>` pinning `OtelHelper*` to the GitHub source (the IDs
  are not registered on nuget.org), and `#sha256=` / `--require-hashes`
  guidance for the Python URL pin. Example `requirements.txt` files no
  longer name `staffops-otel-helper` (not registered on PyPI: a bare name could resolve
  to an unrelated package).
- **CI fixes found by the `v0.3.0-rc.1` tag run.** SQLAlchemy test floor
  `>=2.0.31` (2.0.0 does not import on Python 3.13; `python/ci/lower.txt`), and
  the e2e Go smoke builds with `-buildvcs=false` (the read-only repo mount owned
  by another uid made VCS stamping fail). The built smoke binary is no longer
  tracked.
- **Cross-language parity harness and CI matrix (0.3.0 task A1, ADR-008).**
  `parity/cases.json` (135 hand-maintained cases at A1, 184 at the end of
  Phase A — Go 181 pass / 3 skip, Python 182 pass / 2 skip at the end of
  Phase A; 187 after A13 — Go 184 pass / 3 skip, Python 185 pass / 2 skip — .NET `xfail:phase-c`,
  Node.js `skip:phase-b`) started from the 0.2.0 behavior of Go and Python with
  every 0.3.0 target as a strict `xfail:<task>`; it runs in
  both suites (`go/parity_test.go`, `python/tests/test_parity.py`, one
  process per case). Wire-level `export` cases run against a fake OTLP
  receiver (`testing/fakeotlp/`); `testing/docker-compose.yml` runs both
  suites and an e2e smoke against a real Collector (`testing/e2e/smoke.sh`).
  CI: Python now runs py 3.10/3.11/3.13 × lower-bound/latest dependencies, Go
  gets a ≥ 90% coverage gate (parity child processes included), both jobs run
  the export cases, the e2e smoke is its own job, and the workflow token is
  read-only except on the publish jobs.
  `tests/test_propagation.py` is a real test module; tests no longer read the
  private `MeterProvider._metric_readers`. No library behavior changed.
  Test-only dev extras: `fastapi`, `httpx`, `grpcio`.
- **Parity: inbound context for the `propagation` kind (task A49,
  2026-11-19).** The kind takes `input.traceparent` / `input.tracestate`,
  extracted with the configured propagator before `parity-span` starts, and
  the snapshot gains `traceparent` / `tracestate` (the injected values, absent
  when not injected), in the Go, Python and Node.js drivers and case
  validators. No case uses them yet (395 cases): the case
  `propagation.traces_disabled_inbound_passed_unchanged` (traces disabled, an
  unsampled `traceparent` and a two-member `tracestate` injected unchanged),
  measured passing in Go, Python and Node.js, waits for the .NET driver
  (owner decision 2026-11-19, parked .NET task C22).

## [.NET 0.2.1] - 2026-11-04

.NET-only patch (tag `dotnet/v0.2.1`, branch `release/dotnet-0.2` cut from
`v0.2.0`) for the .NET 8 end of support on 2026-11-10. Go and Python are not
part of this release.

### Changed

- **.NET: every package targets `net8.0` and `net10.0`.** `OtelHelper`,
  `OtelHelper.AWS`, `OtelHelper.Redis`, `OtelHelper.Sql` and
  `OtelHelper.Profiling` ship `lib/net8.0` and `lib/net10.0`; `net10.0` apps
  no longer need `DOTNET_ROLL_FORWARD`. Same OpenTelemetry versions (1.15.x),
  same code, same defaults: on a given runtime both assets emit the same
  telemetry. Building from source now needs the .NET 10 SDK.
- **.NET: package metadata.** `PackageLicenseExpression` `Apache-2.0` (with
  `LICENSE` at the repository root) and `RepositoryUrl`
  `https://github.com/StaffOps/otel-libs` on all five packages.

### Notes — moving an app to the .NET 9+/10 runtime

These follow the runtime and the upstream instrumentation, not the helper or
the target framework, so they were already true for `0.2.0` running on .NET 10
under roll-forward:

- Runtime metrics come from the built-in `System.Runtime` meter: `dotnet.*`
  instead of `process.runtime.dotnet.*`. Update dashboards and alerts.
- HttpClient `url.full`: query redaction changes from per-value
  `?key=Redacted` to `?*` (the runtime's own redaction); userinfo was already
  removed on .NET 8.
- ASP.NET Core 10 adds the `Microsoft.AspNetCore.Authorization`,
  `.Authentication`, `.Identity` and `.MemoryPool` meters and the Blazor
  Components meters, which the ASP.NET Core instrumentation subscribes to.

### Known issues

- `OtelHelper.Profiling` is not validated on .NET 10: it loads the native
  Pyroscope profiler, which the test suite does not exercise.
- `AddOtelHelperRedis()` without arguments (the overload that resolves
  `IConnectionMultiplexer` from DI) throws `NotSupportedException` when the
  tracer provider is built. Workaround: pass the multiplexer explicitly,
  `services.AddOtelHelperRedis(multiplexer)`. Unchanged from `0.2.0`; the fix
  is planned for the next .NET minor.

No other behavior change.

## [Go 0.2.1] - 2026-07-16

Go-only patch (tag `go/v0.2.1`). This entry sat under Unreleased until the
0.3 docs pass; the A5 per-record log handler (Go section above) supersedes the
mechanism described here.

### Fixed

- **Go: `NewLogger` silently discarded every log record when no OTLP endpoint
  was configured.** `NewLogger` always bridged `slog` through the OTel Logs
  API (`otelslog.NewHandler`) into the process's `LoggerProvider`. When
  `Setup()` runs without an OTLP endpoint, `configureLogging` builds that
  `LoggerProvider` with **no processor attached** (there is nothing to
  export to) — routing records through it in that case dropped every one of
  them, with no error and no output anywhere. Found in a consuming service:
  a full day of `alert_fired`/`anomaly_detected` structured logs never
  reached stdout or Loki, breaking dry-run alert auditing. `NewLogger` now
  checks whether `configureLogging` actually attached a processor; without
  one, it falls back to a plain `slog.NewJSONHandler` on stdout (same flat
  `msg`/`level`/`time` shape consuming apps already parse) instead of the
  OTel bridge.

## [0.2.0] - 2026-07-15

### Added

- **OTLP/HTTP protocol support** (all languages) — the SDK can now export via
  `http/protobuf` in addition to the existing `grpc` transport. Selection
  follows the standard `OTEL_EXPORTER_OTLP_PROTOCOL` env var; when unset, the
  endpoint port infers the protocol (`4318` → `http/protobuf`, else `grpc`),
  following a port-based convention (4318 → http/protobuf). Explicit code config wins
  over the env var, which wins over port inference. `http/json` is a valid
  OTel spec value but has no exporter implementation in any of the three
  SDKs — it fails validation instead of silently falling back. Programmatic
  override: `TelemetryOptions(otlp_protocol=...)` (Python),
  `WithOtlpProtocol(...)` (Go), `TelemetryOptions.OtlpProtocol` (.NET). Python
  and .NET manually append `/v1/{signal}` to the endpoint for the HTTP
  exporters (the Go SDK does this automatically).

## [0.1.0] - 2026-07-14

First stable release. All items tracked in `ANALISE-PROBLEMAS.md` (P1–P9)
are resolved; behavior is unchanged from `0.1.0-rc.1` for anything not
listed below — this release folds in everything shipped since the rc.

### Added

- **`OTEL_METRICS_EXPORTER` contract** (all languages) — selects the active
  metric exporter(s): `otlp`, `prometheus`, `otlp,prometheus`, or `none`.
  Replaces the previous either-or fallback (OTLP if an endpoint is set, else
  Prometheus) with reader accumulation on a single `MeterProvider`, so OTLP
  push and the `/metrics` scrape endpoint can now run **simultaneously**
  without double-counting. Unset behavior is unchanged (fully backwards
  compatible). Equivalent programmatic option:
  `TelemetryOptions(metric_exporters=[...])` (Python),
  `WithMetricExporters(...)` (Go), `TelemetryOptions.MetricExporters` (.NET).
- **Mountable `/metrics` handlers** for multi-worker deployments — Python
  `otel_helper.metrics_app()` (ASGI, mount on FastAPI/Starlette), Go
  `otelhelper.MetricsHandler()` (dedicated `prometheus.Registry`, not the
  `client_golang` global one). .NET's ASP.NET Core path
  (`OpenTelemetry.Exporter.Prometheus.AspNetCore` +
  `MapPrometheusScrapingEndpoint()`) is documented in `dotnet/HOW-TO.md`. All
  three support disabling the standalone listener (port `0`) while keeping
  the reader active for the mounted handler.
- **Standard OTel env var precedence** (all languages) — `OTEL_TRACES_SAMPLER`
  and `OTEL_METRIC_EXPORT_INTERVAL` now take priority over the proprietary
  `OTEL_HELPER_SAMPLE_RATIO` and the previously-hardcoded 30s interval,
  respectively. `OTEL_HELPER_*` vars keep working when the standard var is
  absent. Precedence everywhere: explicit code config > standard OTel env var
  > `OTEL_HELPER_*` env var > library default.

### Fixed

- **Cross-language `deployment.environment.name` resource attribute** (P8) —
  only Go emitted this attribute, and with the legacy semconv key
  (`deployment.environment`). All three languages now emit
  `deployment.environment.name` (semconv >= v1.27) identically, so the shared
  dashboards in `dashboards/` filter/group consistently regardless of which
  language emitted the telemetry.
- **.NET: options no longer resolved through two independent code paths**
  (P9) — `AddOtelHelper()` used to build a hand-rolled copy of the resolved
  `TelemetryOptions` (a duplicate `Configure` + `PostConfigure` call) separate
  from the one DI's `IOptions<TelemetryOptions>` pipeline would produce, so
  the two could silently drift apart. `ActivitySource`/`Meter` are now
  registered as DI factories resolved lazily from the real options pipeline;
  the resource/tracing/metrics/logging setup resolves through that same
  pipeline via a bootstrap `ServiceProvider`, removing the duplicate
  implementation. Side effect: invalid configuration now fails fast inside
  `AddOtelHelper()` itself instead of only surfacing later when something
  resolves `IOptions<TelemetryOptions>.Value` (e.g. `ValidateOnStart` at
  real app startup).

- **Go: `/metrics` listener robustness** — `ListenAndServe` errors were
  silently swallowed (a busy port meant no metrics and no warning — the exact
  "silent telemetry loss" class of bug this project targets). The listener
  now binds synchronously so a busy port fails `Setup` immediately, has a
  `ReadHeaderTimeout`, and its `Shutdown` joins the composite shutdown chain
  returned by `Setup`.

- **Python: `[aws]`, `[redis]`, `[sql]` extras are now real** — the SQLAlchemy,
  Redis, and botocore instrumentations were incorrectly bundled in the core
  package, making the extras no-ops and the core heavier than documented. They
  now install only via their extras (new `[all]` meta-extra added). The
  `otel_helper.ext` helpers raise an actionable `ImportError`
  (`pip install otel-helper[aws]`) when the extra is missing.
- **Python: library-style dependency ranges** — OTel dependencies were pinned
  with `==`, causing pip resolution conflicts for any app depending on a
  different OTel SDK version. Now `>=1.42,<2` (stable) / `>=0.63b0`
  (instrumentations).
- **Python: custom OTLP endpoint port no longer discarded** —
  `OTEL_EXPORTER_OTLP_ENDPOINT=https://gateway:14317` was silently rewritten to
  port 4317. The port is now preserved; 4317 applies only when absent (parity
  with Go/.NET).

## [0.1.0-rc.1] - 2026-07-02

First published pre-release. Consumed and validated end-to-end from the
registries (see [CONSUMING.md](CONSUMING.md)).

### Added

- **Opt-in instrumentation subpackages/extensions** (all languages). The core
  package stays lightweight; add only what you need.
  - .NET: `OtelHelper.AWS`, `OtelHelper.Redis`, `OtelHelper.Sql`,
    `OtelHelper.Profiling` (Pyroscope) — `services.AddOtelHelperAws()` etc.
  - Python: `otel_helper.ext.{aws,redis,sql}` with `instrument_aws()` /
    `instrument_redis()` / `instrument_sql()`; install via
    `pip install otel-helper[aws,redis,sql]`.
  - Go: separate modules `ext/otelaws`, `ext/otelredis`, `ext/otelsql`.
- **Prometheus `/metrics` fallback** (all languages). When
  `OTEL_EXPORTER_OTLP_ENDPOINT` is not set, metrics are exposed via a
  Prometheus HTTP endpoint on port 9464 (configurable via
  `OTEL_HELPER_METRICS_PORT`) instead of OTLP push. Traces run in-process only
  and logs go to stdout — the standard Kubernetes scrape pattern.
- **TLS OTLP export** (all languages). Transport is derived from the endpoint
  scheme, secure by default:
  - `https://host:4317` → gRPC over TLS (system CA trust store)
  - `http://host:4317` → plaintext
  - `host:4317` (no scheme) → TLS (secure default)
  - Override with the standard `OTEL_EXPORTER_OTLP_INSECURE` env var; explicit
    code config wins over env/scheme.
- **30-second metric export interval** (all languages), replacing the SDK
  default of 60s.
- `CONSUMING.md` — validated per-language install guide (auth, registry
  sources, CI variants, gotchas) plus a `read:packages` token guide.

### Fixed

- **Python/Go — schemeless `OTEL_EXPORTER_OTLP_ENDPOINT` silently dropped
  telemetry.** An endpoint like `collector.svc:4317` (no scheme) resolved to an
  invalid `scheme://None`, so the exporter failed quietly. Endpoint resolution
  now prepends a scheme and preserves the host.
- **CI published only the core .NET package.** `build-lib`, `publish-dotnet`
  (dev) and `publish-dotnet-release` (tags) now pack and publish all five
  packages (core + AWS/Redis/Sql/Profiling).
- **CI demo image glob matched subpackages.** `OtelHelper.*.nupkg` matched
  `OtelHelper.AWS.nupkg` etc., breaking version extraction; now
  `OtelHelper.[0-9]*.nupkg` isolates the core version.

### Changed

- **Namespace/module migration to the `StaffOps` org.** NuGet source and
  repository URLs use `github.com/StaffOps`; Go modules, imports and examples
  use `github.com/staffops/staffops-otel-libs/go`.
- **Tests hardened with in-memory exporters and behavioral assertions** across
  all three languages (signal disabling actually drops data, sampler type
  verified, endpoint/TLS resolution covered, validation throws). Coverage:
  .NET ~94%, Python ~90%, Go ~94% — all above the 90% CI gate.

### Notes

- Pre-release only: not yet run in production. Per the versioning policy, a
  stable `0.1.0` is cut once the library is validated in a real workload.
- For a TLS gateway with a valid cert, consume with
  `OTEL_EXPORTER_OTLP_ENDPOINT=https://<gateway>:4317` — no extra flags.
